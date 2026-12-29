"""Reconcile remote observations under the same source lock as summary creation."""
from contextlib import contextmanager

from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from insurance_requests.models import InsuranceRequest
from summaries._current_user import get_current_user, set_current_user
from summaries.models import InsuranceSummary, StatusEvent, SummaryCompanyStatus as CompanyStatus

from .models import Decision, ExternalMark, Item, Letter
from .policy import Invalid, authorize, changed_labels, digest, fields, revision

ACTIVE = ('pending', 'queued', 'sending', 'unknown')
SUCCESS = ('accepted', 'partial')


def event_id(row):
    if not row:
        return ''
    event = StatusEvent.objects.filter(
        content_type=ContentType.objects.get_for_model(CompanyStatus), object_id=row.pk,
        to_status=CompanyStatus.REQUESTED,
    ).order_by('-pk').first()
    # Older manually requested rows may predate the event journal.
    return f'event:{event.pk}' if event else f'row:{row.pk}:{row.status_changed_at}'


def summary_row(source, company):
    return CompanyStatus.objects.filter(summary__request_id=source.pk, company=company).select_related('summary').first()


def successful(source):
    return Item.objects.filter(request_id=source.pk, letter__state__in=SUCCESS).exclude(
        letter__purpose='reminder').select_related('letter__dispatch').order_by('-letter__changed_at', '-pk')


def has_current_request(source):
    """Called for one emails_sent card, and under the source lock when creating a summary."""
    sent = successful(source).order_by().values_list('terms_revision', flat=True)
    external = ExternalMark.objects.filter(request_id=source.pk).values_list('terms_revision', flat=True)
    versions = set(sent.union(external))
    if versions:
        return revision(source) in versions
    # Historical manual statuses have no versioned evidence. Keep that path until a terms edit.
    return not (source.additional_data or {}).get('quote_resend_required')


def required(source, company):
    return Decision.objects.filter(request_id=source.pk, company=company, closed_at=None).first()


def unresolved(source):
    return Decision.objects.filter(request_id=source.pk, closed_at=None).select_related('company')


def set_flag(source):
    outstanding = unresolved(source).exists()
    if outstanding == bool(source.additional_data.get('quote_resend_required')):
        return
    if outstanding:
        source.additional_data['quote_resend_required'] = True
    else:
        source.additional_data.pop('quote_resend_required', None)
    source.save(update_fields=['additional_data', 'updated_at'])


def demand(source, company_id):
    current = revision(source)
    existing = unresolved(source).filter(company_id=company_id).first()
    if existing and existing.terms_revision == current:
        return
    if existing:
        existing.closed_at, existing.reason = timezone.now(), 'superseded'
        existing.save()
    Decision.objects.create(request_id=source.pk, company_id=company_id, terms_revision=current)


def after_edit(source, before):
    """Called under the InsuranceRequest edit lock, after all legacy checks."""
    # Bound forms may carry a non-UTC timestamp or stripped Decimal scale.
    source.refresh_from_db()
    current = fields(source)
    if current == before:
        return
    state = source.additional_data
    if source.email_body or source.email_subject:
        state['email_update_required'] = True
        state['mail_changed_fields'] = changed_labels(before, current)
    companies = set(successful(source).values_list('letter__company_id', flat=True))
    companies.update(CompanyStatus.objects.filter(
        summary__request_id=source.pk, status__in=('requested', 'declined', 'offered'),
    ).values_list('company_id', flat=True))
    companies.update(unresolved(source).values_list('company_id', flat=True))
    for company_id in companies:
        demand(source, company_id)
    if companies or source.status == 'emails_sent':
        state['quote_resend_required'] = True
    if companies:
        state['quote_offer_review_required'] = True
    source.save(update_fields=['additional_data', 'updated_at'])


@transaction.atomic
def waive(user, decision_id, reason, note):
    key = Decision.objects.only('request_id').get(pk=decision_id)
    source = InsuranceRequest.objects.select_for_update().get(pk=key.request_id)
    authorize(user, [source], writing=True)
    row = Decision.objects.select_for_update().get(pk=decision_id)
    if row.closed_at or revision(source) != row.terms_revision:
        raise Invalid('Решение уже принято или условия изменились.')
    if reason not in dict(Decision.REASONS) or (reason == 'other' and not note.strip()):
        raise Invalid('Выберите причину и поясните вариант «Другое».')
    row.actor_id, row.closed_at = user.pk, timezone.now()
    row.reason, row.explanation = reason, note.strip()
    row.save()
    set_flag(source)


def mark_external(source, user):
    ExternalMark.objects.create(request_id=source.pk, actor_id=user.pk, terms_revision=revision(source))
    if not unresolved(source).exists():
        source.additional_data.pop('quote_resend_required', None)


