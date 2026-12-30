"""Commit employee intent before calling the executor. Polling never submits new mail."""
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from insurance_requests.models import InsuranceRequest
from summaries.models import InsuranceCompany, InsuranceSummary, SummaryCompanyStatus

from .client import MailError
from .ledger import ACTIVE, SUCCESS, History, basis, observe, reminder_check, sync_summary
from .models import Dispatch, Item, Letter
from .policy import (
    Invalid, can_send, changed_labels, check_members, client, digest, fetch, mapping,
    mappings, ready, review_required, revision, snapshot, snapshots,
)


def approval_id(group):
    return digest([str(group.pk), group.revision, group.actor_id, group.preview])


def permissions(group, user, *, lock=False, writing=False):
    if group.actor_id != user.pk and (writing or not group.confirmed_at):
        raise PermissionDenied
    ids = group.letters.values_list('items__request_id', flat=True)
    return fetch(ids, user, lock=lock, writing=writing)


def validate_current(group, user):
    sources = permissions(group, user, lock=True, writing=True)
    check_members(sorted(sources.values(), key=lambda s: s.item_no or 1), group.mode)
    versions = snapshots(sources.values())
    # Lock mapping rows consistently even when the two selections are in a different order.
    letters = list(group.letters.order_by('company_id', 'pk').prefetch_related('items', 'previous'))
    companies = {c.pk: c for c in InsuranceCompany.objects.select_for_update().filter(
        pk__in={letter.company_id for letter in letters}).order_by('pk')}
    refs = mappings(list(companies), {s.branch for s in sources.values()}, group.executor, lock=True)
    history = History(list(sources), list(companies))
    ready_ids = set()
    for letter in letters:
        company = companies[letter.company_id]
        for item in letter.items.all():
            s = sources[item.request_id]
            info, current = versions[s.pk]
            if info['request_revision'] != item.request_revision:
                changed = changed_labels(item.fields, current)
                if not changed:
                    raise Invalid(f'Объект № {item.position}. Изменилась версия заявки. Обновите просмотр.')
                raise Invalid(f'Объект № {item.position}. Изменились поля «{changed}». Обновите просмотр.')
            if letter.purpose != 'reminder' and s.pk not in ready_ids:
                ready(s)
                ready_ids.add(s.pk)
            links = mapping(company, s.branch, group.executor, index=refs)
            if any(letter.content[k] != val for k, val in links.items()):
                raise Invalid('Изменились настройки компании или филиала. Подготовьте письмо заново.')
            prior = letter.previous if letter.kind == 'retry' else None
            if basis(s, company, letter.kind, prior, index=history) != letter.content['origins'][str(s.pk)]:
                raise Invalid('Статус изменился. Проверьте историю писем.')


def eligible(group, user):
    return (group.actor_id == user.pk and can_send(user)
            and (not review_required() or group.preview.get('owner_review') == user.pk))


def invalid_recipients(letters):
    return review_required() and any(
        address.casefold().rstrip('.').endswith(('.invalid', '@invalid'))
        for letter in letters for address in letter.content['to'] + letter.content['cc']
    )


def confirm(group_id, user, approval, volume=None, *, recipients=None):
    if not can_send(user):
        raise PermissionDenied
    with transaction.atomic():
        group = Dispatch.objects.select_for_update().get(pk=group_id)
        actor = User.objects.filter(pk=user.pk, is_active=True).first()
        if not actor or not eligible(group, actor):
            raise PermissionDenied
        if approval != approval_id(group):
            raise Invalid('Письмо изменилось. Откройте его заново.')
        if review_required():
            if recipients != approval:
                raise Invalid('Подтвердите, что проверили адреса.')
            if invalid_recipients(group.letters.all()):
                raise Invalid('Замените тестовый адрес на рабочий.')
        totals = group.preview['totals']
        if totals['letters'] > 15 and volume != digest(totals):
            raise Invalid('Подтвердите количество писем, объектов, компаний и контрольных копий.')
        if group.confirmed_at:
            permissions(group, user, writing=True)
            return group
        if group.state != 'draft' or timezone.now() >= group.expires_at:
            raise Invalid('Подготовьте письмо заново. Время на проверку истекло.')
        validate_current(group, actor)
        api = client(group.executor)
        group.confirmed_at = timezone.now()
        group.state = 'pending'
        group.save(update_fields=['confirmed_at', 'state'])
        group.letters.update(state='pending')

    # A lost reply keeps reservations. The reconciler reads the same UUIDs, never resubmits.
    try:
        response = api.confirm(str(group.pk), dict(
            actor_id=user.pk, revision=group.revision, preview_token=group.preview['preview_token'],
            idempotency_key=str(group.key),
            acknowledged_totals=totals if totals['letters'] > 15 else None,
        ))
        if response.get('state') != 'queued':
            raise MailError('invalid_response', 502)
    except MailError as error:
        with transaction.atomic():
            group = Dispatch.objects.select_for_update().get(pk=group_id)
            if error.status in (409, 410, 413, 422):
                group.state = 'expired' if error.status == 410 else 'cancelled'
                group.letters.filter(state='pending').update(state=group.state)
            group.issue = error.code
            group.save(update_fields=['issue', 'state'])
        return group
    with transaction.atomic():
        group = Dispatch.objects.select_for_update().get(pk=group_id)
        group.state = 'confirmed'
        group.save(update_fields=['state'])
        group.letters.filter(state='pending').update(state='queued')
    return group


