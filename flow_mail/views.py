"""Employee workflow, protected downloads and pre-delivery permission checks."""
import hashlib
import json
import secrets
import uuid
from urllib.parse import urlencode
from collections import Counter, defaultdict

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from insurance_requests.application_export import attachment_disposition, batch_members
from insurance_requests.decorators import user_required
from insurance_requests.models import InsuranceRequest

from . import composer, dispatch, ledger, staging
from .attachments import validate_file
from .client import MailError
from .display import describe_history
from .models import Decision, Dispatch, ExternalMark, Item, Letter, SavedEdit
from .policy import (
    Invalid, allowed, authorize, can_send, check_members, client, digest, fetch, manual_recipient,
    object_allowed, ready, review_required, snapshot,
)


def card(user, source):
    if not settings.FLOW_MAIL_ENABLED or not allowed(user, source):
        return {}
    letters = Letter.objects.filter(items__request_id=source.pk, dispatch__confirmed_at__isnull=False)
    counts = Counter(letters.values_list('state', flat=True))
    return dict(enabled=True, sending=can_send(user),
                counts=[(name, counts[s]) for s, name in Letter.STATES if counts[s]],
                unresolved=ledger.unresolved(source), reasons=Decision.REASONS)


def mail_problem(exc):
    if exc.code in ('route_changed', 'route_blocked', 'invalid_route', 'recipient_forbidden'):
        return 'Проверьте адреса в Полисах и откройте письмо заново.'
    if exc.code in ('recipient_limit', 'duplicate_recipient', 'invalid_recipient', 'missing_to'):
        return 'Проверьте адреса в полях «Кому» и «Копия».'
    return 'Не удалось подготовить письмо. Попробуйте ещё раз.'


def editor_fields(ctx, submitted):
    for text in ctx['texts']:
        for field in ('subject', 'body'):
            text[field] = submitted.get(field + '_' + text['key'], text[field])
    for row in ctx['rows']:
        if hasattr(submitted, 'getlist'):
            row['checked'] = not row.get('error') and str(row['company'].pk) in submitted.getlist('company')
        for variant in row['variants']:
            for field in ('subject', 'body'):
                variant[field] = submitted.get(field + '_' + variant['key'], variant.get(field, ''))
            key = variant['key']
            if ctx['previous'] or 'to_' + key not in submitted:
                continue
            # This hint is for redisplay only. prepare() always verifies the
            # server's stamp and compares recipients with the live rule.
            to, cc = submitted['to_' + key], submitted.get('cc_' + key, '')
            defaults = submitted.get('defaults_' + key)
            reason = submitted.get('override_' + key, '')
            if submitted.get('stamp_' + key) != variant['stamp']:
                # Refresh untouched automatic fields together. An old manual
                # pilot form can still contain a deliberately entered address.
                untouched = defaults == digest([to, cc]) if defaults else not reason.strip()
                if untouched and defaults != variant['defaults']:
                    continue
            variant.update(to=to, cc=cc, override=reason)


@transaction.atomic
def save_source(request, pk, kind, mode):
    """Only the explicit action for one original quote may update the shared text."""
    from insurance_requests.views import _mark_email_current

    if (kind, mode) != ('quote', 'single'):
        raise Invalid('Сохранить в заявке можно только исходный текст одной позиции.')
    source = fetch([pk], request.user, lock=True, writing=True)[pk]
    ready(source)
    if request.POST.get('source_version') != snapshot(source)[0]['request_revision']:
        raise Invalid('Заявка или письмо изменились. Сравните тексты.')
    source.email_subject, source.email_body = composer.checked_text(
        request.POST.get(f'subject_{pk}', ''), request.POST.get(f'body_{pk}', ''))
    _mark_email_current(source)
    fields = ['email_subject', 'email_body', 'additional_data', 'updated_at']
    if source.status == 'uploaded':
        source.status = 'email_generated'
        fields.append('status')
    source.save(update_fields=fields)
    return source


