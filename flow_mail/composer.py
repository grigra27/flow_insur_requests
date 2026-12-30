"""Build an immutable per-company operation from employee-reviewed source text."""
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
import uuid

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import prefetch_related_objects
from django.utils.dateparse import parse_datetime
from django.utils import timezone
from openpyxl import load_workbook

from core.templates import EmailTemplateGenerator
from insurance_requests.application_export import batch_members, kit_filename, render_application_pdf
from summaries.models import InsuranceCompany

from .attachments import MAX_FILE_BYTES, validate_file
from .client import MailError
from .ledger import History, basis
from .models import Dispatch, Item, Letter
from .policy import (
    Invalid, addresses, authorize, changed_labels, check_members, client, digest, mappings, ready, resolve,
    can_send, manual_recipient, review_required, snapshots as source_snapshots,
)

RESEND_REASONS = {
    'requested_by_insurer': 'По просьбе СК', 'address_correction': 'Исправление адресата',
    'not_received': 'Не получили', 'other': 'Другое',
}
REASONS = {'quote': '', 'retry': 'rejected', 'reminder': 'overdue', 'update': 'terms_changed'}


def text_for(sources, kind, prior=None):
    s = sources[0]
    if kind == 'retry':
        return prior.content['subject'], prior.content['body']
    if kind == 'reminder':
        return (f'Напоминание по заявке {s.get_display_name()}',
                f'Коллеги, добрый день!\n\nНапоминаем о запросе по заявке {s.get_display_name()}. '
                'Просим сообщить о результате рассмотрения.')
    generator = EmailTemplateGenerator()
    data = dict(s.to_dict(), response_template_v2=True)
    if len(sources) == 1:
        subject = s.email_subject or generator.generate_subject(data)
        body = s.email_body or generator.generate_email_body(data)
    else:
        subject = f'Заявка на партию · {s.dfa_display} · {len(sources)} поз.'
        notes = {r.insurer_note.strip() for r in sources}
        details = [
            'Просим заполнить отдельный шаблон Excel для каждого объекта. '
            'Номер в начале имени файла соответствует номеру объекта.\n'
        ]
        for r in sources:
            details.append(f'Объект № {r.item_no} — {r.object_display_name}, {r.source_object_count or 1} ед.')
            if r.insurer_note.strip() and len(notes) > 1:
                details.append(f'Примечание к объекту № {r.item_no}\n{r.insurer_note.strip()}')
        if len(notes) == 1 and s.insurer_note.strip():
            details.append('\nПримечание к заявке\n' + s.insurer_note.strip())
        data.update(insurer_note='', item_count=len(sources))
        body = generator._after_greeting(generator.generate_email_body(data, batch_common=True), '\n'.join(details))
    if kind == 'update':
        subject = generator.UPDATE_SUBJECT_PREFIX + subject
        body = 'Направляем актуальные условия. Просим учесть изменения при расчёте.\n\n' + body
    return subject, body


def retry_addresses(prior):
    addresses_by_role = {'to': [], 'cc': []}
    rejected = ('rejected', 'not_sent') if prior.state == 'failed' else ('rejected',)
    for rec in prior.result.get('recipients', []):
        if rec['state'] in rejected:
            addresses_by_role[rec['role']].append(rec['address'])
    if not addresses_by_role['to']:
        raise Invalid('Нет подтверждённых отказов основных получателей.')
    return addresses_by_role


