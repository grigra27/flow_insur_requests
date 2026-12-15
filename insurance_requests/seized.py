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
    return {**PRESET, **dict.fromkeys(CLEARED_FIELDS, '')}


def apply_seized_preset(parse_result) -> None:
    """Применяет режим к результату разбора по выбору сотрудника при загрузке."""
    parse_result.data.update(preset_for_form(), is_seized_property=True)
    parse_result.warnings.append({
        'level': 'info',
        'field': 'seized',
        'message': 'Применено предзаполнение для изъятого имущества. Укажите территорию страхования и проверьте условия хранения.',
        'source': '',
    })
