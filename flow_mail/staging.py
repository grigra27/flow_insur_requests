"""Temporary receipts scoped to a single editor, employee, operation and revision."""
from datetime import timedelta
from hashlib import sha256
import json
import re
import uuid

from django.core import signing
from django.db import transaction
from django.utils import timezone

from . import composer
from .attachments import MAX_FILE_BYTES, validate_file
from .models import Dispatch, UploadBatch
from .policy import Invalid, digest

SALT = 'flow_mail.editor.extras.v1'
STALE = 'Проверка файлов устарела. Обновите редактор и выберите файлы заново.'


def purge_expired():
    UploadBatch.objects.filter(created_at__lte=timezone.now() - timedelta(hours=24)).delete()


def _scope(ctx):
    return digest([ctx['origin'].pk, ctx['executor'], ctx['kind'], ctx['mode'],
                   [record[0] for record in ctx['snapshots'].values()]])


def issue(request, ctx):
    return signing.dumps(dict(group=str(uuid.uuid4()), actor=request.user.pk,
                              session=digest(request.session.session_key), source=ctx['origin'].pk,
                              kind=ctx['kind'], mode=ctx['mode'], scope=_scope(ctx)), salt=SALT)


def _context(request, source, token):
    try:
        data = signing.loads(token, salt=SALT, max_age=3600)
    except signing.BadSignature:
        raise Invalid(STALE) from None
    if (data['actor'] != request.user.pk or data['source'] != source.pk
            or data['session'] != digest(request.session.session_key) or data['kind'] == 'retry'):
        raise Invalid(STALE)
    return data


def _locked(context):
    batch, _ = UploadBatch.objects.select_for_update().get_or_create(
        pk=context['group'], defaults={'actor_id': context['actor']})
    if batch.actor_id != context['actor'] or batch.claimed:
        raise Invalid(STALE)
    return batch


def stage(request, source):
    params = request.POST
    if set(request.FILES) != {'file'} or len(request.FILES.getlist('file')) != 1:
        raise Invalid('Загружайте по одному файлу.')
    context = _context(request, source, params.get('context', ''))
    key = params.get('variant', '')
    if not re.fullmatch(r'[1-9][0-9]{0,17}_[1-9][0-9]{0,17}', key):
        raise Invalid(STALE)
    ctx = composer.plan(request.user, source, context['mode'], context['kind'], only=[int(key.split('_')[0])])
    variant = next((v for row in ctx['rows'] if not row.get('error')
                    for v in row['variants'] if v['key'] == key), None)
    if not variant or _scope(ctx) != context['scope'] or variant['stamp'] != params.get('stamp'):
        raise Invalid(STALE)
    file = request.FILES['file']
    if not 0 < file.size <= MAX_FILE_BYTES:
        raise Invalid('Нужен непустой файл размером до 15 МиБ.')
    data = file.read(MAX_FILE_BYTES + 1)
    try:
        validate_file(file.name, data)
    except ValueError:
        raise Invalid('Файл повреждён, имеет недопустимый формат, имя или размер.') from None
    uploads = composer.Uploads(ctx, Dispatch(id=context['group'], actor_id=request.user.pk))
    checksum = sha256(data).hexdigest()
    uploads.check_originals(ctx['sources'], file.name, len(data), checksum)
    pending = dict(filename=file.name, sha256=checksum, size_bytes=len(data), stamp=variant['stamp'])
    # Serialize quota reservations per editor without holding a lock over the HTTP call.
    with transaction.atomic():
        batch = _locked(context)
        receipts = batch.receipts.setdefault(key, [])
        if len(batch.receipts) > 100:
            raise Invalid('В одной группе допускается до 100 писем.')
        for item in receipts:
            if item['stamp'] != variant['stamp']:
                raise Invalid(STALE)
            if item['sha256'] == checksum and item['filename'] == file.name and item.get('upload_id'):
                return item['upload_id']
            if item['sha256'] == checksum or item['filename'].casefold() == file.name.casefold():
                raise Invalid('Уже выбран такой файл или файл с таким именем.')
        if len(receipts) >= 5:
            raise Invalid('К письму можно добавить до пяти файлов сверх комплекта.')
        if sum(item['size_bytes'] for item in receipts) + len(data) > MAX_FILE_BYTES:
            raise Invalid('Вложения одного письма превышают 15 МиБ.')
        receipts.append(pending)
        batch.save(update_fields=['receipts'])
    receipt = None
    try:
        receipt = ctx['api'].upload(context['group'], request.user.pk, file.name, data)
    finally:
        with transaction.atomic():
            batch = _locked(context)
            files = batch.receipts[key]
            files.remove(pending)
            if receipt:
                files.append(dict(pending, upload_id=receipt['upload_id']))
            if not files:
                del batch.receipts[key]
            batch.save(update_fields=['receipts'])
    return receipt['upload_id']


@transaction.atomic
def claim(request, ctx):
    """Resolve opaque upload IDs only against this editor. Raw client metadata is ignored."""
    if 'staged' not in request.POST:
        return
    if request.FILES or len(request.POST.getlist('staged')) != 1:
        raise Invalid('Не смешивайте загрузку файлов и готовые вложения.')
    context = _context(request, ctx['origin'], request.POST.get('upload_context', ''))
    if _scope(ctx) != context['scope']:
        raise Invalid(STALE)
    batch = _locked(context)
    try:
        sent = json.loads(request.POST['staged'])
    except (ValueError, RecursionError):
        raise Invalid(STALE) from None
    selected = set(request.POST.getlist('company'))
    variants = {v['key']: v for row in ctx['rows'] if str(row['company'].pk) in selected
                and not row.get('error') for v in row['variants']}
    if not isinstance(sent, dict) or not sent or not sent.keys() <= variants.keys():
        raise Invalid(STALE)
    extras = {}
    for key, ids in sent.items():
        if (not isinstance(ids, list) or not 0 < len(ids) <= 5 or not all(isinstance(i, str) for i in ids)
                or len(ids) != len(set(ids))):
            raise Invalid(STALE)
        receipts = {item['upload_id']: item for item in batch.receipts.get(key, [])
                    if item.get('upload_id') and item['stamp'] == variants[key]['stamp']}
        if not set(ids) <= receipts.keys():
            raise Invalid(STALE)
        extras[key] = [receipts[i] for i in ids]
    if any(not f.get('upload_id') for files in batch.receipts.values() for f in files):
        raise Invalid('Дождитесь окончания загрузки всех файлов.')
    batch.claimed = True
    batch.save(update_fields=['claimed'])
    ctx.update(upload_group=batch.pk, extras=extras)