def plan(user, origin, mode, kind, previous=None, *, only=None):
    """Also rebuilt at POST. No client-supplied IDs or address-book versions are trusted."""
    authorize(user, [origin], writing=True)
    if kind not in dict(Letter.KINDS) or (kind == 'reminder' and mode != 'single'):
        raise Invalid('Выберите тип письма.')
    if kind == 'retry' and not previous:
        raise Invalid('Сначала выберите отклонённое письмо.')
    if previous and (('batch_common' if previous.dispatch.mode == 'batch_common' else 'single') != mode or kind != 'retry'):
        raise Invalid('Для повтора откройте исходное письмо в истории.')
    sources = [origin] if mode == 'single' else batch_members(origin)
    authorize(user, sources, writing=True)
    check_members(sources, mode)
    if previous:
        ids = set(previous.items.values_list('request_id', flat=True))
        if ids != {s.pk for s in sources}:
            raise PermissionDenied
    if kind != 'reminder':
        for s in sources:
            ready(s)
    executor = previous.dispatch.executor if previous else settings.FLOW_MAIL_EXECUTOR
    api = client(executor)
    snapshots = source_snapshots(sources)
    groups = [[s] for s in sources] if mode == 'batch_separate' else [sources]
    texts = []
    for group in groups:
        subject, body = text_for(group, kind, previous)
        texts.append(dict(key=str(group[0].pk), sources=group, subject=subject, body=body))
    companies = InsuranceCompany.objects.filter(is_active=True, is_other=False)
    if previous:
        companies = companies.filter(pk=previous.company_id)
    if only is not None:
        companies = companies.filter(pk__in=only)
    companies = list(companies)
    company_ids = [c.pk for c in companies]
    history = History(list(snapshots), company_ids)
    inaccessible = set(Item.objects.filter(
        letter_id__in={item.letter_id for item in history.accepted.values()}
    ).exclude(request_id__in=snapshots.keys()).values_list('letter_id', flat=True))
    branches = {s.branch for s in sources}
    links = mappings(company_ids, branches, executor)
    manual = manual_recipient(user) and not previous
    rows = []
    past_reminders = defaultdict(list)
    if kind == 'reminder':
        # Only dates and outcomes for this request. Access to a full letter
        # remains subject to checks on all objects included in its dispatch.
        for prior in Letter.objects.filter(
                items__request_id=origin.pk, purpose='reminder',
                dispatch__confirmed_at__isnull=False).select_related('dispatch').order_by('-dispatch__confirmed_at'):
            past_reminders[prior.company_id].append((prior.dispatch.confirmed_at, prior.get_state_display()))
    for company in companies:
        row = dict(company=company, variants=[], checked=False)
        if kind == 'reminder':
            row['reminders'] = past_reminders.get(company.pk, [])
        prior_letters, changes = {}, []
        for source in sources:
            past = history.accepted.get((source.pk, company.pk))
            if not past:
                continue
            labels = changed_labels(past.fields, snapshots[source.pk][1])
            if labels:
                changes.append((source.item_no or 1, labels))
            # Only show text that belongs entirely to this authorized selection.
            if past.letter_id not in inaccessible:
                prior_letters[past.letter_id] = past.letter
        row.update(past_letters=list(prior_letters.values()), changes=changes)
        try:
            routes = {branch: resolve(api, company, branch, executor, index=links) for branch in branches}
            # A contact rename must not affect the route stamp or invalidate uploads.
            names = {branch: route.pop('recipient_names', {}) for branch, route in routes.items()}
            row['available'] = not manual and all(r['state'] == 'ready' for r in routes.values())
            for text in texts:
                group = text['sources']
                route = routes[group[0].branch]
                origins = {s.pk: basis(s, company, kind, previous, index=history) for s in group}
                key = f"{company.pk}_{text['key']}"
                initial = retry_addresses(previous) if previous else route
                if manual:
                    initial = dict(to=[], cc=[])
                to, cc = ', '.join(initial['to']), ', '.join(initial['cc'])
                row['variants'].append(dict(
                    key=key, text=text, route=route, origins=origins,
                    recipient_names={} if manual else names[group[0].branch],
                    contact_options=[] if manual or previous else list(dict.fromkeys(
                        [*route['contacts'], *route['to'], *route['cc']])),
                    to=to, cc=cc, original_to=to, original_cc=cc, defaults=digest([to, cc]),
                    stamp=digest([origin.pk, user.pk, executor, mode, kind, origins, route, manual,
                                  [snapshots[s.pk][0] for s in group]]),
                ))
        except (Invalid, MailError) as exc:
            row['error'] = str(exc) if isinstance(exc, Invalid) else 'Адресная книга временно недоступна.'
            row['available'] = False
        rows.append(row)
    return dict(mode=mode, kind=kind, origin=origin, sources=sources, texts=texts, rows=rows,
                snapshots=snapshots, previous=previous, executor=executor, api=api,
                manual_recipient=bool(manual))


def checked_text(subject, body):
    if not subject.strip() or len(subject) > 255 or any(ord(c) < 32 or ord(c) == 127 for c in subject):
        raise Invalid('Проверьте тему письма, максимум 255 символов без переносов.')
    if not body.strip() or len(body) > 50000:
        raise Invalid('Проверьте текст письма, максимум 50 000 символов.')
    return subject, body.replace('\r\n', '\n')