def refresh(group):
    """Read only from the executor, including after restart, failover or a lost response."""
    group.refresh_from_db()
    if not group.confirmed_at:
        return
    try:
        api = client(group.executor)
        for letter_id in group.letters.filter(state__in=ACTIVE).order_by('pk').values_list('pk', flat=True):
            result = api.operation(str(letter_id))
            observe(letter_id, result)
    except (MailError, Invalid, ValueError, TypeError, KeyError):
        Dispatch.objects.filter(pk=group.pk).update(issue='check_unavailable')
        return
    updates = dict(checked_at=timezone.now(), issue='')
    if not group.letters.filter(state='pending').exists():
        updates['state'] = 'confirmed'
    Dispatch.objects.filter(pk=group.pk).update(**updates)


def cancel(group, user, operation_id=None):
    if group.actor_id != user.pk:
        raise PermissionDenied
    permissions(group, user)
    api = client(group.executor)
    if operation_id:
        letter = group.letters.get(pk=operation_id)
        if not group.confirmed_at or letter.state != 'queued':
            raise Invalid('Письмо уже отправляется. Отменить отправку нельзя.')
        api.cancel_operation(str(operation_id), dict(actor_id=user.pk))
        refresh(group)
    else:
        if group.confirmed_at or group.state != 'draft':
            raise Invalid('Отменить отправку уже нельзя.')
        api.cancel_draft(str(group.pk), dict(actor_id=user.pk))
        with transaction.atomic():
            saved = Dispatch.objects.select_for_update().get(pk=group.pk)
            if not saved.confirmed_at:
                saved.state = 'cancelled'
                saved.save(update_fields=['state'])
                saved.letters.update(state='cancelled')


@transaction.atomic
def operation_allowed(operation_id, actor_id):
    """A read-only permission check just before the dedicated worker hands off to SMTP."""
    if not review_required() or type(actor_id) is not int or not 0 < actor_id < 2**63:
        return False
    actor = User.objects.filter(pk=actor_id, is_active=True).first()
    if not actor or not can_send(actor):
        return False
    letter = Letter.objects.select_related('dispatch').filter(
        pk=operation_id, dispatch__confirmed_at__isnull=False, dispatch__actor_id=actor_id,
        state__in=('pending', 'queued', 'sending'),
    ).exclude(purpose='reminder').first()
    if not letter or not eligible(letter.dispatch, actor):
        return False
    try:
        sources = permissions(letter.dispatch, actor, writing=True)
        for item in letter.items.all():
            source = sources[item.request_id]
            ready(source)
            if (revision(source) != item.terms_revision
                    or item.fields.get('text') != digest([source.email_subject, source.email_body])):
                return False
            refs = mapping(letter.company, source.branch, letter.dispatch.executor)
            if any(letter.content[k] != value for k, value in refs.items()):
                return False
        return bool(sources)
    except (Invalid, PermissionDenied, KeyError):
        return False


@transaction.atomic
def reminder_allowed(operation_id, actor_id):
    if not (settings.FLOW_MAIL_ENABLED and settings.FLOW_MAIL_SEND_ENABLED):
        return False
    letter = Letter.objects.select_for_update().filter(
        pk=operation_id, purpose='reminder', dispatch__confirmed_at__isnull=False,
        dispatch__actor_id=actor_id, state__in=('pending', 'queued', 'sending'),
    ).first()
    if not letter:
        return False
    try:
        actor = User.objects.get(pk=actor_id, is_active=True)
        if not eligible(letter.dispatch, actor):
            return False
        sources = permissions(letter.dispatch, actor, lock=True, writing=True)
        letter.checked_reminder_at = timezone.now()
        letter.save(update_fields=['checked_reminder_at'])
        for item in letter.items.all():
            source = sources[item.request_id]
            if snapshot(source)[0]['request_revision'] != item.request_revision:
                return False
            refs = mapping(letter.company, source.branch, letter.dispatch.executor)
            if any(letter.content[k] != value for k, value in refs.items()):
                return False
            if reminder_check(source, letter.company) != item.event:
                return False
        return True
    except (Invalid, User.DoesNotExist, PermissionDenied):
        return False


def repair_summary_links():
    """Catch up an initialized summary without replaying an SMTP result or a decision."""
    accepted = Item.objects.filter(request_id=OuterRef('summary__request_id'),
                                   letter__company_id=OuterRef('company_id'),
                                   letter__state__in=SUCCESS).exclude(letter__purpose='reminder')
    requests = SummaryCompanyStatus.objects.filter(
        Exists(accepted), summary__status='collecting', status=SummaryCompanyStatus.UNDEFINED,
        status_changed_at__isnull=True, changed_by__isnull=True,
    ).order_by().values_list('summary__request_id', flat=True).distinct()
    for pk in requests.iterator(chunk_size=100):
        with transaction.atomic():
            source = InsuranceRequest.objects.select_for_update().filter(pk=pk).first()
            if source:
                summary = InsuranceSummary.objects.select_for_update().filter(
                    request_id=pk, status='collecting').first()
                if summary:
                    sync_summary(source, summary)


def reconcile():
    ids = Letter.objects.filter(state__in=ACTIVE, dispatch__confirmed_at__isnull=False).values('dispatch_id')
    for group in Dispatch.objects.filter(pk__in=ids).order_by('checked_at').iterator():
        refresh(group)
    repair_summary_links()
    return {
        'unknown': Letter.objects.filter(state='unknown').count(),
        'overdue': Letter.objects.filter(state__in=('pending', 'queued'),
                                         dispatch__confirmed_at__lt=timezone.now()-timedelta(minutes=10)).count(),
        'copies_failed': Letter.objects.filter(result__copy_status='rejected').count(),
        'unavailable': Dispatch.objects.filter(issue='check_unavailable').count(),
    }
