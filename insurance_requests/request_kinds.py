"""Общие условия реестров заявок и сводов."""
from django.db.models import Q

from .seized import MARKED_DFA, without_dfa_suffix

REQUEST_KIND_CHOICES = (
    ('', 'Все'),
    ('ordinary', 'Обычные'),
    ('seized', 'Изъятое имущество'),
    ('pledged', 'Залоговое имущество'),
)


def request_kind_filter(kind, prefix=''):
    if kind == 'seized':
        return Q(**{f'{prefix}is_seized_property': True})
    if kind == 'pledged':
        return Q(**{f'{prefix}is_pledged_property': True})
    if kind == 'ordinary':
        return Q(**{f'{prefix}is_seized_property': False, f'{prefix}is_pledged_property': False})
    return Q()


def request_dfa_search(value, prefix=''):
    literal = Q(**{f'{prefix}dfa_number__icontains': value})
    if MARKED_DFA.search(value):
        base = without_dfa_suffix(value)
        # Historical presentation of normalized records remains searchable.
        seized = request_kind_filter('seized', prefix)
        return literal | (seized & Q(**{f'{prefix}dfa_number__icontains': base})) if base else seized
    return literal