def restore_review(request, ctx, key):
    """Restore the author's inputs only. Rebuild version stamps, files and address rules."""
    try:
        group_id = uuid.UUID(key)
    except ValueError:
        raise Http404 from None
    group = get_object_or_404(Dispatch, pk=group_id, actor_id=request.user.pk,
                              origin_id=ctx['origin'].pk, mode=ctx['mode'], state='draft',
                              confirmed_at=None)
    dispatch.permissions(group, request.user, writing=True)
    edit = get_object_or_404(SavedEdit, pk=group.preview.get('editor_id'), actor_id=request.user.pk,
                             origin_id=group.origin_id, mode=group.mode)
    if edit.fields['kind'] != ctx['kind'] or ctx['previous']:
        raise Http404
    saved = {}
    had_extras = False
    for letter in group.letters.prefetch_related('items'):
        had_extras |= any(f.get('role') == 'extra' for f in letter.content['manifest']['files'])
        items = sorted(letter.items.all(), key=lambda item: item.position)
        for item in items:
            if (item.request_id not in ctx['snapshots']
                    or ctx['snapshots'][item.request_id][0]['request_revision'] != item.request_revision):
                raise Invalid('Заявка изменилась. Откройте актуальную версию и сравните с историей.')
        saved[f'{letter.company_id}_{items[0].request_id}'] = letter.content
    editor_fields(ctx, edit.fields)
    for row in ctx['rows']:
        for variant in row['variants']:
            content = saved.pop(variant['key'], None)
            if content:
                if not ctx['manual_recipient'] or group.preview.get('owner_review') == request.user.pk:
                    row['checked'] = not row.get('error')
                    # An explicit override is one complete set of recipients.
                    # Never mix a manual To with a new automatic Cc.
                    if ctx['manual_recipient'] or any(
                            content[role] != content.get('original_' + role) for role in ('to', 'cc')):
                        variant.update(to=', '.join(content['to']), cc=', '.join(content['cc']),
                                       override=content['override_reason'])
                    elif variant['route']['route_revision'] == content['route_revision']:
                        variant['override'] = content['override_reason']
    if saved:
        raise Invalid('Состав доступных компаний изменился. Проверьте получателей заново.')
    if had_extras:
        messages.info(request, 'Дополнительные файлы нужно приложить заново.')
    return edit.fields


@never_cache
@user_required
@require_POST
def upload(request, pk):
    source = get_object_or_404(InsuranceRequest, pk=pk)
    authorize(request.user, [source], writing=True)
    try:
        return JsonResponse(dict(upload_id=staging.stage(request, source)))
    except (Invalid, MailError) as exc:
        error = str(exc) if isinstance(exc, Invalid) else 'Не удалось проверить файл. Проверьте формат и подключение.'
        return JsonResponse(dict(error=error), status=409)


@never_cache
@user_required
@require_http_methods(['GET', 'POST'])
def editor(request, pk, previous_id=None):
    origin = get_object_or_404(InsuranceRequest, pk=pk)
    authorize(request.user, [origin], writing=True)
    previous = get_object_or_404(Letter, pk=previous_id, items__request_id=pk) if previous_id else None
    params = request.POST if request.method == 'POST' else request.GET
    kind = 'retry' if previous else params.get('kind', 'quote')
    mode = params.get('mode')
    if previous:
        mode = 'batch_common' if previous.dispatch.mode == 'batch_common' else 'single'
        dispatch.permissions(previous.dispatch, request.user)
    if not mode:
        mode = 'single'
        if kind == 'quote' and origin.source_batch_id and (origin.item_count or 0) > 1:
            members = batch_members(origin)
            try:
                authorize(request.user, members)
                check_members(members, 'batch_common')
                mode = 'batch_common'
            except (Invalid, PermissionDenied):
                pass
    base = dict(origin=origin, mode=mode, kind=kind, previous=previous, review_required=review_required(),
                manual_recipient=manual_recipient(request.user) and not previous, sending=can_send(request.user),
                reasons=composer.RESEND_REASONS, kinds=dict(Letter.KINDS), heading=dict(Letter.KINDS).get(kind))
    saved = None
    if request.method == 'POST':
        members = [origin] if mode == 'single' else batch_members(origin)
        authorize(request.user, members, writing=True)
        text_fields = {k: v[:50000] for k, v in params.items()
                       if k.startswith(('body_', 'subject_', 'override_')) or k in ('reason', 'explanation')}
        saved = SavedEdit.objects.create(actor_id=request.user.pk, origin_id=origin.pk, mode=mode,
                                         item_ids=[s.pk for s in members], fields=dict(text_fields, kind=kind))
    elif 'saved' in params:
        saved = get_object_or_404(SavedEdit, actor_id=request.user.pk, origin_id=pk, pk=params['saved'], mode=mode)
        fetch(saved.item_ids, request.user)
    try:
        if request.method == 'POST' and params.get('save') == 'source':
            origin = save_source(request, pk, kind, mode)
            base['origin'] = origin
            messages.success(request, 'Текст сохранён в заявке.')
        only = None
        if request.method == 'POST' and not params.get('save') and params.getlist('company'):
            selection = params.getlist('company')
            if len(selection) > 100 or any(not (value.isascii() and value.isdigit()
                                               and 0 < len(value) <= 18) for value in selection):
                raise Invalid('Проверьте список компаний.')
            only = [int(v) for v in selection]
        ctx = composer.plan(request.user, origin, mode, kind, previous, only=only)
        base['source_version'] = ctx['snapshots'][pk][0]['request_revision']
        if not previous:
            base['upload_context'] = staging.issue(request, ctx)
        if request.method == 'POST':
            base['saved'] = saved
            if params.get('save'):
                if params['save'] != 'source':
                    messages.success(request, 'Черновик сохранён.')
            else:
                staging.claim(request, ctx)
                ctx['editor_id'] = saved.pk
                group = composer.prepare(ctx, request.user, params, request.FILES)
                return redirect('flow_mail:detail', pk=group.pk)
        if saved:
            fields = params if request.method == 'POST' else saved.fields
            editor_fields(ctx, fields)
        elif params.get('edit'):
            fields = restore_review(request, ctx, params['edit'])
        else:
            fields = {}
        base.update(selected_reason=fields.get('reason', ''), explanation=fields.get('explanation', ''))
        base.update(ctx)
        # Keep the editor for saved texts and failed submissions, even if a
        # company becomes unavailable while the employee is writing.
        if (request.method == 'GET' and not saved and not params.get('edit')
                and all(row.get('error') for row in ctx['rows'])):
            blocked = defaultdict(list)
            for row in ctx['rows']:
                blocked[row['error']].append(row['company'])
            base.update(no_choices=True, blocked_reasons=list(blocked.items()),
                        has_previous=any(row['past_letters'] for row in ctx['rows']))
    except (Invalid, MailError) as exc:
        members = [origin] if mode == 'single' else batch_members(origin)
        authorize(request.user, members, writing=True)
        base['stale_sources'] = [s for s in members if s.additional_data.get('email_update_required')]
        base.update(selected_reason=params.get('reason', ''), explanation=params.get('explanation', ''))
        base.update(error=str(exc) if isinstance(exc, Invalid) else
                    mail_problem(exc),
                    saved=saved)
        if 'ctx' in locals():
            base.update(ctx)
            if saved:
                editor_fields(ctx, params if request.method == 'POST' else saved.fields)
        return render(request, 'flow_mail/editor.html', base, status=409)
    return render(request, 'flow_mail/editor.html', base)


