"""
Представления для работы со страховыми заявками
"""
from django.shortcuts import render, redirect, get_object_or_404
from django.conf import settings
from flow_mail import ledger as mail_ledger, policy as mail_policy
from flow_mail.views import card as mail_card
from django.contrib import messages
from django.contrib.auth import login, logout
from django.http import JsonResponse, HttpResponse
from django.urls import reverse
from django.views.decorators.http import require_http_methods
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator, EmptyPage, PageNotAnInteger
from django.core.files import File
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import Count
from django.utils import timezone
from django.utils.text import get_valid_filename
import os
import tempfile
import logging
import uuid
from decimal import Decimal

from .models import InsuranceRequest, RequestAttachment, RequestFieldEdit
from .forms import (
    InsuranceRequestForm,
    EmailPreviewForm,
    CustomAuthenticationForm,
    RequestStatusForm,
    ParserV2ExcelUploadForm,
    ParserV2PreviewForm,
    ParserV2ObjectFormSet,
    parser_v2_object_initial_from_payload,
)
from .decorators import superuser_required, user_required
from .edit_tracking import build_edit_tracking
from .exporters import (
    build_request_export_filename,
    build_request_export_workbook,
)
from .application_export import (
    DifferentBatchPropertyTerms,
    build_application_filename,
    compatible_batch_property_terms,
    render_application_pdf,
    attachment_disposition,
    kit_filename,
)
from .security import (
    clear_login_failures,
    format_lockout_message,
    get_login_client_ip,
    get_login_lock_state,
    register_failed_login_attempt,
)
from .parsers.excel_v2 import ExcelRequestParserV2
from .plausibility import check_values as check_plausibility
from .branch_hint import apply_branch_hint
from .seized import apply_seized_preset, is_seized_filename, preset_for_form, seized_document_terms, seized_issues
from .request_kinds import REQUEST_KIND_CHOICES, request_dfa_search, request_kind_filter
from core.templates import EmailTemplateGenerator
from summaries.response_sections import requested_risks, risk_request_states


logger = logging.getLogger(__name__)
PARSER_V2_SESSION_KEY = 'parser_v2_drafts'


def _get_format_context_for_logging(application_type=None, application_format=None):
    """
    Создает строку контекста формата для логирования в views
    
    Args:
        application_type: Тип заявки ('legal_entity' или 'individual_entrepreneur')
        application_format: Формат заявки ('casco_equipment' или 'property')
        
    Returns:
        str: Строка формата "Format: имущество, Type: заявка от ИП"
    """
    if not application_type or not application_format:
        return "Format: unknown, Type: unknown"
    
    app_type_display = "заявка от ИП" if application_type == 'individual_entrepreneur' else "заявка от юр.лица"
    format_display = "КАСКО/спецтехника" if application_format == 'casco_equipment' else "имущество"
    return f"Format: {format_display}, Type: {app_type_display}"


def _get_detailed_format_context_for_logging(application_type=None, application_format=None):
    """
    Создает детальную строку контекста формата для логирования в views
    
    Args:
        application_type: Тип заявки ('legal_entity' или 'individual_entrepreneur')
        application_format: Формат заявки ('casco_equipment' или 'property')
        
    Returns:
        str: Строка формата "application_type: individual_entrepreneur, application_format: property"
    """
    if not application_type or not application_format:
        return "application_type: unknown, application_format: unknown"
    
    return f"application_type: {application_type}, application_format: {application_format}"


def _get_parser_v2_drafts(request):
    return request.session.get(PARSER_V2_SESSION_KEY, {})


def _store_parser_v2_draft(request, draft_id, draft):
    drafts = _get_parser_v2_drafts(request)
    drafts[draft_id] = draft
    request.session[PARSER_V2_SESSION_KEY] = drafts
    request.session.modified = True


def _pop_parser_v2_draft(request, draft_id):
    drafts = _get_parser_v2_drafts(request)
    draft = drafts.pop(draft_id, None)
    request.session[PARSER_V2_SESSION_KEY] = drafts
    request.session.modified = True
    return draft


def _get_parser_v2_draft(request, draft_id):
    return _get_parser_v2_drafts(request).get(draft_id)


def _save_parser_v2_upload(uploaded_file):
    original_name = os.path.basename(uploaded_file.name)
    safe_name = get_valid_filename(original_name) or 'insurance_request.xlsx'
    storage_path = f"parser_v2_uploads/{uuid.uuid4().hex}_{safe_name}"
    content = ContentFile(b''.join(uploaded_file.chunks()))
    return default_storage.save(storage_path, content)


def _get_parser_v2_file_path(storage_path):
    try:
        return default_storage.path(storage_path), None
    except NotImplementedError:
        suffix = os.path.splitext(storage_path)[1] or '.xlsx'
        temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        with default_storage.open(storage_path, 'rb') as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b''):
                temp_file.write(chunk)
        temp_file.close()
        return temp_file.name, temp_file.name


def _parser_v2_initial_data(draft_id, parse_result):
    data = parse_result.get('data', {}).copy()
    data['draft_id'] = draft_id
    return data


def _json_safe_value(value):
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_safe_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe_value(item) for item in value]
    return value


def _build_parser_v2_additional_data(draft, request_fields, user, tracking=None):
    parse_result = draft.get('parse_result', {})
    full_data = parse_result.get('data', {}) or {}
    parsed_payload = full_data.get('parser_v2_payload', {})
    application_type = parsed_payload.get('application_type', 'legal_entity')
    application_format = parsed_payload.get('application_format', 'casco_equipment')
    format_context = _get_format_context_for_logging(application_type, application_format)
    detailed_context = _get_detailed_format_context_for_logging(application_type, application_format)
    application_type_display = "заявка от ИП" if application_type == 'individual_entrepreneur' else "заявка от юр.лица"
    application_format_display = "КАСКО/спецтехника" if application_format == 'casco_equipment' else "имущество"

    return {
        'application_type': application_type,
        'application_format': application_format,
        'application_type_display': application_type_display,
        'application_format_display': application_format_display,
        'format_context': format_context,
        'detailed_context': detailed_context,
        'processed_by_user': user.username,
        'processing_timestamp': timezone.now().isoformat(),
        'parser_version': 'v2',
        'parser_v2': {
            'version': parse_result.get('parser_version'),
            # Коммит сборки образа (Dockerfile ARG APP_BUILD_SHA) — точный код парсера.
            'build': (os.environ.get('APP_BUILD_SHA') or '')[:12],
            'confidence': parse_result.get('confidence', 0),
            'warnings': parse_result.get('warnings', []),
            'source_map': parse_result.get('source_map', {}),
            'raw_debug': parse_result.get('raw_debug', {}),
            'parsed_payload': parsed_payload,
            # Полный снимок распознанных данных («до» правок оператора) —
            # нужен для diff по основным полям и для страницы сравнения.
            'original_data': _json_safe_value(full_data),
            'preview_fields': _json_safe_value(request_fields),
            'tracking': tracking or {},
            'source_file_name': draft.get('original_filename', ''),
            'created_from_preview': True,
            'created_by_user': user.username,
            'created_at': timezone.now().isoformat(),
        }
    }


def _attach_parser_v2_original_file(insurance_request, draft, *, cleanup_source=True):
    """Attach the original Excel to a created request.

    With cleanup_source=False the source file in storage is kept after the
    attach, so the same draft can be attached to several sibling requests in
    a batch (stage 4 splitting). The caller is responsible for deleting the
    storage file once after all siblings have been attached.
    """
    storage_path = draft.get('storage_path')
    original_filename = draft.get('original_filename') or os.path.basename(storage_path or '')
    if not storage_path or not default_storage.exists(storage_path):
        logger.warning("Parser V2 original file is missing for request #%s", insurance_request.pk)
        return None

    safe_name = get_valid_filename(os.path.basename(original_filename)) or 'insurance_request.xlsx'
    with default_storage.open(storage_path, 'rb') as source:
        attachment = RequestAttachment.objects.create(
            request=insurance_request,
            file=File(source, name=safe_name),
            original_filename=original_filename,
            file_type=os.path.splitext(original_filename)[1]
        )
    if cleanup_source:
        try:
            default_storage.delete(storage_path)
        except Exception as cleanup_error:
            logger.warning("Could not delete Parser V2 temporary file %s: %s", storage_path, cleanup_error)
    return attachment


def _parser_v2_object_fields(payload_object):
    """Translate one parser_v2 insured_objects[] entry into model field kwargs.

    Returns a dict ready to spread into InsuranceRequest(**kwargs). Decimal
    fields are decoded back from the string form used in payload.
    """
    from decimal import Decimal, InvalidOperation

    def _decimal(value):
        if value is None:
            return None
        try:
            return Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError):
            return None

    description = (
        payload_object.get('object_description')
        or payload_object.get('description')
        or ''
    )
    return {
        'brand': payload_object.get('brand') or None,
        'model': payload_object.get('model') or None,
        'condition': payload_object.get('condition') or None,
        'equipment_type': payload_object.get('equipment_type') or None,
        'power_or_capacity': payload_object.get('power_or_capacity') or None,
        'acquisition_cost_value': _decimal(payload_object.get('acquisition_cost_value')),
        'acquisition_cost_currency': payload_object.get('acquisition_cost_currency') or None,
        'object_description': description[:5000],
        'manufacturing_year': (payload_object.get('year') or '')[:255],
        'source_object_count': payload_object.get('source_object_count') or 1,
    }


