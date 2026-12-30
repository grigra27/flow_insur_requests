"""Authorisation and snapshot policy shared by preview, approval and reminder checks."""
import hashlib
import json
import re

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.core.validators import validate_email
from django.utils.module_loading import import_string

from insurance_requests.application_export import compatible_batch_property_terms
from insurance_requests.decorators import has_user_access
from insurance_requests.models import InsuranceRequest
from insurance_requests.seized import seized_issues
from summaries.models import InsuranceSummary
from summaries.response_sections import requested_risks
from summaries.services.insurer_response import v2_visible

from .client import MailClient, MailError
from .models import BranchMapping, CompanyMapping


class Invalid(ValueError):
    """Safe user-facing explanation. Never include server responses or typed addresses."""


def client(executor):
    config = settings.FLOW_MAIL_EXECUTORS.get(executor)
    if config:
        return MailClient(url=config['url'], token=config['token'])
    if executor == 'polis':
        return MailClient()
    raise MailError('executor_unavailable', 503)


def allowed(user, source):
    return user.is_active and has_user_access(user) and object_allowed(user, source)


def can_send(user):
    if not (settings.FLOW_MAIL_ENABLED and settings.FLOW_MAIL_SEND_ENABLED and user.is_active
            and has_user_access(user) and v2_visible(user)):
        return False
    if not settings.FLOW_MAIL_OWNER_ONLY:
        return True
    return bool(settings.FLOW_MAIL_OWNER_ID > 0 and user.pk == settings.FLOW_MAIL_OWNER_ID)


def review_required():
    return settings.FLOW_MAIL_OWNER_ONLY or settings.FLOW_MAIL_REVIEW_REQUIRED


def manual_recipient(user):
    # Only the restricted pilot starts with empty addresses. Employees still
    # review the actual recipients on the final screen before sending.
    return settings.FLOW_MAIL_OWNER_ONLY and can_send(user)


def object_allowed(user, source):
    check = getattr(settings, 'FLOW_MAIL_OBJECT_ACCESS', None)
    if isinstance(check, str):
        check = import_string(check)
    return not check or check(user, source)


def authorize(user, sources, writing=False):
    if not sources or not user.is_active or not has_user_access(user) or any(not object_allowed(user, s) for s in sources):
        raise PermissionDenied
    if writing and (not settings.FLOW_MAIL_ENABLED or not v2_visible(user)):
        raise PermissionDenied


def fetch(ids, user, *, lock=False, writing=False):
    ids = set(ids)
    qs = InsuranceRequest.objects.filter(pk__in=ids).order_by('pk')
    rows = list(qs.select_for_update() if lock else qs)
    if len(rows) != len(ids):
        raise PermissionDenied
    authorize(user, rows, writing)
    return {s.pk: s for s in rows}


def digest(value):
    encoded = json.dumps(value, sort_keys=True, cls=DjangoJSONEncoder, separators=(',', ':'))
    return hashlib.sha256(encoded.encode()).hexdigest()


# Deliberately omit internal annotations, file metadata, clocks and transport state.
LOCAL_FIELDS = {'updated_at', 'status', 'created_at', 'created_by', 'notes', 'additional_data',
                'manual_edits_count', 'parser_confidence', 'email_subject', 'email_body', 'id'}
POSITION_FIELDS = {'item_no', 'brand', 'model', 'condition', 'equipment_type', 'manufacturing_year',
                   'vehicle_info', 'power_or_capacity', 'acquisition_cost_value', 'object_description',
                   'source_object_count', 'object_class', 'object_brand', 'machine_kind', 'insurer_note',
                   'acquisition_cost_currency', 'property_kind_version'}


def fields(source):
    values = {f.name: digest(f.value_from_object(source))
              for f in source._meta.concrete_fields if f.name not in LOCAL_FIELDS}
    values['risks'] = digest(requested_risks(source))
    values['pledge'] = digest(source.pledge_terms)
    values['format'] = digest(source.is_parser_v2)
    return values


def revision(source):
    return digest(fields(source))


EMPTY_TEXT_DIGESTS = {digest(None), digest('')}


def changed_labels(old, new):
    # Compare historical empty values without changing the signed snapshots.
    changed = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    for key in InsuranceRequest.NULLABLE_TEXT_FIELDS:
        if key in changed and {old.get(key), new.get(key)} == EMPTY_TEXT_DIGESTS:
            changed.remove(key)
    if not changed:
        return ''
    labels = {f.name: str(f.verbose_name) for f in InsuranceRequest._meta.concrete_fields}
    labels.update(risks='РНПК и ОСВР', pledge='Условия залога', format='Формат',
                  summary='Свод', text='Письмо', warnings='Актуальность письма')
    return ', '.join(labels.get(f, f) for f in sorted(changed))


def snapshots(sources):
    summary_ids = dict(InsuranceSummary.objects.filter(request_id__in=[s.pk for s in sources])
                       .values_list('request_id', 'pk'))
    return {s.pk: snapshot(s, summary_ids) for s in sources}