@never_cache
@user_required
@require_GET
def detail(request, pk):
    return _render_detail(request, pk)


def _render_detail(request, pk, *, status=200):
    group = get_object_or_404(Dispatch, pk=pk)
    members = dispatch.permissions(group, request.user)
    letters = list(group.letters.prefetch_related('items').order_by('company_id', 'pk'))
    expired = bool(group.expires_at and group.expires_at <= timezone.now() and not group.confirmed_at)
    origin = members.get(group.origin_id)
    invalid_recipients = dispatch.invalid_recipients(letters)
    edit_url = None
    if (group.actor_id == request.user.pk and group.state == 'draft' and group.preview.get('editor_id')
            and origin and letters and letters[0].kind != 'retry' and settings.FLOW_MAIL_ENABLED):
        edit_url = reverse('flow_mail:editor', args=[origin.pk]) + '?' + urlencode(
            dict(edit=group.pk, kind=letters[0].kind, mode=group.mode))
    return render(request, 'flow_mail/detail.html', dict(
        group=group, letters=letters, members=members.values(), totals=group.preview['totals'],
        etag=digest([(letter.state, letter.change_seq) for letter in letters]),
        proof=dispatch.approval_id(group), volume=digest(group.preview['totals']),
        author=User.objects.filter(pk=group.actor_id).first(), owner=group.actor_id == request.user.pk,
        origin=origin, expired=expired, edit_url=edit_url, review_required=review_required(),
        invalid_recipients=invalid_recipients,
        sending=not expired and not invalid_recipients and dispatch.eligible(group, request.user),
        watching=any(letter.state in ledger.ACTIVE for letter in letters),
    ), status=status)


@never_cache
@user_required
@require_POST
def action(request, pk, operation_id=None):
    group = get_object_or_404(Dispatch, pk=pk)
    dispatch.permissions(group, request.user)
    try:
        action_name = request.POST.get('action')
        if action_name == 'confirm' and not operation_id:
            dispatch.confirm(pk, request.user, request.POST.get('proof'), request.POST.get('volume'),
                             recipients=request.POST.get('approve_recipients'))
        elif action_name == 'cancel':
            if operation_id and not group.letters.filter(pk=operation_id).exists():
                raise Http404
            dispatch.cancel(group, request.user, operation_id)
        elif action_name == 'refresh' and not operation_id:
            dispatch.refresh(group)
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                group.refresh_from_db()
                changed = str(request.POST.get('etag')) != digest(list(
                    group.letters.order_by('company_id', 'pk').values_list('state', 'change_seq')))
                return JsonResponse(dict(changed=changed, unavailable=bool(group.issue)))
        else:
            raise Http404
    except (Invalid, MailError) as exc:
        messages.error(request, str(exc) if isinstance(exc, Invalid) else 'Не удалось завершить действие. Обновите историю.')
        return _render_detail(request, pk, status=409)
    return redirect('flow_mail:detail', pk=pk)