def _build_common_request_kwargs(request_fields, additional_data, user):
    """Common kwargs duplicated to every sibling request in a V2 batch."""
    return {
        'client_name': request_fields['client_name'],
        'inn': request_fields['inn'],
        'insurance_type': request_fields['insurance_type'],
        'insurance_period': request_fields['insurance_period'],
        'dfa_number': request_fields['dfa_number'],
        'branch': request_fields['branch'],
        'manager_name': request_fields['manager_name'],
        'deal_status': request_fields['deal_status'],
        'franchise_type': request_fields['franchise_type'],
        'franchise_amounts': request_fields.get('franchise_amounts') or [],
        'franchise_unit': request_fields.get('franchise_unit') or 'rub',
        'has_installment': request_fields['has_installment'],
        'has_autostart': request_fields['has_autostart'],
        'has_casco_ce': request_fields['has_casco_ce'],
        'has_transportation': request_fields['has_transportation'],
        'transportation_departure': request_fields.get('transportation_departure') or '',
        'transportation_destination': request_fields.get('transportation_destination') or '',
        'transportation_days': request_fields.get('transportation_days'),
        'has_construction_work': request_fields['has_construction_work'],
        'key_completeness': request_fields['key_completeness'],
        'pts_psm': request_fields['pts_psm'],
        'creditor_bank': request_fields['creditor_bank'],
        'usage_purposes': request_fields['usage_purposes'],
        'telematics_complex': request_fields['telematics_complex'],
        'anti_theft_systems': request_fields.get('anti_theft_systems') or '',
        'insurance_territory': request_fields['insurance_territory'],
        'response_deadline': request_fields['response_deadline'],
        'notes': request_fields['notes'],
        'insurer_note': request_fields.get('insurer_note', ''),
        # Stage 2.2 — customer details
        'legal_address': request_fields.get('legal_address'),
        'postal_address': request_fields.get('postal_address'),
        'business_activity': request_fields.get('business_activity'),
        'birth_date': request_fields.get('birth_date'),
        'submission_date': request_fields.get('submission_date'),
        'lease_start_date': request_fields.get('lease_start_date'),
        'lease_end_date': request_fields.get('lease_end_date'),
        # Stage 2.3 — deal / insurance parameters
        'insured_party': request_fields.get('insured_party'),
        'is_pledged_property': request_fields.get('is_pledged_property', False),
        'is_seized_property': request_fields.get('is_seized_property', False),
        'request_insurance_sum_from_insurers': request_fields.get('request_insurance_sum_from_insurers', False),
        'insured_sum_type': request_fields.get('insured_sum_type'),
        'guard_conditions': request_fields.get('guard_conditions'),
        'property_location_right_holder': request_fields.get('property_location_right_holder'),
        'premium_frequency': request_fields.get('premium_frequency'),
        'additional_data': additional_data,
        'parser_confidence': (additional_data.get('parser_v2') or {}).get('confidence'),
        'created_by': user,
    }


def _record_request_field_edits(created, tracking):
    """Создать строки RequestFieldEdit для аналитики качества парсера.

    Общие правки (field_edits) записываются один раз на партию — к первой
    заявке, чтобы не множить их по сёстрам и не искажать агрегаты.
    Объектные правки (object_edits) пишутся к своей заявке по позиции.
    """
    field_edits = tracking.get('field_edits') or []
    object_edits = tracking.get('object_edits') or []
    if not field_edits and not object_edits:
        return

    def _row(instance, scope, edit):
        return RequestFieldEdit(
            request=instance,
            scope=scope,
            field_name=edit.get('field', ''),
            field_label=edit.get('label', ''),
            original_value=edit.get('original') or '',
            modified_value=edit.get('modified') or '',
            edit_type=edit.get('edit_type') or 'changed',
        )

    rows = [_row(created[0], 'common', edit) for edit in field_edits]
    for instance in created:
        position = (instance.item_no or 1) - 1
        if 0 <= position < len(object_edits):
            rows.extend(_row(instance, 'object', edit) for edit in object_edits[position])

    if rows:
        RequestFieldEdit.objects.bulk_create(rows)


def _create_requests_with_splitting(*, request_fields, additional_data, object_kwargs_list, draft, user):
    """Stage 4 splitting: produce N sibling InsuranceRequest rows from a
    single Excel upload.

    `object_kwargs_list` is a list of dicts with per-object model fields
    (built from the formset in stage 4.2, after skipped objects are
    filtered out).

    - empty list → fall back to a single request using the form's
      object_description / condition / manufacturing_year (the parser found no object row).
    - 1 entry → create a single request, no source_batch_id / item_no /
      item_count (these stay NULL; user-confirmed default in stage 4 design).
    - N ≥ 2 entries → one source_batch_id (UUID), N rows with item_no=1..N
      and item_count=N. Common fields are duplicated; per-object fields
      (brand/model/condition/cost/...) come from each object_kwargs_list[i].

    The original Excel is attached to every created request; the source file
    in storage is removed once after the loop.
    """
    common = _build_common_request_kwargs(request_fields, additional_data, user)
    if owner := request_fields.get('pledge_owner_name'):
        common['additional_data'] = {**additional_data, InsuranceRequest.PLEDGE_OWNER_KEY: owner}
    created: list = []

    # Per-request manual-edit count = common field edits + this sibling's
    # object edits (by creation position). Denormalized into
    # manual_edits_count so the list/admin/analytics avoid parsing JSON.
    tracking = (additional_data.get('parser_v2') or {}).get('tracking') or {}
    field_edit_count = len(tracking.get('field_edits') or [])
    object_edits = tracking.get('object_edits') or []

    def _edit_count_for(position):
        count = field_edit_count
        index = position - 1
        if 0 <= index < len(object_edits):
            count += len(object_edits[index])
        return count

    with transaction.atomic():
        if not object_kwargs_list:
            # Объектов не распознано — объект из полей общей формы (описание, состояние, год).
            instance = InsuranceRequest.objects.create(
                object_description=request_fields['object_description'] or (
                    'Объект страхования не указан' if common['is_pledged_property'] else 'Предмет лизинга не указан'
                ),
                is_attachment_equipment=request_fields.get('is_attachment_equipment', False),
                condition=request_fields.get('condition') or None,
                manufacturing_year=request_fields['manufacturing_year'],
                manual_edits_count=_edit_count_for(1),
                **common,
            )
            created.append(instance)
        elif len(object_kwargs_list) == 1:
            instance = InsuranceRequest.objects.create(
                manual_edits_count=_edit_count_for(1),
                **object_kwargs_list[0],
                **common,
            )
            created.append(instance)
        else:
            batch_id = uuid.uuid4()
            item_count = len(object_kwargs_list)
            if settings.FLOW_MAIL_ENABLED and not common['response_deadline']:
                # One deadline for the whole upload, even if the form left it blank.
                from core.business_time import response_deadline
                common['response_deadline'] = response_deadline()
            for idx, object_kwargs in enumerate(object_kwargs_list, start=1):
                instance = InsuranceRequest.objects.create(
                    source_batch_id=batch_id,
                    item_no=idx,
                    item_count=item_count,
                    manual_edits_count=_edit_count_for(idx),
                    **object_kwargs,
                    **common,
                )
                created.append(instance)

            # Sync created_at across siblings so the request_list query
            # (-created_at, source_batch_id, item_no) groups them together
            # in the right order. Without this every sibling gets its own
            # auto_now_add timestamp from the loop above and they end up
            # interleaved with other requests.
            batch_created_at = created[0].created_at
            InsuranceRequest.objects.filter(pk__in=[r.pk for r in created]).update(
                created_at=batch_created_at
            )
            for r in created:
                r.created_at = batch_created_at

        # Записываем нормализованные строки правок для аналитики (фаза 4).
        _record_request_field_edits(created, tracking)

    # Attach the original Excel to every sibling, clean storage at the end.
    last_index = len(created) - 1
    for idx, instance in enumerate(created):
        _attach_parser_v2_original_file(instance, draft, cleanup_source=(idx == last_index))

    return created


def _plausibility_warnings(parse_result, insured_objects):
    """Проверки правдоподобия распознанных значений для превью (analytics_redesign_2026_09, 5.4)."""
    # anchor — имя поля формы (для подсветки у поля), object_number — номер объекта партии.
    warnings = [
        {**warning, 'anchor': warning['field'], 'field': warning['label']}
        for warning in check_plausibility(parse_result.get('data') or {})
    ]
    objects = parser_v2_object_initial_from_payload(insured_objects)
    for number, object_values in enumerate(objects, start=1):
        prefix = f'Объект {number}: ' if len(objects) > 1 else ''
        warnings.extend(
            {**warning, 'object_number': number, 'field': prefix + warning['label']}
            for warning in check_plausibility(object_values)
        )
    return warnings


PREVIEW_WARNING_LABELS = {
    'insured_objects': 'Объекты в файле',
}


def _preview_warning_context(warnings, form):
    """Привязывает предупреждения превью к полям формы и объектам партии.

    Возвращает (warnings, field_warnings, object_warn_numbers): у каждого
    предупреждения появляются anchor (поле для перехода) и label (подпись поля
    вместо внутреннего имени); field_warnings — {поле: [сообщения]} для подсветки
    прямо у поля; object_warn_numbers — номера объектов с предупреждениями.
    """
    field_warnings = {}
    object_warn_numbers = set()
    annotated = []
    for warning in warnings:
        warning = dict(warning)
        anchor = warning.get('anchor') or warning.get('field')
        if anchor in form.fields:
            warning['anchor'] = anchor
            warning.setdefault('label', form.fields[anchor].label)
            if warning.get('field') == anchor:
                warning['label'] = form.fields[anchor].label
            field_warnings.setdefault(anchor, []).append(warning.get('message', ''))
        else:
            warning['anchor'] = ''
            warning['label'] = PREVIEW_WARNING_LABELS.get(warning.get('field'), warning.get('field'))
        if warning.get('object_number'):
            warning['label'] = warning.get('field')
            object_warn_numbers.add(warning['object_number'])
        annotated.append(warning)
    return annotated, field_warnings, object_warn_numbers


def _preview_seized_choice(draft):
    return draft.get('seized_choice', 'seized' if draft.get('seized_applied') else '')


def _preview_seized_confirmed(draft, seized):
    return (
        not is_seized_filename(draft.get('original_filename', ''))
        or _preview_seized_choice(draft) == ('seized' if seized else 'ordinary')
    )


def _with_seized_preset(post):
    updated = post.copy()
    for field, value in preset_for_form().items():
        updated[field] = str(value) if isinstance(value, bool) else value
    updated['seized_preset_applied'] = '1'
    return updated