def reminder_check(source, company, now=None):
    row = summary_row(source, company)
    if not row or row.summary.status != 'collecting' or row.status != 'requested':
        raise Invalid('Нужен открытый свод со статусом СК «Запрошена».')
    if not source.response_deadline or source.response_deadline >= (now or timezone.now()):
        raise Invalid('Срок ответа отсутствует или ещё не истёк.')
    if row.summary.offers.filter(company_name=company.name).exists() or (
            row.summary.insurer_responses.filter(company_name=company.name).exists()):
        raise Invalid('Ответ уже получен.')
    if required(source, company) or source.additional_data.get('email_update_required') or (
            source.additional_data.get('quote_resend_required') and not unresolved(source).exists()):
        raise Invalid('Сначала решите вопрос об изменении условий.')
    return event_id(row)


class History:
    """A fresh, bounded read per preview/approval. Never cache authorization across requests."""
    def __init__(self, request_ids, company_ids):
        pairs = Item.objects.filter(request_id__in=request_ids, letter__company_id__in=company_ids)
        self.active = set(pairs.filter(letter__state__in=ACTIVE).values_list('request_id', 'letter__company_id'))
        latest, attempts, accepted = {}, {}, {}
        rows = pairs.filter(letter__dispatch__confirmed_at__isnull=False).order_by(
            '-letter__dispatch__confirmed_at', '-pk').values_list(
            'pk', 'request_id', 'letter__company_id', 'letter__state', 'letter__purpose', 'letter__changed_at')
        for pk, source, company, state, purpose, changed_at in rows.iterator(chunk_size=250):
            key = source, company
            latest.setdefault(key, pk)
            if state not in ('cancelled', 'expired'):
                attempts.setdefault(key, pk)
            if state in SUCCESS and purpose != 'reminder':
                accepted[key] = max(accepted.get(key, (changed_at, pk)), (changed_at, pk))
        ids = set(latest.values()) | set(attempts.values()) | {pk for _, pk in accepted.values()}
        # A common letter may be referenced by many items. Fetch its contents once.
        items = Item.objects.filter(pk__in=ids).prefetch_related('letter').in_bulk()
        self.latest = {key: items[pk] for key, pk in latest.items()}
        self.attempts = {key: items[pk] for key, pk in attempts.items()}
        self.accepted = {key: items[pk] for key, (_, pk) in accepted.items()}
        self.needs = {(obj.request_id, obj.company_id): obj for obj in Decision.objects.filter(
            request_id__in=request_ids, company_id__in=company_ids, closed_at=None)}
        requested = CompanyStatus.objects.filter(
            summary__request_id__in=request_ids, company_id__in=company_ids, status=CompanyStatus.REQUESTED)
        statuses = list(requested.values_list('pk', 'summary__request_id', 'company_id', 'status_changed_at'))
        events = {}
        if statuses:
            events = dict(StatusEvent.objects.filter(
                content_type=ContentType.objects.get_for_model(CompanyStatus),
                object_id__in=[r[0] for r in statuses], to_status=CompanyStatus.REQUESTED,
            ).order_by('pk').values_list('object_id', 'pk'))
        self.events = {(src, company): (f'event:{events[pk]}' if pk in events else f'row:{pk}:{stamp}')
                       for pk, src, company, stamp in statuses}


def basis(source, company, kind, previous=None, *, index=None):
    """Business predecessor and event are rechecked both at preview and approval."""
    index = index or History([source.pk], [company.pk])
    key = source.pk, company.pk
    if key in index.active:
        raise Invalid('По этой заявке и СК уже есть незавершённое письмо. Откройте историю.')
    accepted = index.accepted.get(key)
    latest = index.latest.get(key)
    # Cancelled previews do not replace the last attempt, but still invalidate older approvals.
    attempt = index.attempts.get(key)
    refused = None
    event = index.events.get(key, '')
    need = index.needs.get(key)
    if kind == 'reminder':
        event = reminder_check(source, company)
    elif kind == 'quote':
        if accepted or need or event:
            raise Invalid('Эта СК уже запрошена. Выберите обновление или осознанный повтор.')
        if attempt and attempt.letter.state == 'failed':
            letter = attempt.letter
            recipients = letter.result.get('recipients', [])
            primary = {r['address'] for r in recipients if r['role'] == 'to'}
            if (not primary or primary != set(letter.content['to'])
                    or any(r.get('state') not in ('rejected', 'not_sent') for r in recipients)):
                raise Invalid('Для нового запроса нужна сверка отказа по всем основным получателям.')
            if attempt.terms_revision == revision(source):
                refused = sorted(digest(address.casefold()) for address in primary)
    elif kind == 'update':
        if not need or need.terms_revision != revision(source):
            raise Invalid('Нет ожидающего обновления для этой версии.')
        event = event or f'decision:{need.pk}'
    elif kind == 'resend':
        if not accepted or accepted.terms_revision != revision(source) or need:
            raise Invalid('Повтор доступен для ранее принятой текущей редакции.')
    elif kind == 'retry':
        if not previous or not attempt or attempt.letter_id != previous.pk or previous.state not in ('failed', 'partial'):
            raise Invalid('Повтор допустим только после подтверждённого отказа.')
        if attempt.terms_revision != revision(source):
            raise Invalid('Условия изменились. Перепроверьте заявку.')
        if previous.purpose == 'reminder':
            event = reminder_check(source, company)
    else:
        raise Invalid('Неизвестное действие.')
    # Bind the approval to the latest operation too, including a concurrent reminder.
    result = dict(previous=str(previous.pk if previous else accepted.letter_id) if previous or accepted else None,
                  event=event, latest=str(latest.letter_id) if latest else None)
    if refused:
        result['refused'] = refused
    return result


