"""Small presentation helpers. Eligibility for each company stays in ledger.basis."""
from django import template
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html

from summaries.services.insurer_logos import logo_urls, monogram
from summaries.services.insurer_response import v2_visible

register = template.Library()


@register.simple_tag
def mail_logo(company):
    """Use the directory on compose and the stored display name on old letters."""
    name = str(getattr(company, 'name', company) or '').strip()
    url = logo_urls().get(name)
    image = format_html('<img src="{}" alt="" hidden>', url) if url else ''
    return format_html(
        '<span class="ins-logo ins-logo--mono fm-logo" aria-hidden="true" data-letter="{}">{}</span>',
        monogram(company or name), image,
    )


@register.filter
def can_compose(user):
    return v2_visible(user)


@register.filter
def all_blocked(rows):
    # Manual address entry can be enabled even when no automatic route exists.
    return bool(rows) and all(row.get('error') for row in rows)


@register.inclusion_tag('flow_mail/_actions.html')
def mail_actions(origin, kind, mode='', no_choices=False):
    """Describe scopes. Only preclude reminders that cannot apply to any insurer."""
    summary = getattr(origin, 'summary', None)
    reminder_hint = ''
    if not summary or summary.status != 'collecting':
        reminder_hint = 'Нужен свод на этапе сбора предложений.'
    elif not origin.response_deadline or origin.response_deadline >= timezone.now():
        reminder_hint = 'Напомнить можно, когда истечёт срок ответа.'
    return {
        'editor_url': reverse('flow_mail:editor', args=[origin.pk]),
        'history_url': reverse('flow_mail:history', args=[origin.pk]),
        'kind': kind,
        'no_choices': no_choices,
        'mode': mode if mode in ('single', 'batch_common', 'batch_separate') else '',
        'reminder_hint': reminder_hint,
    }