def _choose_preview_scenario(post, draft, choice):
    """Update only this draft. Submitting the choice never creates a request."""
    checkbox = ParserV2PreviewForm.base_fields['is_pledged_property'].widget
    if choice == 'seized' and checkbox.value_from_datadict(post, {}, 'is_pledged_property'):
        return post, 'Снимите отметку «Залоговое имущество», чтобы выбрать изъятое.'
    previous_choice = _preview_seized_choice(draft)
    post = post.copy()
    post.pop('seized_decision', None)
    if choice == 'seized':
        if previous_choice != 'seized':
            draft['seized_before_preset'] = {field: post.get(field, '') for field in preset_for_form()}
            post = _with_seized_preset(post)
        post['is_seized_property'] = 'on'
    else:
        if previous_choice == 'seized':
            original = draft.get('seized_before_preset', {})
            for field, value in preset_for_form().items():
                submitted = post.get(field, '')
                unchanged = submitted.lower() in ('', 'false') if value is False else submitted == value
                if field in original and unchanged:
                    post[field] = original[field]
        post['is_seized_property'] = ''
        post['seized_preset_applied'] = ''
    draft['seized_choice'] = choice
    return post, ''


def _render_parser_v2_preview(request, draft_id, draft, preview_form=None, object_formset=None):
    parse_result = draft.get('parse_result', {})
    payload = (parse_result.get('data') or {}).get('parser_v2_payload') or {}
    insured_objects = payload.get('insured_objects') or []
    attachment_selected = draft.get('attachment_selected', False)
    if preview_form is None:
        initial = _parser_v2_initial_data(draft_id, parse_result)
        initial_seized = _preview_seized_choice(draft) == 'seized'
        initial.update(is_seized_property=initial_seized, seized_preset_applied='1' if initial_seized else '')
        initial['is_attachment_equipment'] = attachment_selected and not insured_objects
        preview_form = ParserV2PreviewForm(initial=initial)
    confidence = parse_result.get('confidence', 0) or 0

    batch_size = len(insured_objects)

    if object_formset is None:
        object_formset = ParserV2ObjectFormSet(
            initial=parser_v2_object_initial_from_payload(insured_objects, attachment_selected=attachment_selected),
            prefix='objects',
        )

    warnings, field_warnings, object_warn_numbers = _preview_warning_context(
        list(parse_result.get('warnings', [])) + _plausibility_warnings(parse_result, insured_objects),
        preview_form,
    )

    return render(request, 'insurance_requests/upload_excel_v2_preview.html', {
        'form': preview_form,
        'object_formset': object_formset,
        'warnings': warnings,
        'field_warnings': field_warnings,
        'object_warn_numbers': object_warn_numbers,
        'source_map': parse_result.get('source_map', {}),
        'confidence': confidence,
        'confidence_percent': int(confidence * 100),
        'original_filename': draft.get('original_filename', ''),
        'pledge_suggested': 'залог' in draft.get('original_filename', '').casefold(),
        'draft_id': draft_id,
        'parse_result': parse_result,
        'insured_objects': insured_objects,
        'dfa_suggestion': payload.get('dfa_suggestion') or '',
        'seized_suggested': is_seized_filename(draft.get('original_filename', '')),
        'seized_choice': _preview_seized_choice(draft),
        'seized_choice_pending': not _preview_seized_confirmed(draft, preview_form['is_seized_property'].value()),
        'batch_size': batch_size,
        'is_batch': batch_size >= 2,
        'attachment_selected_at_upload': attachment_selected,
        'has_objects': batch_size >= 1,
    })


def login_view(request):
    """Страница входа в систему с улучшенной обработкой ошибок"""
    if request.user.is_authenticated:
        return redirect('insurance_requests:request_list')
    
    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        client_ip = get_login_client_ip(request)
        current_lock_state = get_login_lock_state(request, username)
        form = CustomAuthenticationForm(request, data=request.POST)

        if current_lock_state.is_locked:
            lock_message = format_lockout_message(current_lock_state.remaining_seconds)
            form.add_error(None, lock_message)
            logger.warning(
                "Blocked login attempt from %s for username '%s' (scope=%s, remaining=%ss)",
                client_ip,
                username or '<empty>',
                current_lock_state.scope,
                current_lock_state.remaining_seconds,
            )
        elif form.is_valid():
            user = form.get_user()
            login(request, user)
            clear_login_failures(request, user.username)
            
            # Логируем успешный вход
            logger.info(f"User {user.username} successfully logged in from {client_ip}")
            
            # Добавляем сообщение о успешном входе
            messages.success(request, f'Добро пожаловать, {user.get_full_name() or user.username}!')
            
            # Перенаправляем на страницу, с которой пришел пользователь, или на главную
            next_url = request.GET.get('next')
            if next_url and next_url.startswith('/'):
                return redirect(next_url)
            else:
                return redirect('insurance_requests:request_list')
        else:
            failure_reason = getattr(form, 'failure_reason', None)
            failure_context = getattr(form, 'failure_context', {})

            if failure_reason == 'invalid_credentials':
                updated_lock_state = register_failed_login_attempt(request, username)
                logger.warning(
                    "Failed login attempt for username '%s' from %s (reason=%s, details=%s, locked=%s)",
                    username or '<empty>',
                    client_ip,
                    failure_reason,
                    failure_context,
                    updated_lock_state.is_locked,
                )

                if updated_lock_state.is_locked:
                    lock_message = format_lockout_message(updated_lock_state.remaining_seconds)
                    if '__all__' not in form.errors or lock_message not in form.errors['__all__']:
                        form.add_error(None, lock_message)
            else:
                logger.warning(
                    "Login form validation failed for username '%s' from %s (errors=%s)",
                    username or '<empty>',
                    client_ip,
                    form.errors,
                )
                messages.error(request, 'Пожалуйста, исправьте ошибки в форме.')
    else:
        form = CustomAuthenticationForm()
    
    return render(request, 'insurance_requests/login.html', {
        'form': form,
        'next': request.GET.get('next', '')
    })


def logout_view(request):
    """Выход из системы с улучшенной обработкой"""
    username = request.user.username if request.user.is_authenticated else 'Unknown'
    
    # Логируем выход из системы
    logger.info(f"User {username} logged out")
    
    logout(request)
    messages.success(request, 'Вы успешно вышли из системы')
    return redirect('login')


def access_denied_view(request):
    """Страница отказа в доступе"""
    user_groups = list(request.user.groups.values_list('name', flat=True)) if request.user.is_authenticated else []
    user_role = ', '.join(user_groups) if user_groups else 'Не авторизован'
    
    # Определяем требуемую роль на основе referrer или параметров
    required_role = request.GET.get('required', 'Администратор или Пользователь')
    
    return render(request, 'insurance_requests/access_denied.html', {
        'user_role': user_role,
        'required_role': required_role
    })