@contextmanager
def as_actor(actor_id):
    initial = get_current_user()
    set_current_user(User.objects.filter(pk=actor_id).first())
    try:
        yield
    finally:
        set_current_user(initial)


def sync_summary(source, summary):
    if summary.status != 'collecting':
        return
    done = set()
    for item in successful(source).filter(terms_revision=revision(source)).order_by('letter__changed_at', 'pk'):
        company_id = item.letter.company_id
        if company_id in done:
            continue
        done.add(company_id)
        row = CompanyStatus.objects.select_for_update().filter(
            summary=summary, company_id=company_id, status=CompanyStatus.UNDEFINED,
            status_changed_at__isnull=True, changed_by__isnull=True).first()
        if row:
            with as_actor(item.letter.dispatch.actor_id):
                row.status = CompanyStatus.REQUESTED
                row.changed_by = get_current_user()
                row.status_changed_at = item.letter.changed_at
                row.save()


def apply_success(source, item, letter):
    if letter.purpose == 'reminder':
        return
    current = revision(source)
    if item.terms_revision != current:
        # A delayed old observation must not reopen an already settled newer revision.
        resolved = Decision.objects.filter(request_id=source.pk, company=letter.company,
                                           terms_revision=current, closed_at__isnull=False).exists()
        if not resolved and not successful(source).filter(
                terms_revision=current, letter__company_id=letter.company_id).exists():
            demand(source, letter.company_id)
            set_flag(source)
        return
    if source.status in ('uploaded', 'email_generated'):
        with as_actor(letter.dispatch.actor_id):
            source.status = 'emails_sent'
            source.save(update_fields=['status', 'updated_at'])
    decision = required(source, letter.company)
    if decision and decision.terms_revision == current:
        decision.closed_at = letter.changed_at
        decision.actor_id = letter.dispatch.actor_id
        decision.letter = letter
        decision.reason = 'accepted'
        decision.save()
        set_flag(source)
    summary = InsuranceSummary.objects.select_for_update().filter(request_id=source.pk).first()
    if summary:
        sync_summary(source, summary)


@transaction.atomic
def observe(letter_id, result):
    letter = Letter.objects.select_for_update().get(pk=letter_id)
    if str(letter_id) != result.get('operation_id') or not letter.dispatch.confirmed_at:
        raise Invalid('Не совпадает номер отправки.')
    letter.checked_at = timezone.now()
    seq = result.get('change_seq')
    if type(seq) is not int or seq < 0:
        raise Invalid('Некорректная версия состояния.')
    if seq <= letter.change_seq or letter.state in (*SUCCESS, 'cancelled', 'expired', 'failed'):
        letter.save(update_fields=['checked_at'])
        return letter
    state = result.get('state')
    if state == 'draft':
        letter.save(update_fields=['checked_at'])
        return letter
    if state not in dict(Letter.STATES) or (letter.state == 'unknown' and state in ACTIVE):
        state = 'unknown'
    recipients = []
    for rec in result.get('recipients', []):
        if rec.get('role') in ('to', 'cc') and rec.get('address') in letter.content[rec['role']]:
            recipients.append({k: rec[k] for k in ('role', 'address', 'state', 'code') if k in rec})
    accepted = {r['address'] for r in recipients if r['role'] == 'to' and r['state'] == 'accepted'}
    if state in SUCCESS:
        state = ('accepted' if len(accepted) == len(letter.content['to']) else 'partial') if accepted else 'unknown'
    letter.result = dict(recipients=recipients, **{
        k: result.get(k, '') for k in ('reason_code', 'copy_status', 'message_id')})
    letter.change_seq, letter.state = seq, state
    letter.changed_at = parse_datetime(result.get('changed_at') or '') or timezone.now()
    letter.save()
    if state in SUCCESS:
        items = {item.request_id: item for item in letter.items.all()}
        for source in InsuranceRequest.objects.select_for_update().filter(pk__in=items).order_by('pk'):
            apply_success(source, items[source.pk], letter)
    return letter