def make_operation(ctx, row, variant, post):
    kind, previous = ctx['kind'], ctx['previous']
    key, text, route = variant['key'], variant['text'], variant['route']
    if post.get('stamp_' + key) != variant['stamp']:
        raise Invalid('Данные изменились. Ещё раз проверьте письмо и адреса.')
    subject = post.get('subject_' + key) or post.get('subject_' + text['key'], '')
    body = post.get('body_' + key) or post.get('body_' + text['key'], '')
    subject, body = checked_text(subject, body)
    to, cc = addresses(post.get('to_' + key, '')), addresses(post.get('cc_' + key, ''), True)
    if {v.casefold() for v in to} & {v.casefold() for v in cc}:
        raise Invalid('Один адрес указан в «Кому» и «Копия».')
    override = post.get('override_' + key, '').strip()
    changed = to != route['to'] or cc != route['cc']
    if previous:
        if (dict(to=to, cc=cc) != retry_addresses(previous) or subject != text['subject']
                or body != text['body']):
            raise Invalid('При повторе после ошибки письмо и адреса должны остаться прежними.')
    elif (changed or ctx.get('manual_recipient')) and not override:
        raise Invalid('Укажите причину выбора адресов.')
    reason, explanation = REASONS.get(kind), ''
    if kind == 'resend':
        reason, explanation = post.get('reason'), post.get('explanation', '').strip()
        if reason not in RESEND_REASONS or (reason == 'other' and not explanation):
            raise Invalid('Выберите причину повтора, для варианта «Другое» обязательно пояснение.')
    roots = list(variant['origins'].values())
    if kind == 'quote':
        current_to = {digest(address.casefold()) for address in to}
        if any(root.get('refused') and current_to.issubset(root['refused']) for root in roots):
            raise Invalid('Исправьте адрес «Кому» или выберите в истории повтор после ошибки.')
    prior = next((r['previous'] for r in roots if r['previous']), None)
    return dict(
        operation_id=str(uuid.uuid4()), kind=kind, to=to, cc=cc, override_reason=override,
        subject=subject, body=body, files=[], items=previous.content['items'] if previous else [ctx['snapshots'][s.pk][0] for s in text['sources']],
        previous_operation_id=prior, previous_event_id='' if prior else roots[0]['event'],
        reason_code=reason, reason_text=explanation,
        **{k: route[k] for k in ('insurer_ref', 'branch_ref', 'mapping_version', 'route_revision')},
    )


def make_xlsx(source, summary_id):
    from summaries.response_template import build_v2
    data = build_v2(source, summary_id)
    book = load_workbook(BytesIO(data), read_only=True)
    try:
        meta = book['_meta']
        if (meta['B2'].value, meta['B3'].value) != (summary_id, source.pk):
            raise Invalid('Шаблон ответа не соответствует заявке или своду.')
    finally:
        book.close()
    return data