@never_cache
@user_required
@require_GET
def history(request, pk):
    origin = get_object_or_404(InsuranceRequest, pk=pk)
    authorize(request.user, [origin])
    letters = list(Letter.objects.filter(items__request_id=pk).filter(
        Q(dispatch__confirmed_at__isnull=False) | Q(dispatch__actor_id=request.user.pk)
    ).select_related('dispatch').defer('content', 'result', 'dispatch__preview').annotate(
        history_subject=F('content__manifest__subject'),
        history_to=F('content__manifest__to'),
    ).order_by('-dispatch__created_at', 'company_name', 'pk'))
    edits = list(SavedEdit.objects.filter(origin_id=pk, actor_id=request.user.pk).order_by('-saved_at'))
    all_ids = {i for edit in edits for i in edit.item_ids}
    by_group = defaultdict(set)
    for group_id, source_id in Item.objects.filter(
            letter__dispatch_id__in={letter.dispatch_id for letter in letters}
    ).values_list('letter__dispatch_id', 'request_id').distinct():
        by_group[group_id].add(source_id)
        all_ids.add(source_id)
    # Global staff access was checked above. An absent or now forbidden member hides the whole group.
    visible_ids = {source.pk for source in InsuranceRequest.objects.filter(pk__in=all_ids)
                   if object_allowed(request.user, source)}
    visible = [letter for letter in letters if by_group[letter.dispatch_id]
               and by_group[letter.dispatch_id] <= visible_ids]
    edits = [edit for edit in edits if edit.item_ids and set(edit.item_ids) <= visible_ids]
    marks = list(ExternalMark.objects.filter(request_id=pk).order_by('-created_at'))
    decisions = list(Decision.objects.filter(request_id=pk, closed_at__isnull=False).select_related('company'))
    describe_history(visible, marks, decisions)
    return render(request, 'flow_mail/history.html', dict(
        origin=origin, letters=visible, edits=edits, card=card(request.user, origin),
        review_required=review_required(), sending=can_send(request.user),
        marks=marks, decisions=decisions,
    ))


@never_cache
@user_required
@require_GET
def download(request, pk, file_id):
    letter = get_object_or_404(Letter.objects.select_related('dispatch'), pk=pk)
    dispatch.permissions(letter.dispatch, request.user)
    descriptor = next((f for f in letter.content['manifest']['files'] if f['upload_id'] == str(file_id)), None)
    if not descriptor:
        raise Http404
    try:
        data = client(letter.dispatch.executor).file(str(file_id), str(letter.pk))
        if len(data) != descriptor['size_bytes'] or hashlib.sha256(data).hexdigest() != descriptor['sha256']:
            raise Http404
        name = descriptor['filename']
        response = HttpResponse(data, content_type=validate_file(name, data))
    except (MailError, ValueError):
        raise Http404 from None
    response['Content-Disposition'] = attachment_disposition(name)
    response['X-Content-Type-Options'] = 'nosniff'
    add_never_cache_headers(response)
    return response


@user_required
@require_POST
def decision(request, pk):
    row = get_object_or_404(Decision, pk=pk)
    try:
        ledger.waive(request.user, pk, request.POST.get('reason'), request.POST.get('explanation', ''))
    except Invalid as exc:
        messages.error(request, str(exc))
    return redirect('flow_mail:history', pk=row.request_id)


@csrf_exempt
@require_POST
@never_cache
def check_reminder(request, pk):
    return _check_operation(request, pk, dispatch.reminder_allowed)


@csrf_exempt
@require_POST
@never_cache
def check_operation(request, pk):
    return _check_operation(request, pk, dispatch.operation_allowed)


def _check_operation(request, pk, allowed_operation):
    key = settings.FLOW_MAIL_CHECK_TOKEN
    if (not request.is_secure() or not key or key in settings.FLOW_MAIL_SCOPE_TOKENS.values()
            or key in (settings.FLOW_MAIL_API_TOKEN, settings.FLOW_SERVICE_TOKEN)
            or not secrets.compare_digest(request.headers.get('Authorization', '').encode(), ('Bearer ' + key).encode())):
        return JsonResponse({'allowed': False}, status=403)
    try:
        data = json.loads(request.body)
        valid = (isinstance(data, dict) and set(data) == {'actor_id', 'operation_id'}
                 and type(data['actor_id']) is int and data['operation_id'] == str(pk))
        return JsonResponse({'allowed': bool(valid and allowed_operation(pk, data['actor_id']))})
    except (ValueError, UnicodeError):
        return JsonResponse({'allowed': False}, status=400)