@user_required
def request_list(request):
    """Список всех заявок с поддержкой фильтрации по филиалу, дате и номеру ДФА"""
    # Получаем параметры фильтрации из GET запроса
    branch_filter = request.GET.get('branch', '').strip()
    month_filter = request.GET.get('month', '').strip()
    year_filter = request.GET.get('year', '').strip()
    dfa_filter = request.GET.get('dfa_filter', '').strip()
    
    # Начинаем с базового QuerySet
    request_kind = request.GET.get('request_kind', '')
    queryset = InsuranceRequest.objects.filter(request_kind_filter(request_kind))
    
    # Применяем фильтр по номеру ДФА с улучшенной обработкой ошибок
    dfa_filter_error = None
    if dfa_filter:
        try:
            # Валидация длины входных данных (максимум 100 символов)
            if len(dfa_filter) > 100:
                dfa_filter_error = f"Номер ДФА слишком длинный ({len(dfa_filter)} символов). Максимум 100 символов."
                logger.warning(f"DFA filter input too long: {len(dfa_filter)} characters from user {request.user.username} | Filter operation")
                # Обрезаем до 100 символов для продолжения работы
                dfa_filter = dfa_filter[:100]
            
            # Проверяем, что после обрезки пробелов строка не пустая
            if dfa_filter:
                # Применяем фильтр с обработкой исключений базы данных
                queryset = queryset.filter(request_dfa_search(dfa_filter))
                logger.debug(f"Applied DFA filter '{dfa_filter}' by user {request.user.username} | Filter operation")
            else:
                logger.debug(f"Empty DFA filter after stripping whitespace by user {request.user.username} | Filter operation")
                
        except Exception as e:
            # Логируем ошибку базы данных и продолжаем без DFA фильтра
            logger.error(f"Database error applying DFA filter '{dfa_filter}' by user {request.user.username}: {str(e)} | Filter operation")
            dfa_filter_error = "Ошибка при применении фильтра по номеру ДФА. Попробуйте другой запрос."
            # Сбрасываем dfa_filter чтобы не показывать некорректное значение в форме
            dfa_filter = ""
    
    # Применяем фильтры по дате
    if year_filter:
        try:
            year_int = int(year_filter)
            queryset = queryset.filter(created_at__year=year_int)
        except ValueError:
            # Игнорируем некорректные значения года
            pass
    
    if month_filter:
        try:
            month_int = int(month_filter)
            if 1 <= month_int <= 12:
                queryset = queryset.filter(created_at__month=month_int)
        except ValueError:
            # Игнорируем некорректные значения месяца
            pass

    # Фильтр по статусу (ссылки «Сейчас в работе» из футера)
    status_filter = request.GET.get('status', '').strip()
    status_labels = dict(InsuranceRequest.STATUS_CHOICES)
    if status_filter in status_labels:
        queryset = queryset.filter(status=status_filter)
    else:
        status_filter = ''

    # Счётчики на вкладках филиалов: все фильтры, кроме самого филиала
    branch_counts = dict(
        queryset.order_by().values_list('branch').annotate(count=Count('id'))
    )
    total_requests_count = sum(branch_counts.values())

    # Применяем фильтр по филиалу
    if branch_filter:
        queryset = queryset.filter(branch=branch_filter)

    # Сортируем по дате создания (новые сначала). Внутри одного «момента» —
    # сёстры партии идут подряд по item_no, чтобы оператор видел партию целым
    # блоком. Заявки без партии (V1 и одиночные V2) — без вторичной сортировки.
    queryset = queryset.order_by('-created_at', 'source_batch_id', 'item_no')
    
    # Применяем пагинацию. Размер страницы выбирается оператором из белого
    # списка, чтобы нельзя было запросить произвольно большой объём данных.
    PER_PAGE_OPTIONS = [30, 50, 100]
    DEFAULT_PER_PAGE = 30
    try:
        per_page = int(request.GET.get('per_page', DEFAULT_PER_PAGE))
    except (TypeError, ValueError):
        per_page = DEFAULT_PER_PAGE
    if per_page not in PER_PAGE_OPTIONS:
        per_page = DEFAULT_PER_PAGE

    paginator = Paginator(queryset, per_page)
    page_number = request.GET.get('page')
    
    try:
        requests = paginator.get_page(page_number)
    except PageNotAnInteger:
        # Если номер страницы не является числом, показываем первую страницу
        requests = paginator.get_page(1)
    except EmptyPage:
        # Если номер страницы больше максимального, показываем последнюю страницу
        requests = paginator.get_page(paginator.num_pages)

    # Генерируем данные для фильтров
    # Получаем все доступные филиалы
    available_branches = InsuranceRequest.objects.values_list('branch', flat=True)\
                                                .distinct()\
                                                .exclude(branch__isnull=True)\
                                                .exclude(branch__exact='')\
                                                .order_by('branch')
    
    # Получаем доступные годы из дат создания заявок
    available_years = InsuranceRequest.objects.dates('created_at', 'year', order='DESC')\
                                             .values_list('created_at__year', flat=True)
    available_years = list(set(available_years))  # Убираем дубликаты
    available_years.sort(reverse=True)  # Сортируем по убыванию (новые годы сначала)
    
    # Список месяцев для выпадающего списка
    months = [
        (1, 'Январь'), (2, 'Февраль'), (3, 'Март'), (4, 'Апрель'),
        (5, 'Май'), (6, 'Июнь'), (7, 'Июль'), (8, 'Август'),
        (9, 'Сентябрь'), (10, 'Октябрь'), (11, 'Ноябрь'), (12, 'Декабрь')
    ]
    
    # Преобразуем параметры фильтров в числа для сравнения в шаблоне
    current_month = None
    current_year = None
    
    if month_filter:
        try:
            current_month = int(month_filter)
        except ValueError:
            pass
    
    if year_filter:
        try:
            current_year = int(year_filter)
        except ValueError:
            pass

    # Быстрые пресеты периода (по московскому времени) для чипов над таблицей.
    now_msk = timezone.localtime()
    if now_msk.month == 1:
        prev_month, prev_month_year = 12, now_msk.year - 1
    else:
        prev_month, prev_month_year = now_msk.month - 1, now_msk.year
    period_presets = {
        'this_month': {'month': now_msk.month, 'year': now_msk.year},
        'last_month': {'month': prev_month, 'year': prev_month_year},
        'this_year': {'year': now_msk.year},
    }

    context = {
        'requests': requests,
        'available_branches': available_branches,
        'available_years': available_years,
        'months': months,
        'current_branch': branch_filter,
        'current_month': current_month,
        'current_year': current_year,
        'current_dfa_filter': dfa_filter,
        'current_request_kind': request_kind,
        'request_kind_choices': REQUEST_KIND_CHOICES,
        'dfa_filter_error': dfa_filter_error,
        # Дополнительные данные для удобства работы с фильтрами
        'current_status': status_filter,
        'current_status_label': status_labels.get(status_filter, ''),
        'has_filters': bool(branch_filter or month_filter or year_filter or dfa_filter or status_filter or request_kind),
        'total_requests': paginator.count,
        'branch_counts': branch_counts,
        'total_requests_count': total_requests_count,
        # Данные пагинации
        'paginator': paginator,
        'page_obj': requests,
        'is_paginated': paginator.num_pages > 1,
        'current_per_page': per_page,
        'per_page_options': PER_PAGE_OPTIONS,
        'default_per_page': DEFAULT_PER_PAGE,
        'period_presets': period_presets,
    }
    
    return render(request, 'insurance_requests/request_list.html', context)


@user_required
def upload_excel_v2(request):
    """Основной загрузчик заявок на Parser V2 с предварительной проверкой."""
    if request.method == 'POST' and request.POST.get('draft_id'):
        draft_id = request.POST.get('draft_id')
        draft = _get_parser_v2_draft(request, draft_id)
        if not draft:
            messages.error(request, 'Черновик загрузки не найден. Загрузите файл еще раз.')
            return redirect('insurance_requests:upload_excel')

        post = request.POST
        choice = post.get('seized_decision')
        marked_name = is_seized_filename(draft.get('original_filename', ''))
        choosing = marked_name and choice in {'seized', 'ordinary'}
        if choosing:
            post, choice_error = _choose_preview_scenario(post, draft, choice)
            if choice_error:
                messages.error(request, choice_error)
            else:
                _store_parser_v2_draft(request, draft_id, draft)
        checkbox = ParserV2PreviewForm.base_fields['is_seized_property'].widget
        seized = checkbox.value_from_datadict(post, {}, 'is_seized_property')
        if (not marked_name and seized
                and not checkbox.value_from_datadict(post, {}, 'is_pledged_property')
                and not (post.get('seized_preset_applied') in {'1', 'True', 'true'} or draft.get('seized_applied'))):
            post = _with_seized_preset(post)
        form = ParserV2PreviewForm(post)
        parse_result = draft.get('parse_result', {})
        payload = (parse_result.get('data') or {}).get('parser_v2_payload') or {}
        insured_objects = payload.get('insured_objects') or []

        object_formset = ParserV2ObjectFormSet(
            request.POST,
            initial=parser_v2_object_initial_from_payload(
                insured_objects, attachment_selected=draft.get('attachment_selected', False),
            ),
            prefix='objects',
        ) if insured_objects else None

        if choosing or not _preview_seized_confirmed(draft, seized):
            if not choosing:
                messages.error(request, 'Подтвердите сценарий оформления в верхней части формы.')
            return _render_parser_v2_preview(request, draft_id, draft, preview_form=form, object_formset=object_formset)

        formset_valid = True if object_formset is None else object_formset.is_valid()

        form_valid = form.is_valid()
        if form_valid and formset_valid and object_formset and form.cleaned_data['insurance_type'] != 'страхование имущества':
            for obj_form in object_formset:
                if obj_form.cleaned_data.get('is_attachment_equipment') and not obj_form.cleaned_data.get('skip'):
                    obj_form.add_error('is_attachment_equipment', 'Навесное оборудование выбирается для вида «страхование имущества».')
                    formset_valid = False

        if form_valid and formset_valid:
            request_fields = form.to_request_fields()

            # Stage 4.2: per-object data comes from the formset (operator may
            # have edited fields). Skipped forms are dropped before creation.
            # object_pairs aligns each created object with its parsed «before»
            # snapshot, in creation order (position == item_no), for the
            # manual-edit tracking computed below.
            object_initials = parser_v2_object_initial_from_payload(insured_objects)
            object_pairs = []
            if object_formset is None:
                selected_object_kwargs = []
            else:
                selected_object_kwargs = []
                for idx, obj_form in enumerate(object_formset):
                    if obj_form.cleaned_data.get('skip'):
                        continue
                    selected_object_kwargs.append(obj_form.to_object_kwargs())
                    before_obj = object_initials[idx] if idx < len(object_initials) else {}
                    object_pairs.append((before_obj, obj_form.cleaned_data))

            tracking = build_edit_tracking(
                parse_result=parse_result,
                scalar_after=form.cleaned_data,
                object_pairs=object_pairs,
                has_objects=bool(insured_objects),
            )
            additional_data = _build_parser_v2_additional_data(
                draft, request_fields, request.user, tracking=tracking
            )

            if insured_objects and not selected_object_kwargs:
                messages.error(
                    request,
                    'Все объекты партии отмечены к пропуску — нечего создавать.'
                )
                return _render_parser_v2_preview(
                    request, draft_id, draft,
                    preview_form=form, object_formset=object_formset,
                )

            created_requests = _create_requests_with_splitting(
                request_fields=request_fields,
                additional_data=additional_data,
                object_kwargs_list=selected_object_kwargs,
                draft=draft,
                user=request.user,
            )

            _pop_parser_v2_draft(request, draft_id)

            warning_count = len(additional_data['parser_v2'].get('warnings', []))
            batch_size = len(created_requests)
            primary = created_requests[0]
            if marked_name and _preview_seized_choice(draft) == 'ordinary':
                logger.info('Confirmed non-seized import: actor_id=%s request_id=%s batch_id=%s',
                            request.user.pk, primary.pk, primary.source_batch_id)
            if batch_size > 1:
                messages.success(
                    request,
                    f'Создана партия из {batch_size} заявок через новый загрузчик. '
                    f'Первая: {primary.get_display_name()}.'
                )
            else:
                if warning_count:
                    messages.warning(
                        request,
                        f'Заявка {primary.get_display_name()} создана через новый загрузчик. '
                        f'Предупреждений разбора: {warning_count}. Проверьте данные перед дальнейшей работой.'
                    )
                else:
                    messages.success(
                        request,
                        f'Заявка {primary.get_display_name()} успешно создана через новый загрузчик.'
                    )

            logger.info(
                "Parser V2 created %d request(s) from file '%s' by user %s (batch_size=%d)",
                batch_size,
                draft.get('original_filename', ''),
                request.user.username,
                batch_size,
            )
            return redirect('insurance_requests:request_detail', pk=primary.pk)

        messages.error(request, 'Проверьте значения на странице предварительной проверки.')
        return _render_parser_v2_preview(
            request, draft_id, draft,
            preview_form=form, object_formset=object_formset,
        )

    if request.method == 'POST':
        upload_form = ParserV2ExcelUploadForm(request.POST, request.FILES)
        if upload_form.is_valid():
            uploaded_file = upload_form.cleaned_data['excel_file']
            storage_path = _save_parser_v2_upload(uploaded_file)
            parser_file_path, temp_copy_path = _get_parser_v2_file_path(storage_path)
            try:
                parse_result = ExcelRequestParserV2().parse(
                    parser_file_path,
                    original_filename=uploaded_file.name,
                )
            finally:
                if temp_copy_path:
                    try:
                        os.unlink(temp_copy_path)
                    except Exception as cleanup_error:
                        logger.warning("Could not delete Parser V2 temp copy %s: %s", temp_copy_path, cleanup_error)

            seized_applied = bool(upload_form.cleaned_data.get('seized_mode'))
            before_preset = {}
            if seized_applied:
                original = parse_result.to_session_dict()['data']
                before_preset = {
                    field: str(original.get(field) or '') for field in preset_for_form()
                }
                apply_seized_preset(parse_result)  # сценарий «Изъятое имущество» (6.8)
            apply_branch_hint(parse_result)  # филиал по истории менеджера, если в бланке нет (6.7)

            draft_id = uuid.uuid4().hex
            draft = {
                'storage_path': storage_path,
                'original_filename': uploaded_file.name,
                'parse_result': parse_result.to_session_dict(),
                'seized_applied': seized_applied,
                'attachment_selected': upload_form.cleaned_data['is_attachment_equipment'],
                'seized_before_preset': before_preset,
                'created_at': timezone.now().isoformat(),
                'created_by_user': request.user.username,
            }
            _store_parser_v2_draft(request, draft_id, draft)

            messages.info(
                request,
                'Файл разобран. Проверьте распознанные данные и создайте заявку.'
            )
            return _render_parser_v2_preview(request, draft_id, draft)

        for field, errors in upload_form.errors.items():
            for error in errors:
                messages.error(request, f'Ошибка загрузки файла ({field}): {error}')
    else:
        upload_form = ParserV2ExcelUploadForm()

    return render(request, 'insurance_requests/upload_excel_v2.html', {
        'form': upload_form,
    })