class Uploads:
    """Generate a document once per scope. Retain only its receipt, not a whole batch of bytes."""
    def __init__(self, ctx, dispatch):
        self.group, self.ctx = dispatch, ctx
        self.files, self.by_hash, self.originals = {}, {}, {}

    def put(self, key, role, refs, name, generate):
        if key not in self.files:
            data = generate()
            try:
                validate_file(name, data)
            except ValueError:
                raise Invalid('Файл повреждён, имеет недопустимый формат, имя или размер.') from None
            checksum = sha256(data).hexdigest()
            if checksum not in self.by_hash:
                receipt = self.ctx['api'].upload(str(self.group.pk), self.group.actor_id, name, data)
                self.by_hash[checksum] = receipt
            receipt = self.by_hash[checksum]
            if receipt['filename'] != name:
                raise Invalid('Одинаковые файлы имеют разные имена. Проверьте дополнительные вложения.')
            self.files[key] = dict(receipt, role=role, request_refs=refs)
        return self.files[key]

    def check_originals(self, group, filename, size, file_hash):
        # A renamed input remains the original. Read only documents of matching size.
        prefetch_related_objects(group, 'attachments')
        for source in group:
            for item in source.attachments.all():
                if item.original_filename.casefold() == filename.casefold():
                    raise Invalid('Исходный файл заявки отправлять нельзя.')
                try:
                    if item.file.size != size:
                        continue
                    if item.pk not in self.originals:
                        checksum = sha256()
                        with item.file.open('rb') as f:
                            for chunk in f.chunks():
                                checksum.update(chunk)
                        self.originals[item.pk] = checksum.hexdigest()
                except (OSError, ValueError):
                    raise Invalid('Не удалось проверить дополнительный файл.') from None
                if self.originals[item.pk] == file_hash:
                    raise Invalid('Переименованный исходный файл заявки отправлять нельзя.')

    def build(self, variant, extras):
        group = variant['text']['sources']
        refs = [s.pk for s in group]
        if self.ctx['previous']:
            if extras:
                raise Invalid('Нельзя менять файлы при техническом повторе.')
            return list(self.ctx['previous'].content['manifest']['files'])
        staged = self.ctx.get('extras', {}).get(variant['key'], [])
        if len(extras) + len(staged) > 5:
            raise Invalid('К письму можно добавить до пяти файлов сверх комплекта.')
        if sum(f['size_bytes'] for f in staged) + sum(f.size for f in extras) > MAX_FILE_BYTES:
            raise Invalid('Вложения одного письма превышают 15 МБ.')
        result = []
        if self.ctx['kind'] != 'reminder':
            batch = len(group) > 1
            pdf_name = kit_filename(group[0], 'batch_application' if batch else 'application')
            result.append(self.put(('pdf', *refs), 'pdf', refs, pdf_name,
                                   lambda: render_application_pdf(group[0], batch=batch)))
            for source in group:
                summary_id = self.ctx['snapshots'][source.pk][0]['summary_id']
                result.append(self.put(('xlsx', source.pk), 'xlsx', [source.pk],
                                       kit_filename(source, 'response'),
                                       lambda s=source, sid=summary_id: make_xlsx(s, sid)))
        for extra in extras:
            if extra.size > MAX_FILE_BYTES:
                raise Invalid('Файл больше 15 МБ.')
            data = extra.read(MAX_FILE_BYTES + 1)
            self.check_originals(self.ctx['sources'], extra.name, len(data), sha256(data).hexdigest())
            result.append(self.put(('extra', id(extra)), 'extra', refs, extra.name, lambda: data))
            del data
        for receipt in staged:
            self.check_originals(self.ctx['sources'], receipt['filename'], receipt['size_bytes'], receipt['sha256'])
        result.extend(dict(f, role='extra', request_refs=refs) for f in staged)
        if len({f['filename'].casefold() for f in result}) != len(result):
            raise Invalid('Имена файлов внутри письма должны различаться.')
        if sum(f['size_bytes'] for f in result) > MAX_FILE_BYTES:
            raise Invalid('Вложения одного письма превышают 15 МБ.')
        return result


def verify_preview(dispatch, preview, planned):
    totals = dict(letters=len(planned), insurers=len({row['company'].pk for row, *_ in planned}),
                  objects=len({i['request_id'] for _, _, op, _ in planned for i in op['items']}), bcc=0)
    by_id = {op['operation_id']: op for op in preview['operations']}
    if len(preview['operations']) != len(planned) or not preview['preview_token']:
        raise Invalid('Не удалось проверить все письма. Повторите подготовку.')
    for _, _, op, files in planned:
        item = by_id.get(op['operation_id'])
        if not item or any(item[k] != op[k] for k in ('to', 'cc', 'items', 'kind', 'insurer_ref', 'branch_ref')):
            raise Invalid('Письма изменились. Подготовьте их заново.')
        signature = lambda f: (f['filename'], f['sha256'], f['size_bytes'], f['role'], f['request_refs'])
        if sorted(map(signature, files)) != sorted(map(signature, item['files'])):
            raise Invalid('Не совпал состав вложений.')
        if item['mime_size_bytes'] > 22 * 1024 * 1024:
            raise Invalid('Размер сформированного письма превышает 22 МБ.')
        if item['bcc_count'] != 1 and not (op['kind'] == 'retry' and item['bcc_count'] == 0):
            raise Invalid('Не подтверждена контрольная копия.')
        totals['bcc'] += item['bcc_count']
    if totals != preview['totals'] or preview['group_id'] != str(dispatch.pk):
        raise Invalid('Количество писем или получателей изменилось. Проверьте их ещё раз.')
    return by_id


