"""Предзаполнение и представление заявки на страхование изъятого имущества."""
import re

from core.constants import ALLIANCE_LEASING_NAME

SEIZED_MARKER = 'изъят'
DFA_SUFFIX = 'Изъятое'
MARKED_DFA = re.compile(r'(?:^|\s+)изъятое\s*$', re.IGNORECASE)

PRESET = {
    'client_name': ALLIANCE_LEASING_NAME,
    'inn': '7825496985',
    'insured_party': 'lessor',
    'insurance_type': 'страхование имущества',
    'insurance_period': '1 год',
    'manager_name': 'Овдина Е.М.',
}
CLEARED_FIELDS = ('legal_address', 'postal_address', 'business_activity', 'birth_date', 'guard_conditions')

# Vehicle terms brought in by an ordinary Excel form do not apply to storage.
VEHICLE_RISK_FIELDS = {
    'has_casco_ce': 'Дополнительные риски КАСКО C/E',
    'has_autostart': 'Автозапуск',
}
STANDARD_FIELDS = {
    'client_name': 'Клиент',
    'inn': 'ИНН',
    'insured_party': 'Страхователь',
    'insurance_type': 'Вид страхования',
}


def is_seized_filename(file_name: str) -> bool:
    return SEIZED_MARKER in (file_name or '').casefold()


def is_seized_request(insurance_request) -> bool:
    return insurance_request.is_seized_property


def without_dfa_suffix(value: str) -> str:
    return MARKED_DFA.sub('', value or '').strip()


def seized_dfa_number(dfa_number: str) -> str:
    """Текстовое обозначение для письма. Не меняет номер в базе."""
    if SEIZED_MARKER in (dfa_number or '').casefold():
        return dfa_number
    return f'{dfa_number or ""} {DFA_SUFFIX}'.strip()


def preset_for_form() -> dict:
    return {**PRESET, **dict.fromkeys(CLEARED_FIELDS, ''), **dict.fromkeys(VEHICLE_RISK_FIELDS, False)}


def apply_seized_preset(parse_result) -> None:
    """Применяет режим к результату разбора по выбору сотрудника при загрузке."""
    parse_result.data.update(preset_for_form(), is_seized_property=True)
    parse_result.warnings.append({
        'level': 'info',
        'field': 'seized',
        'message': 'Применено предзаполнение для изъятого имущества. Укажите территорию страхования и проверьте условия хранения.',
        'source': '',
    })


def _value(source, field):
    return source.get(field) if isinstance(source, dict) else getattr(source, field, None)


def requests_vehicle_term(source, field):
    return not _value(source, 'is_seized_property') and bool(_value(source, field))


def _standard_value(field, value):
    text = str(value or '').strip()
    if field == 'client_name':
        return re.sub(r'["«»“”]', '', ' '.join(text.split())).casefold()
    return text


def seized_issues(source):
    """Fields that must be reviewed before sending a request for seized property."""
    if not _value(source, 'is_seized_property'):
        return {}
    issues = {
        field: f'{label} должен соответствовать стандартному предзаполнению.'
        for field, label in STANDARD_FIELDS.items()
        if _standard_value(field, _value(source, field)) != _standard_value(field, PRESET[field])
    }
    for field, label in VEHICLE_RISK_FIELDS.items():
        if _value(source, field):
            issues[field] = f'Снимите отметку «{label}» для страхования на хранении.'
    return issues


def seized_document_terms(source):
    return {
        field: _value(source, field) or ''
        for field in (
            'insurance_type', 'insured_party', 'client_name', 'inn', 'insurance_period',
            'manager_name', 'dfa_number', 'insurance_territory', 'has_transportation',
            'transportation_departure', 'transportation_destination', 'transportation_days',
            'has_construction_work', *VEHICLE_RISK_FIELDS,
        )
    }