def snapshot(source, summary_ids=None):
    data = fields(source)
    summary_id = (summary_ids.get(source.pk) if summary_ids is not None else
                  InsuranceSummary.objects.filter(request_id=source.pk).values_list('pk', flat=True).first())
    terms = digest(data)
    data.update(text=digest([source.email_subject, source.email_body]),
                warnings=digest(bool(source.additional_data.get('email_update_required'))),
                summary=digest(summary_id))
    return dict(request_id=source.pk, position=source.item_no or 1, summary_id=summary_id,
                terms_revision=terms, request_revision=digest(data)), data


def check_members(sources, mode):
    if mode == 'single':
        if len(sources) != 1:
            raise Invalid('Выберите одну заявку.')
        return
    if mode not in ('batch_common', 'batch_separate'):
        raise Invalid('Выберите режим отправки.')
    first = sources[0]
    size = first.item_count
    if not first.source_batch_id or not size or size < 2 or size != len(sources):
        raise Invalid('Состав партии неполный. Проверьте отсутствующие позиции.')
    if {s.item_no for s in sources} != set(range(1, size + 1)) or any(
        s.source_batch_id != first.source_batch_id or s.item_count != size for s in sources
    ) or set(InsuranceRequest.objects.filter(source_batch_id=first.source_batch_id)
             .values_list('pk', flat=True)) != {s.pk for s in sources}:
        raise Invalid('Состав или нумерация партии изменились.')
    if mode != 'batch_common':
        return
    def shared_fields(source):
        result = {k: v for k, v in fields(source).items() if k not in POSITION_FIELDS}
        # Existing uploads may assign defaults milliseconds apart. The quote
        # and input form display the deadline to the minute, not to the second.
        if source.response_deadline:
            result['response_deadline'] = digest(source.response_deadline.replace(second=0, microsecond=0))
        return result

    compare = shared_fields(first)
    for s in sources[1:]:
        current = shared_fields(s)
        detail = changed_labels(compare, current)
        if detail or not compatible_batch_property_terms(first, [s]):
            detail = detail or 'условия PDF'
            raise Invalid(f'Объект № {s.item_no}: различаются поля «{detail}». Выберите раздельный режим.')


def ready(source):
    if seized_issues(source):
        raise Invalid(f'Объект № {source.item_no or 1}: исправьте условия изъятого имущества.')
    if source.additional_data.get('email_update_required'):
        raise Invalid(f'Объект № {source.item_no or 1}: обновите текст письма.')


def mappings(company_ids, branch_names, executor, lock=False):
    companies = CompanyMapping.objects.filter(active=True, company_id__in=company_ids, executor=executor)
    branches = BranchMapping.objects.filter(active=True, branch__in=branch_names, executor=executor)
    if lock:
        companies, branches = companies.select_for_update(), branches.select_for_update()
    return ({row.company_id: row for row in companies.order_by('pk')},
            {row.branch: row for row in branches.order_by('pk')})


def mapping(company, branch, executor, lock=False, *, index=None):
    companies, branches = index or mappings([company.pk], [branch], executor, lock)
    c, b = companies.get(company.pk), branches.get(branch)
    if not c or not b or not c.ref or not b.ref or not company.is_active or company.is_other or (
            c.approved_name != company.name + '\n' + company.display_name):
        raise Invalid('Компания или филиал ещё не связаны с Полисами. Обратитесь к администратору.')
    return dict(insurer_ref=c.ref, branch_ref=b.ref, mapping_version=digest([c.version, b.version]))


def addresses(raw, cc=False):
    if not isinstance(raw, str) or re.search(r'[\x00-\x1f\x7f]', raw):
        raise Invalid('Недопустимые символы в адресе.')
    values = [s.strip() for s in re.split('[,;]', raw) if s.strip()]
    if not (0 if cc else 1) <= len(values) <= 10:
        raise Invalid('Укажите от 1 до 10 адресов в «Кому» и до 10 в «Копии».')
    try:
        for value in values:
            validate_email(value)
    except ValidationError:
        raise Invalid('Проверьте формат электронных адресов.') from None
    if len({v.casefold() for v in values}) != len(values):
        raise Invalid('Удалите повторяющиеся адреса.')
    return values


def resolve(api, company, branch, executor, *, index=None):
    refs = mapping(company, branch, executor, index=index)
    reply = api.resolve(dict(refs, purpose='quote'))
    state = reply.get('routing_state')
    if state not in ('ready', 'no_rule') or not reply.get('route_revision'):
        raise Invalid('Проверьте правило и контакты компании в Полисах.')
    route = dict(refs, route_revision=reply['route_revision'], state=state,
                 to=reply['to'] if state == 'ready' else [], cc=reply['cc'] if state == 'ready' else [],
                 contacts=reply.get('contacts', []))
    # Optional display data, scoped to this insurer and branch. Older executors
    # return just the permitted addresses. Ignore ambiguous case variants.
    names = reply.get('recipient_names')
    labels = {}
    if isinstance(names, dict):
        for email in (*route['to'], *route['cc'], *route['contacts']):
            name = names.get(email)
            if isinstance(name, str) and name.strip():
                key = email.casefold()
                label = ' '.join(name.split())
                labels[key] = label if labels.get(key, label) == label else ''
    route['recipient_names'] = {key: value for key, value in labels.items() if value}
    return route