@user_required
def request_detail(request, pk):
    """Детальная информация о заявке"""
    insurance_request = get_object_or_404(InsuranceRequest, pk=pk)

    # Создаем форму для изменения статуса
    status_form = RequestStatusForm(initial={'status': insurance_request.status})

    # Stage 4.4: when this row belongs to a V2 batch, pull the siblings so
    # the template can render «В этой партии: N заявок» with links.
    batch_siblings = []
    batch_prev = batch_next = None
    batch_total = ''
    if insurance_request.source_batch_id and insurance_request.item_count and insurance_request.item_count > 1:
        batch_siblings = list(
            InsuranceRequest.objects
            .filter(source_batch_id=insurance_request.source_batch_id)
            .exclude(pk=insurance_request.pk)
            .order_by('item_no')
        )
        # Навигатор партии: соседние объекты по порядку и общая стоимость партии.
        current_no = insurance_request.item_no or 0
        batch_prev = next((s for s in reversed(batch_siblings) if (s.item_no or 0) < current_no), None)
        batch_next = next((s for s in batch_siblings if (s.item_no or 0) > current_no), None)
        batch_total = _batch_total_display([insurance_request] + batch_siblings)

    card = mail_card(request.user, insurance_request)
    kit = _insurer_kit(
        request.user, insurance_request,
        batch_siblings if compatible_batch_property_terms(insurance_request, batch_siblings) else [],
    )
    editor_url = _editor_url(insurance_request) if card.get('enabled') and kit else ''
    stale_siblings = [
        obj for obj in batch_siblings
        if editor_url and obj.additional_data.get('email_update_required')
        and mail_policy.object_allowed(request.user, obj)
    ]
    return render(request, 'insurance_requests/request_detail.html', {
        'request': insurance_request,
        'mail_card': card,
        'insurer_kit': kit,
        'editor_url': editor_url,
        'stale_siblings': stale_siblings,
        'status_form': status_form,
        'batch_siblings': batch_siblings,
        'batch_prev': batch_prev,
        'batch_next': batch_next,
        'batch_total': batch_total,
        'batch_property_terms_differ': not compatible_batch_property_terms(insurance_request, batch_siblings),
        'risk_states': risk_request_states(insurance_request),
        'email_update_required': bool(insurance_request.additional_data.get('email_update_required')),
        'seized_issues': seized_issues(insurance_request).values(),
    })


def _insurer_kit(user, insurance_request, batch_siblings):
    """Комплект для страховщика (шаблон ответа V2, docs/improvement_plans/insurer_response_v2.md):
    заявка PDF + шаблон ответа; для партии — PDF на всю партию + шаблон на каждый объект.
    Виден, когда шаблон V2 открыт пользователю (v2_visible); иначе — прежняя красная кнопка PDF в шапке."""
    from summaries.response_sections import required_sections
    from summaries.services.insurer_response import v2_visible

    if not v2_visible(user):
        return None

    def blocks_label(req):
        titles = [section.short_title or section.title for section in required_sections(req)]
        return 'блоки: ' + ', '.join(titles) if titles else 'без дополнительных блоков'

    if batch_siblings:
        objects = sorted([insurance_request, *batch_siblings], key=lambda r: r.item_no or 0)
        files = [{
            'kind': 'pdf', 'title': kit_filename(insurance_request, 'batch_application'),
            'subtitle': f'общие данные и таблица всех {len(objects)} объектов',
            'url': reverse('insurance_requests:export_batch_application', args=[insurance_request.pk]) + '?kit=1',
        }]
        files += [{
            'kind': 'xlsx', 'title': kit_filename(obj, 'response'),
            'subtitle': f'шаблон ответа · {blocks_label(obj)}',
            'url': reverse('insurance_requests:download_response_template', args=[obj.pk]),
            'current': obj.pk == insurance_request.pk,
            'label': ' · '.join(filter(None, [f'Объект {obj.item_no} из {len(objects)}', obj.object_display_name])),
        } for obj in objects]
        return _kit_layout({'is_batch': True, 'files': files})

    return _kit_layout({'is_batch': False, 'files': [
        {'kind': 'pdf', 'title': kit_filename(insurance_request, 'application'),
         'subtitle': 'A4' if insurance_request.insurer_note else 'A4 · 1 страница',
         'url': reverse('insurance_requests:export_request_application', args=[insurance_request.pk]) + '?kit=1'},
        {'kind': 'xlsx', 'title': kit_filename(insurance_request, 'response'),
         'subtitle': f'шаблон ответа · {blocks_label(insurance_request)}',
         'url': reverse('insurance_requests:download_response_template', args=[insurance_request.pk]),
         'current': True},
    ]})


def _kit_layout(kit):
    """Для карточки: PDF и шаблон этой заявки — большими кнопками, шаблоны остальных объектов партии — списком."""
    templates = kit['files'][1:]
    kit['pdf'] = kit['files'][0]
    kit['template'] = next(f for f in templates if f.get('current'))
    kit['others'] = [f for f in templates if not f.get('current')]
    return kit


def _seized_output_redirect(request, source):
    issues = seized_issues(source)
    if issues:
        messages.warning(request, 'Проверьте параметры изъятого имущества. ' + ' '.join(issues.values()))
        return redirect('insurance_requests:edit_request', pk=source.pk)
    return None