def prepare(ctx, user, post, files):
    authorize(user, ctx['sources'], writing=True)
    selected = post.getlist('company')
    rows = [r for r in ctx['rows'] if str(r['company'].pk) in selected]
    if len(selected) != len(rows) or not rows or any(row.get('error') for row in rows):
        raise Invalid('Выберите компании и проверьте отмеченные ошибки.')
    if sum(len(r['variants']) for r in rows) > 100:
        raise Invalid('В одной группе допускается от 1 до 100 писем.')
    group = Dispatch(actor_id=user.pk, origin_id=ctx['origin'].pk, executor=ctx['executor'], mode=ctx['mode'])
    if ctx.get('upload_group'):
        group.pk = ctx['upload_group']
    uploads = Uploads(ctx, group)
    candidates, planned, seen = [], [], defaultdict(dict)
    for row in rows:
        for variant in row['variants']:
            try:
                op = make_operation(ctx, row, variant, post)
                for addr in op['to'] + op['cc']:
                    entries = seen[addr.casefold()]
                    company_id = row['company'].pk
                    entries[company_id] = entries.get(company_id, True) and bool(op['override_reason'])
                    if len(entries) > 1 and not all(entries.values()):
                        raise Invalid('Один адрес указан у разных компаний. Укажите причину для каждой из них.')
                candidates.append((row, variant, op))
            except Invalid as exc:
                raise Invalid(f"{row['company']}, объект № {variant['text']['sources'][0].item_no or 1}. {exc}") from None
    # Check all selected recipients and versions before building the first PDF.
    for row, variant, op in candidates:
        try:
            receipts = uploads.build(variant, files.getlist('extra_' + variant['key']))
        except Invalid as exc:
            raise Invalid(f"{row['company']}, объект № {variant['text']['sources'][0].item_no or 1}. {exc}") from None
        if op['kind'] != 'retry':
            op['files'] = [{k: f[k] for k in ('upload_id', 'role', 'request_refs')} for f in receipts]
        planned.append((row, variant, op, receipts))
    preview = ctx['api'].draft(dict(group_id=str(group.pk), actor_id=user.pk, mode=group.mode,
                                    operations=[p[2] for p in planned]))
    by_id = verify_preview(group, preview, planned)
    group.expires_at = parse_datetime(preview['expires_at'])
    if not group.expires_at or group.expires_at <= timezone.now():
        raise Invalid('Срок просмотра истёк.')
    group.preview = {k: preview[k] for k in ('preview_token', 'sender', 'reply_to', 'totals')}
    group.preview['sender_name'] = preview.get('sender_name', '')
    if ctx.get('editor_id'):
        group.preview['editor_id'] = str(ctx['editor_id'])
    if review_required() and can_send(user):
        # Keep the existing signed preview key, including for current staff.
        group.preview['owner_review'] = user.pk
    group.revision = preview['revision']
    with transaction.atomic():
        group.save(force_insert=True)
        letters, items = [], []
        for row, variant, op, _ in planned:
            manifest = by_id[op['operation_id']]
            company = row['company']
            facts = dict(op, manifest=manifest, original_to=variant['route']['to'], original_cc=variant['route']['cc'],
                         origins={str(k): val for k, val in variant['origins'].items()})
            # Keep only the selected contacts as seen at preview. These labels
            # stay in the local history, outside the executor request and MIME.
            selected_names = {addr.casefold(): variant['recipient_names'][addr.casefold()]
                              for addr in (*op['to'], *op['cc']) if addr.casefold() in variant['recipient_names']}
            if selected_names:
                facts['recipient_names'] = selected_names
            letter = Letter(
                id=op['operation_id'], dispatch=group, company=company, company_name=company.display_name,
                kind=op['kind'], purpose=ctx['previous'].purpose if ctx['previous'] else op['kind'],
                previous_id=op['previous_operation_id'], content=facts,
            )
            letters.append(letter)
            for info in op['items']:
                pk = info['request_id']
                root = variant['origins'][pk]
                items.append(Item(letter=letter, fields=ctx['snapshots'][pk][1],
                                  predecessor=root['previous'], event=root['event'],
                                  **{k: ctx['snapshots'][pk][0][k] for k in
                                     ('request_id', 'request_revision', 'terms_revision', 'position')}))
        Letter.objects.bulk_create(letters, batch_size=20)
        Item.objects.bulk_create(items, batch_size=100)
    return group