@user_required
def download_response_template(request, pk):
    """Шаблон ответа страховщика V2 для заявки (комплект для страховщика) — когда шаблон V2 виден
    пользователю (суперпользователь или RESPONSE_TEMPLATE_V2_FOR_ALL)."""
    from summaries.models import InsuranceSummary
    from summaries.response_template import build_v2
    from summaries.services.insurer_response import v2_visible

    if not v2_visible(request.user):
        return render(request, 'insurance_requests/access_denied.html',
                      {'required_role': 'Superuser'}, status=403)

    insurance_request = get_object_or_404(InsuranceRequest, pk=pk)
    blocked = _seized_output_redirect(request, insurance_request)
    if blocked:
        return blocked

    summary_id = InsuranceSummary.objects.filter(request=insurance_request).values_list('pk', flat=True).first()
    response = HttpResponse(
        build_v2(insurance_request, summary_id),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = attachment_disposition(kit_filename(insurance_request, 'response'))
    logger.info("Response template V2 for request %s downloaded by %s", pk, request.user.username)
    return response


def _batch_total_display(batch_requests):
    """Сумма стоимостей объектов партии в формате acquisition_cost_display.

    Стоимость объекта умножается на количество одинаковых строк файла
    (source_object_count): «3 штуки по 7,2 млн» — это 21,6 млн. Так же считает
    PDF на всю партию. Пусто, если у какого-то объекта нет стоимости или валюты
    различаются — тогда сумма ничего не говорит.
    """
    values = [r.acquisition_cost_value for r in batch_requests]
    currencies = {r.acquisition_cost_currency or '' for r in batch_requests}
    if not values or any(v is None for v in values) or len(currencies) > 1:
        return ''
    total = InsuranceRequest(
        acquisition_cost_value=sum(
            r.acquisition_cost_value * max(r.source_object_count or 1, 1) for r in batch_requests
        ),
        acquisition_cost_currency=currencies.pop() or None,
    )
    return total.acquisition_cost_display


@user_required
def export_batch_application(request, pk):
    """Одна «Заявка для страховой» в PDF на всю партию: общие данные и таблица всех объектов."""
    insurance_request = get_object_or_404(InsuranceRequest.objects.select_related('created_by'), pk=pk)
    if not insurance_request.source_batch_id or (insurance_request.item_count or 0) <= 1:
        return redirect('insurance_requests:export_request_application', pk=pk)

    from .application_export import batch_members

    for member in batch_members(insurance_request):
        blocked = _seized_output_redirect(request, member)
        if blocked:
            return blocked
    try:
        pdf_bytes = render_application_pdf(insurance_request, batch=True)
        filename = build_application_filename(insurance_request, batch=True)
        if request.GET.get('kit'):  # комплект для страховщика — понятное имя
            filename = kit_filename(insurance_request, 'batch_application')
    except DifferentBatchPropertyTerms:
        messages.warning(request, 'У объектов партии разные условия залога, виды имущества, виды страхования или страхователи. Скачайте PDF каждого объекта отдельно.')
        return redirect('insurance_requests:request_detail', pk=pk)
    except Exception as exc:
        logger.error(
            "Batch application PDF export failed for request %s by user %s: %s",
            pk, request.user.username, exc, exc_info=True,
        )
        messages.error(request, 'Не удалось сформировать PDF на всю партию.')
        return redirect('insurance_requests:request_detail', pk=pk)

    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = attachment_disposition(filename)
    logger.info("Batch application PDF generated for request %s by user %s: %s", pk, request.user.username, filename)
    return response


@user_required
def request_comparison(request, pk):
    """Страница сравнения «распознано из Excel / итог оператора» (фаза 2).

    Полная двухколоночная таблица всех полей заявки с подсветкой изменённых,
    плюс ссылка на исходный Excel-файл. Доступна только для заявок нового
    загрузчика, у которых сохранён снимок распознанных данных.
    """
    insurance_request = get_object_or_404(
        InsuranceRequest.objects.prefetch_related('attachments'),
        pk=pk,
    )

    if not insurance_request.is_parser_v2:
        messages.info(
            request,
            'Сравнение доступно только для заявок нового загрузчика (Parser V2).'
        )
        return redirect('insurance_requests:request_detail', pk=pk)

    scalar_rows = insurance_request.parser_v2_scalar_comparison()
    object_rows = insurance_request.parser_v2_object_comparison()
    all_rows = list(scalar_rows) + list(object_rows)
    changed_count = sum(1 for row in all_rows if row['changed'])
    changed_after_count = sum(1 for row in all_rows if row.get('changed_after_create'))
    original_attachment = insurance_request.attachments.first()

    return render(request, 'insurance_requests/request_comparison.html', {
        'request': insurance_request,
        'scalar_rows': scalar_rows,
        'object_rows': object_rows,
        'changed_count': changed_count,
        'changed_after_count': changed_after_count,
        'has_snapshot': insurance_request.parser_v2_has_original_snapshot,
        'original_attachment': original_attachment,
    })


@superuser_required
def export_request_database(request, pk):
    """Скачивание полной выгрузки данных заявки из базы в XLSX."""
    insurance_request = get_object_or_404(
        InsuranceRequest.objects.select_related('created_by').prefetch_related('attachments'),
        pk=pk,
    )

    format_context = "Format: unknown, Type: unknown"
    if insurance_request.additional_data:
        application_type = insurance_request.additional_data.get('application_type')
        application_format = insurance_request.additional_data.get('application_format')
        format_context = _get_format_context_for_logging(application_type, application_format)

    try:
        workbook_bytes = build_request_export_workbook(insurance_request)
        filename = build_request_export_filename(insurance_request)
    except Exception as exc:
        logger.error(
            "Request database export failed for request %s by user %s: %s | %s",
            pk,
            request.user.username,
            exc,
            format_context,
            exc_info=True,
        )
        messages.error(request, 'Не удалось сформировать выгрузку карточки заявки.')
        return redirect('insurance_requests:request_detail', pk=pk)

    response = HttpResponse(
        workbook_bytes,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'

    logger.info(
        "Request database export generated for request %s by user %s: %s | %s",
        pk,
        request.user.username,
        filename,
        format_context,
    )
    return response


@user_required
def export_request_application(request, pk):
    """Скачивание «Заявки для страховой» в PDF — только нужные поля.

    В отличие от export_request_database (полный дамп карточки), здесь
    выгружается чистый документ с набором данных для отправки заявки в
    страховую компанию (см. application_export.build_application_context).
    """
    insurance_request = get_object_or_404(
        InsuranceRequest.objects.select_related('created_by'),
        pk=pk,
    )

    blocked = _seized_output_redirect(request, insurance_request)
    if blocked:
        return blocked

    try:
        pdf_bytes = render_application_pdf(insurance_request)
        filename = build_application_filename(insurance_request)
        if request.GET.get('kit'):  # комплект для страховщика — понятное имя
            filename = kit_filename(insurance_request, 'application')
    except Exception as exc:
        logger.error(
            "Request application PDF export failed for request %s by user %s: %s",
            pk,
            request.user.username,
            exc,
            exc_info=True,
        )
        messages.error(request, 'Не удалось сформировать PDF заявки для страховой.')
        return redirect('insurance_requests:request_detail', pk=pk)

    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = attachment_disposition(filename)

    logger.info(
        "Request application PDF export generated for request %s by user %s: %s",
        pk,
        request.user.username,
        filename,
    )
    return response


def _risk_form_context(insurance_request):
    """Предпросмотр режимов считается серверным реестром для всех доступных сочетаний формы."""
    matrix = {}
    for insurance_type, _label in InsuranceRequest.INSURANCE_TYPE_CHOICES:
        for branch, _branch_label in InsuranceRequestForm.BRANCH_CHOICES:
            data = {
                'insurance_type': insurance_type,
                'branch': branch,
                'created_at': insurance_request.created_at,
                'rnpk_request_mode': 'auto',
                'osvr_request_mode': 'auto',
            }
            matrix[f'{insurance_type}|{branch}'] = risk_request_states(data)
    return {
        'risk_states': risk_request_states(insurance_request),
        'risk_auto_matrix': matrix,
    }


@user_required
def edit_request(request, pk):
    if request.method == 'POST':
        from summaries.models import PolicyLinkReservation
        from summaries.services.policy_reservation import reconcile

        pending = PolicyLinkReservation.objects.filter(summary__request_id=pk, state='pending')
        for reservation in pending.iterator():
            if not reconcile(reservation):
                break
    return _edit_request(request, pk)


@transaction.atomic
def _edit_request(request, pk):
    """Редактирование заявки с улучшенной предзаполнением формы"""
    queryset = InsuranceRequest.objects.select_for_update() if request.method == 'POST' else InsuranceRequest.objects
    insurance_request = get_object_or_404(queryset, pk=pk)
    
    if request.method == 'POST':
        mail_before = mail_policy.fields(insurance_request) if settings.FLOW_MAIL_ENABLED else None
        previous_risks = requested_risks(insurance_request)
        previous_quote = _email_quote_terms(insurance_request)
        previous_pledge = insurance_request.pledge_terms
        previous_seized = insurance_request.is_seized_property
        previous_terms = seized_document_terms(insurance_request)
        applying = request.POST.get('apply_seized_preset') == '1'
        post = request.POST
        if applying:
            checkbox = InsuranceRequestForm.base_fields['is_seized_property'].widget
            if (checkbox.value_from_datadict(post, {}, 'is_seized_property')
                    and not checkbox.value_from_datadict(post, {}, 'is_pledged_property')):
                post = _with_seized_preset(post)
                post.pop('apply_seized_preset', None)
                messages.info(request, 'Предзаполнение применено. Проверьте поля и сохраните заявку.')
        form = InsuranceRequestForm(post, instance=insurance_request)
        valid = form.is_valid()
        if valid and not applying:
            try:
                updated_request = form.save()
            except ValidationError as exc:
                form.add_error(None, exc)
                valid = False
        if valid and not applying:
            risks_changed = previous_risks != requested_risks(updated_request)
            seized_changed = previous_seized != updated_request.is_seized_property or (
                updated_request.is_seized_property and (previous_terms != seized_document_terms(updated_request) or risks_changed)
            )
            quote_changed = previous_quote != _email_quote_terms(updated_request)
            changed = risks_changed or previous_pledge != updated_request.pledge_terms or seized_changed or quote_changed
            if quote_changed and (updated_request.status == 'emails_sent' or hasattr(updated_request, 'summary')):
                state = dict(updated_request.additional_data or {})
                if updated_request.status == 'emails_sent':
                    state['quote_resend_required'] = True
                state['quote_offer_review_required'] = True
                updated_request.additional_data = state
                updated_request.save(update_fields=['additional_data', 'updated_at'])
            if seized_changed and (updated_request.status == 'emails_sent' or hasattr(updated_request, 'summary')):
                state = dict(updated_request.additional_data or {})
                if not state.get('seized_offer_review_required'):
                    state['seized_offer_review_required'] = True
                    updated_request.additional_data = state
                    updated_request.save(update_fields=['additional_data', 'updated_at'])
                messages.warning(
                    request, 'Проверьте ранее полученные предложения и действующую связь с «Полисами», если они есть.',
                )
            if _sync_email_warning(
                updated_request, previous_risks, previous_seized, previous_terms, seized_changed, previous_quote,
            ) and changed:
                messages.warning(
                    request,
                    'Изменились условия запроса страховщикам. Проверьте текст письма и скачайте актуальные документы.',
                )
                if updated_request.status == 'emails_sent':
                    messages.warning(
                        request,
                        'По заявке ранее были отправлены запросы страховщикам. Направьте актуализированное письмо и документы.',
                    )
            if mail_before is not None:
                mail_ledger.after_edit(updated_request, mail_before)
            issues = seized_issues(updated_request)
            if issues:
                messages.warning(request, 'Проверьте параметры изъятого имущества. ' + ' '.join(issues.values()))

            # Получаем информацию о формате для логирования
            format_info = ""
            format_context = "Format: unknown, Type: unknown"
            if updated_request.additional_data:
                application_type = updated_request.additional_data.get('application_type')
                application_format = updated_request.additional_data.get('application_format')
                format_context = _get_format_context_for_logging(application_type, application_format)
                
                format_display = updated_request.additional_data.get('application_format_display', 'неизвестно')
                type_display = updated_request.additional_data.get('application_type_display', 'неизвестно')
                format_info = f" (формат: {format_display}, тип: {type_display})"
            
            success_message = f'Заявка {insurance_request.get_display_name()} успешно обновлена{format_info}'
            messages.success(request, success_message)
            logger.info(f"Request {pk} updated by user {request.user.username}{format_info} | {format_context}")
            return redirect('insurance_requests:request_detail', pk=pk)
        else:
            # Log form errors for debugging with format information
            format_info = ""
            format_context = "Format: unknown, Type: unknown"
            if insurance_request.additional_data:
                application_type = insurance_request.additional_data.get('application_type')
                application_format = insurance_request.additional_data.get('application_format')
                format_context = _get_format_context_for_logging(application_type, application_format)
                
                format_display = insurance_request.additional_data.get('application_format_display', 'неизвестно')
                type_display = insurance_request.additional_data.get('application_type_display', 'неизвестно')
                format_info = f" (формат: {format_display}, тип: {type_display})"
            
            logger.warning(f"Form validation errors for request {pk}{format_info}: {form.errors} | {format_context}")
    else:
        # Initialize form with instance data
        form = InsuranceRequestForm(instance=insurance_request)
        
        # Log successful form initialization for debugging with format context
        format_context = "Format: unknown, Type: unknown"
        if insurance_request.additional_data:
            application_type = insurance_request.additional_data.get('application_type')
            application_format = insurance_request.additional_data.get('application_format')
            format_context = _get_format_context_for_logging(application_type, application_format)
        
        logger.debug(f"Form initialized for request {pk} with data: {insurance_request.to_dict()} | {format_context}")
    
    return render(request, 'insurance_requests/edit_request.html', {
        'form': form,
        'request': insurance_request,
        'seized_issues': seized_issues(form.cleaned_data if form.is_bound else insurance_request).values(),
        **_risk_form_context(insurance_request),
    })


def _stored_email_risks(additional_data):
    snapshot = (additional_data or {}).get('email_requested_risks')
    if not isinstance(snapshot, dict) or not {'rnpk', 'osvr'} <= set(snapshot):
        return None
    return {key: bool(snapshot[key]) for key in ('rnpk', 'osvr')}


def _email_quote_terms(source):
    return {
        'is_attachment_equipment': source.is_attachment_equipment,
        'insured_party': source.insured_party or '',
        # Пустое поле не меняет снимки, сделанные до миграции 0056.
        **({'insurer_note': source.insurer_note} if source.insurer_note else {}),
    }


def _email_quote_terms_changed(source):
    snapshot = (source.additional_data or {}).get('email_quote_terms')
    return snapshot is not None and snapshot != _email_quote_terms(source)


def _sync_email_warning(insurance_request, previous_risks, previous_seized, previous_terms, seized_changed, previous_quote):
    """Сверяет условия с сохранённым письмом, оставляя его текст без изменений."""
    current_quote = _email_quote_terms(insurance_request)
    if not (insurance_request.email_subject or insurance_request.email_body
            or (insurance_request.status == 'emails_sent' and (seized_changed or previous_quote != current_quote))):
        return False
    current_risks = requested_risks(insurance_request)
    current_pledge = insurance_request.pledge_terms
    additional_data = dict(insurance_request.additional_data or {})
    stored = bool(additional_data.get('email_update_required'))
    risk_snapshot = _stored_email_risks(additional_data)
    # Все письма до введения признака залога формировались в обычном режиме.
    pledge_snapshot = additional_data.get('email_pledge_terms', False)
    if risk_snapshot is None:
        # У старых писем без снимка рисков предупреждение может потребовать ручной проверки.
        risks_stale = stored or previous_risks != current_risks
    else:
        risks_stale = risk_snapshot != current_risks
    baseline_added = False
    seized_snapshot = additional_data.get('email_seized_property', previous_seized)
    terms_snapshot = additional_data.get('email_seized_terms')
    if seized_changed and terms_snapshot is None:
        terms_snapshot = previous_terms
        additional_data.update(email_seized_property=seized_snapshot, email_seized_terms=terms_snapshot)
        baseline_added = True
    seized_stale = seized_snapshot != insurance_request.is_seized_property or (
        insurance_request.is_seized_property and terms_snapshot is not None
        and terms_snapshot != seized_document_terms(insurance_request)
    )
    quote_snapshot = additional_data.get('email_quote_terms')
    if quote_snapshot is None and current_quote != previous_quote:
        quote_snapshot = previous_quote
        additional_data['email_quote_terms'] = quote_snapshot
        if risk_snapshot is None and not stored:
            additional_data['email_requested_risks'] = previous_risks
        baseline_added = True
    stale = bool(additional_data.get('mail_changed_fields')) or risks_stale or pledge_snapshot != current_pledge or seized_stale or (
        quote_snapshot is not None and quote_snapshot != current_quote
    )
    if stale != stored or baseline_added:
        if stale:
            additional_data['email_update_required'] = True
        else:
            additional_data.pop('email_update_required', None)
        insurance_request.additional_data = additional_data
        insurance_request.save(update_fields=['additional_data', 'updated_at'])
    return stale


def _mark_email_current(insurance_request):
    additional_data = dict(insurance_request.additional_data or {})
    additional_data.pop('mail_changed_fields', None)
    additional_data['email_requested_risks'] = requested_risks(insurance_request)
    additional_data['email_pledge_terms'] = insurance_request.pledge_terms
    additional_data['email_quote_terms'] = _email_quote_terms(insurance_request)
    additional_data['email_seized_property'] = insurance_request.is_seized_property
    if insurance_request.is_seized_property:
        additional_data['email_seized_terms'] = seized_document_terms(insurance_request)
    else:
        additional_data.pop('email_seized_terms', None)
    additional_data.pop('email_update_required', None)
    insurance_request.additional_data = additional_data


def _generate_email_content(insurance_request, user):
    template_generator = EmailTemplateGenerator()
    request_data = insurance_request.to_dict()
    from summaries.services.insurer_response import v2_visible
    request_data['response_template_v2'] = v2_visible(user)
    return (
        template_generator.generate_subject(request_data),
        template_generator.generate_email_body(request_data),
    )


def _editor_url(source):
    # Карточка показывает текст конкретного объекта, в том числе в партии.
    # Общая редакция формируется отдельно и не заменяет этот текст.
    path = reverse('flow_mail:editor', args=[source.pk])
    return path + '?mode=single' if (source.item_count or 0) > 1 else path


def _use_mail_editor(user, source):
    from summaries.services.insurer_response import v2_visible
    if not settings.FLOW_MAIL_ENABLED or not v2_visible(user):
        return False
    mail_policy.authorize(user, [source], writing=True)
    return True


def _prepare_letter(source, user):
    """Called under the request lock. Never replace a saved field on a status change."""
    fields = []
    if not source.email_subject or not source.email_body:
        subject, body = _generate_email_content(source, user)
        if not (source.email_subject or subject.strip()) or not (source.email_body or body.strip()):
            raise ValueError('Incomplete generated letter')
        if not source.email_subject and len(subject) > InsuranceRequest._meta.get_field('email_subject').max_length:
            raise ValueError('Generated subject too long')
        if not source.email_subject:
            source.email_subject = subject
            fields.append('email_subject')
        if not source.email_body:
            source.email_body = body
            fields.append('email_body')
        _mark_email_current(source)
        fields.append('additional_data')
    if source.status == 'uploaded':
        source.status = 'email_generated'
        fields.append('status')
    if fields:
        source.save(update_fields=[*fields, 'updated_at'])


@user_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def generate_email(request, pk):
    """Генерация письма для заявки"""
    insurance_request = get_object_or_404(InsuranceRequest.objects.select_for_update(), pk=pk)
    
    blocked = _seized_output_redirect(request, insurance_request)
    if blocked:
        return blocked

    use_editor = _use_mail_editor(request.user, insurance_request)
    if use_editor and not (insurance_request.email_subject or insurance_request.email_body):
        # Old bookmarks may still issue GET. Only an explicit POST writes a letter.
        if request.method == 'POST':
            try:
                _prepare_letter(insurance_request, request.user)
            except Exception:
                transaction.set_rollback(True)
                logger.error('Failed to prepare the first letter for request %s', pk)
                messages.error(request, 'Не удалось создать письмо. Проверьте данные заявки.')
                return redirect('insurance_requests:request_detail', pk=pk)
        return redirect(_editor_url(insurance_request))

    try:
        email_subject, email_body = _generate_email_content(insurance_request, request.user)
        if insurance_request.email_subject or insurance_request.email_body:
            email_state = insurance_request.additional_data or {}
            compare_pledge = settings.FLOW_MAIL_ENABLED or (
                insurance_request.is_pledged_property or insurance_request.is_seized_property
                or bool(email_state.get('email_pledge_terms') or email_state.get('email_seized_property'))
                or insurance_request.is_attachment_equipment or insurance_request.insured_party == 'lessor'
                or bool(insurance_request.insurer_note) or _email_quote_terms_changed(insurance_request)
            )
            revision = insurance_request.updated_at.isoformat()
            stale_confirmation = (
                request.method == 'POST' and compare_pledge
                and request.POST.get('confirmed_revision') != revision
            )
            if request.method != 'POST' or stale_confirmation:
                return render(request, 'insurance_requests/generate_email_confirm.html', {
                    'request': insurance_request,
                    'compare_pledge': compare_pledge,
                    'confirmed_revision': revision,
                    'stale_confirmation': stale_confirmation,
                    'draft_subject': email_subject,
                    'draft_body': email_body,
                    'use_editor': use_editor,
                }, status=409 if stale_confirmation else 200)
        insurance_request.email_subject = email_subject
        insurance_request.email_body = email_body
        _mark_email_current(insurance_request)
        if insurance_request.status == 'uploaded':
            insurance_request.status = 'email_generated'
        insurance_request.save(update_fields=['email_subject', 'email_body', 'status', 'additional_data', 'updated_at'])
        if use_editor:
            return redirect(_editor_url(insurance_request))
        
        # Получаем информацию о формате из additional_data для логирования
        format_info = ""
        format_context = "Format: unknown, Type: unknown"
        if insurance_request.additional_data:
            application_type = insurance_request.additional_data.get('application_type')
            application_format = insurance_request.additional_data.get('application_format')
            format_context = _get_format_context_for_logging(application_type, application_format)
            
            format_display = insurance_request.additional_data.get('application_format_display', 'неизвестно')
            type_display = insurance_request.additional_data.get('application_type_display', 'неизвестно')
            format_info = f" (формат: {format_display}, тип: {type_display})"
        
        success_message = f'Письмо успешно сгенерировано для заявки #{pk}{format_info}'
        messages.success(request, success_message)
        logger.info(f"Email generated successfully for request {pk}{format_info} by user {request.user.username} | {format_context}")
        
    except Exception as e:
        if use_editor:
            transaction.set_rollback(True)
            logger.error('Failed to refresh the letter for request %s', pk)
            messages.error(request, 'Не удалось обновить письмо. Сохранённый текст не изменился.')
            return redirect('insurance_requests:request_detail', pk=pk)
        # Получаем информацию о формате для ошибки
        format_info = ""
        format_context = "Format: unknown, Type: unknown"
        if insurance_request.additional_data:
            application_type = insurance_request.additional_data.get('application_type')
            application_format = insurance_request.additional_data.get('application_format')
            format_context = _get_format_context_for_logging(application_type, application_format)
            
            format_display = insurance_request.additional_data.get('application_format_display', 'неизвестно')
            type_display = insurance_request.additional_data.get('application_type_display', 'неизвестно')
            format_info = f" (формат: {format_display}, тип: {type_display})"
        
        error_message = f'Ошибка при генерации письма для заявки #{pk}{format_info}: {str(e)}'
        logger.error(f"Error generating email for request {pk}{format_info}: {str(e)} | {format_context}")
        messages.error(request, error_message)
    
    return redirect('insurance_requests:request_detail', pk=pk)


@user_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def preview_email(request, pk):
    """Редактирование письма"""
    insurance_request = get_object_or_404(InsuranceRequest.objects.select_for_update(), pk=pk)
    
    blocked = _seized_output_redirect(request, insurance_request)
    if blocked:
        return blocked

    use_editor = _use_mail_editor(request.user, insurance_request)
    if use_editor and request.method == 'GET' and not insurance_request.additional_data.get('email_update_required'):
        return redirect(_editor_url(insurance_request))

    revision = insurance_request.updated_at.isoformat()
    revision_conflict = False
    if request.method == 'POST':
        form = EmailPreviewForm(request.POST)
        if form.is_valid():
            submitted_revision = request.POST.get('confirmed_revision')
            revision_conflict = (
                submitted_revision != revision
                and (use_editor or submitted_revision is not None or _email_quote_terms_changed(insurance_request))
            )
            if revision_conflict:
                form.add_error(None, 'Заявка или письмо изменились. Проверьте текущие условия перед сохранением текста.')
        if not form.errors:
            # Обновляем данные письма
            subject, body = form.cleaned_data['email_subject'], form.cleaned_data['email_body']
            if use_editor and insurance_request.additional_data.get('email_update_required') and (
                body.replace('\r\n', '\n') == insurance_request.email_body.replace('\r\n', '\n').strip()
            ):
                form.add_error('email_body', 'Обновите текст с учётом новых условий или пересоздайте письмо.')
        if not form.errors:
            changed = (subject, body) != (insurance_request.email_subject, insurance_request.email_body)
            if _email_quote_terms_changed(insurance_request) or insurance_request.additional_data.get('mail_changed_fields'):
                changed = body != insurance_request.email_body
            insurance_request.email_subject, insurance_request.email_body = subject, body
            if changed or not insurance_request.additional_data.get('email_update_required'):
                _mark_email_current(insurance_request)
            if use_editor and insurance_request.status == 'uploaded':
                insurance_request.status = 'email_generated'
            insurance_request.save(update_fields=['email_subject', 'email_body', 'status', 'additional_data', 'updated_at'])
            if use_editor:
                return redirect(_editor_url(insurance_request))
            
            # Сохраняем изменения и возвращаемся к заявке
            messages.success(request, 'Изменения в письме сохранены')
            return redirect('insurance_requests:request_detail', pk=pk)
    else:
        # Если письмо еще не сгенерировано, генерируем его
        if not use_editor and not insurance_request.email_body and (
            not insurance_request.email_subject or not _email_quote_terms_changed(insurance_request)
        ):
            email_subject, email_body = _generate_email_content(insurance_request, request.user)
            insurance_request.email_subject = email_subject
            insurance_request.email_body = email_body
            _mark_email_current(insurance_request)
            insurance_request.save()
        
        revision = insurance_request.updated_at.isoformat()
        form = EmailPreviewForm(initial={
            'email_subject': insurance_request.email_subject,
            'email_body': insurance_request.email_body,
        })
    
    return render(request, 'insurance_requests/preview_email.html', {
        'form': form,
        'use_editor': use_editor,
        'show_current_letter': use_editor and revision_conflict,
        'request': insurance_request,
        'email_update_required': bool((insurance_request.additional_data or {}).get('email_update_required')),
        'confirmed_revision': revision,
    }, status=409 if revision_conflict else 200)


def _dispatch_error(source):
    issues = seized_issues(source)
    if issues:
        return 'Проверьте параметры изъятого имущества. ' + ' '.join(issues.values())
    state = source.additional_data or {}
    if state.get('email_update_required') and (
        source.is_seized_property or state.get('email_seized_property') or _email_quote_terms_changed(source)
    ):
        return 'Сначала актуализируйте письмо и документы для страховщика.'
    return ''


@require_http_methods(["POST"])
@user_required
@transaction.atomic
def send_email(request, pk):
    """Ручная установка статуса 'Письма отправлены'"""
    insurance_request = get_object_or_404(InsuranceRequest.objects.select_for_update(), pk=pk)
    error = _dispatch_error(insurance_request)
    if error:
        return JsonResponse({'success': False, 'error': error}, status=409)
    
    try:
        # Обновляем статус без фактической отправки email
        insurance_request.status = 'emails_sent'
        if settings.FLOW_MAIL_ENABLED:
            mail_ledger.mark_external(insurance_request, request.user)
        elif not mail_ledger.unresolved(insurance_request).exists():
            insurance_request.additional_data.pop('quote_resend_required', None)
        insurance_request.save()
        
        # Получаем информацию о формате для логирования
        format_context = "Format: unknown, Type: unknown"
        if insurance_request.additional_data:
            application_type = insurance_request.additional_data.get('application_type')
            application_format = insurance_request.additional_data.get('application_format')
            format_context = _get_format_context_for_logging(application_type, application_format)
        
        logger.info(f"Request {pk} status manually set to 'emails_sent' by user {request.user.username} | {format_context}")
        return JsonResponse({'success': True, 'message': 'Статус изменен на "Письма отправлены"'})
        
    except Exception as e:
        # Получаем информацию о формате для логирования ошибки
        format_context = "Format: unknown, Type: unknown"
        if insurance_request.additional_data:
            application_type = insurance_request.additional_data.get('application_type')
            application_format = insurance_request.additional_data.get('application_format')
            format_context = _get_format_context_for_logging(application_type, application_format)
        
        logger.error(f"Error updating request {pk} status: {str(e)} | {format_context}")
        return JsonResponse({'success': False, 'error': str(e)})


def _status_response(request, source, data, *, status=200):
    """The native form also works with JavaScript turned off."""
    if request.POST.get('from_card') and request.headers.get('X-Requested-With') != 'XMLHttpRequest':
        if data.get('error'):
            messages.error(request, data['error'])
        if data.get('redirect_url'):
            return redirect(data['redirect_url'])
        return redirect('insurance_requests:request_detail', pk=source.pk)
    return JsonResponse(data, status=status)


@require_http_methods(["POST"])
@user_required
@transaction.atomic
def change_request_status(request, pk):
    """Изменение статуса заявки"""
    insurance_request = get_object_or_404(InsuranceRequest.objects.select_for_update(), pk=pk)
    new_status = request.POST.get('status')
    expected_status = request.POST.get('current_status')
    if expected_status and expected_status != insurance_request.status:
        return _status_response(request, insurance_request, {
            'success': False, 'error': 'Статус уже изменился. Обновите карточку.',
        }, status=409)
    if new_status == 'emails_sent' and (error := _dispatch_error(insurance_request)):
        return _status_response(request, insurance_request, {'success': False, 'error': error}, status=409)
    
    if new_status in dict(InsuranceRequest.STATUS_CHOICES):
        old_status = insurance_request.status
        if (new_status == 'email_generated' and old_status == 'uploaded'
                and _use_mail_editor(request.user, insurance_request)):
            if seized_issues(insurance_request):
                return _status_response(request, insurance_request, {
                    'success': False, 'error': 'Проверьте параметры изъятого имущества перед подготовкой письма.',
                }, status=409)
            if insurance_request.additional_data.get('email_update_required'):
                return _status_response(request, insurance_request, {
                    'success': False, 'error': 'Изменились условия. Сначала проверьте сохранённое письмо.',
                    'redirect_url': reverse('insurance_requests:preview_email', args=[pk]),
                }, status=409)
            try:
                _prepare_letter(insurance_request, request.user)
            except Exception:
                transaction.set_rollback(True)
                logger.error('Failed to prepare the first letter for request %s', pk)
                return _status_response(request, insurance_request, {
                    'success': False, 'error': 'Не удалось создать письмо. Проверьте данные заявки.',
                }, status=409)
            return _status_response(request, insurance_request, {
                'success': True,
                'message': 'Письмо готово к проверке.',
                'new_status': insurance_request.status,
                'new_status_display': insurance_request.get_status_display(),
                'redirect_url': _editor_url(insurance_request),
            })
        insurance_request.status = new_status
        update_fields = ['status', 'updated_at']
        if new_status == 'emails_sent':
            if settings.FLOW_MAIL_ENABLED:
                mail_ledger.mark_external(insurance_request, request.user)
            elif not mail_ledger.unresolved(insurance_request).exists():
                insurance_request.additional_data.pop('quote_resend_required', None)
            update_fields.append('additional_data')
        insurance_request.save(update_fields=update_fields)
        
        logger.info(f"Request {pk} status changed from '{old_status}' to '{new_status}' by user {request.user.username}")
        
        return _status_response(request, insurance_request, {
            'success': True,
            'message': f'Статус заявки изменен на "{insurance_request.get_status_display()}"',
            'new_status': new_status,
            'new_status_display': insurance_request.get_status_display()
        })
    
    return _status_response(request, insurance_request, {
        'success': False,
        'error': 'Недопустимый статус'
    })


@user_required
def help_page(request):
    """Справка по разделу «Заявки»: загрузка Excel, проверка, письмо и PDF, статусы."""
    return render(request, 'insurance_requests/help.html')
