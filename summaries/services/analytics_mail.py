"""Журнал подтверждённых писем ЗС. Одно письмо может покрывать несколько заявок."""
import re
from datetime import datetime, time, timedelta
from uuid import UUID

from django import forms
from django.conf import settings
from django.core.paginator import Paginator
from django.db.models import Count, Exists, F, OuterRef, Prefetch, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone

from flow_mail.display import actor_names
from flow_mail.models import Item, Letter
from flow_mail.policy import object_allowed
from insurance_requests.models import InsuranceRequest
from insurance_requests.request_kinds import request_dfa_search
from summaries.models import InsuranceCompany


# Сводка считает каждое письмо ровно один раз, включая неудачные попытки после подтверждения.
BUCKETS = (
    *((key, label, (key,)) for key, label in Letter.STATES
      if key in ('accepted', 'partial', 'failed', 'unknown')),
    ('active', 'В работе', ('pending', 'queued', 'sending')),
    ('stopped', 'Остановлено', ('cancelled', 'expired')),
)
BUCKET_STATES = {key: states for key, label, states in BUCKETS}


def visible_letters(user):
    """Как в истории заявки, скрываем всю группу при недоступности любого её объекта."""
    sources = InsuranceRequest.objects.order_by()
    if getattr(settings, 'FLOW_MAIL_OBJECT_ACCESS', None):
        ids = Item.objects.filter(letter__dispatch__confirmed_at__isnull=False).values('request_id')
        visible = [s.pk for s in sources.filter(pk__in=ids).iterator() if object_allowed(user, s)]
    else:
        visible = sources.values('pk')
    members = Item.objects.filter(letter__dispatch_id=OuterRef('dispatch_id'))
    return (Letter.objects.filter(dispatch__confirmed_at__isnull=False)
            .exclude(state='draft')
            .filter(Exists(Item.objects.filter(letter_id=OuterRef('pk'))),
                    ~Exists(members.exclude(request_id__in=visible))))


def letter_code(query):
    """В письме виден ZS-…, в заголовках ответа тот же номер записан как <zs.…@домен>."""
    # Почтовые клиенты могут вставлять переносы и невидимые пробелы в длинный код.
    text = re.sub(r'[\s\u200b\ufeff]', '', query).lstrip('>').lower()
    message_id = re.fullmatch(
        r'(?:(?:message-id|in-reply-to|references):)?<?zs\.([a-f0-9-]+)@[^<>]+>?', text)
    value = message_id[1] if message_id else text.removeprefix('кодзапроса:').removeprefix('zs-')
    try:
        return UUID(value)
    except ValueError:
        return None


class MailFilters(forms.Form):
    start_date = forms.DateField(label='С', required=False, input_formats=['%Y-%m-%d'])
    end_date = forms.DateField(label='По', required=False, input_formats=['%Y-%m-%d'])
    actor = forms.ChoiceField(label='Сотрудник', required=False)
    company = forms.ChoiceField(label='Страховая компания', required=False)
    kind = forms.ChoiceField(label='Вид письма', required=False, choices=[('', 'Все виды'), *Letter.KINDS])
    status = forms.ChoiceField(required=False, choices=[(key, name) for key, name, _ in BUCKETS])
    q = forms.CharField(label='Поиск', required=False, max_length=320)

    def __init__(self, params, actors, companies):
        super().__init__(params)
        self.fields['actor'].choices = [('', 'Все сотрудники'), *sorted(actors.items(), key=lambda x: x[1])]
        self.fields['company'].choices = [('', 'Все компании'), *((c.pk, str(c)) for c in companies)]
        for name in ('actor', 'company', 'kind'):
            self.fields[name].widget.attrs['class'] = 'form-select'

    def clean(self):
        data = super().clean()
        start, end = data.get('start_date'), data.get('end_date')
        if any(d and not 2 <= d.year <= 9998 for d in (start, end)):
            raise forms.ValidationError('Уточните год начала и конца периода.')
        if start and end and start > end:
            raise forms.ValidationError('Дата начала позже даты окончания.')
        return data

    def filter_letters(self, letters):
        if not self.is_valid():
            return letters.none()
        data = self.cleaned_data
        if data['start_date']:
            start = datetime.combine(data['start_date'], time.min)
            letters = letters.filter(dispatch__confirmed_at__gte=timezone.make_aware(start))
        if data['end_date']:
            stop = datetime.combine(data['end_date'] + timedelta(days=1), time.min)
            letters = letters.filter(dispatch__confirmed_at__lt=timezone.make_aware(stop))
        for key, field in [('actor', 'dispatch__actor_id'), ('company', 'company_id'), ('kind', 'kind')]:
            if data[key]:
                letters = letters.filter(**{field: data[key]})
        q = data['q']
        if q:
            code = letter_code(q)
            if code is not None:
                return letters.filter(pk=code)
            search = request_dfa_search(q)
            number = q.lstrip('№# ').strip()
            if number.isascii() and number.isdigit() and len(number) <= 18:
                search |= Q(pk=int(number))
            matches = InsuranceRequest.objects.filter(search).order_by().values('pk')
            linked = Item.objects.filter(letter_id=OuterRef('pk'), request_id__in=matches)
            subject = re.sub(r'^(?:(?:re|fwd?|ответ|пересылка)\s*:\s*)+', '', q, flags=re.I) or q
            letters = letters.filter(Exists(linked) | Q(content__manifest__subject__icontains=subject))
        return letters


def with_items(letters):
    return letters.prefetch_related(Prefetch(
        'items', queryset=Item.objects.only('letter_id', 'position', 'request_id').order_by('position')
    ))


def request_links(letters):
    ids = {i.request_id for letter in letters for i in letter.items.all()}
    return InsuranceRequest.objects.only(
        'dfa_number', 'item_no', 'item_count', 'is_pledged_property', 'is_seized_property'
    ).in_bulk(ids)


def row(letter, actors, sources):
    return {
        'id': letter.pk, 'actor': actors[letter.dispatch.actor_id], 'company': letter.company_name,
        'kind': letter.get_kind_display(), 'confirmed': letter.dispatch.confirmed_at,
        'state': letter.state, 'status': letter.get_state_display(), 'changed': letter.changed_at,
        'issue': letter.dispatch.issue,
        'requests': [sources[i.request_id] for i in letter.items.all() if i.request_id in sources],
    }


def journal(user, params):
    base = visible_letters(user)
    actors = actor_names(list(base.values_list('dispatch__actor_id', flat=True).distinct()))
    companies = InsuranceCompany.objects.filter(pk__in=base.values('company_id'))
    form = MailFilters(params, actors, companies)
    matches = form.filter_letters(base)
    counts = dict(matches.values_list('state').annotate(amount=Count('pk')))
    total = sum(counts.values())
    status = form.cleaned_data.get('status', '')
    tiles = [('', 'Все письма', total)] + [
        (key, label, sum(counts.get(s, 0) for s in states)) for key, label, states in BUCKETS
    ]
    if status:
        matches = matches.filter(state__in=BUCKET_STATES[status])

    # Не выбираем тела писем и вложения в общем списке.
    matches = (with_items(matches).select_related('dispatch')
               .only('dispatch__actor_id', 'dispatch__confirmed_at', 'dispatch__issue',
                     'kind', 'company_name', 'state', 'changed_at')
               .annotate(subject=F('content__manifest__subject'), recipients=F('content__manifest__to'),
                         problem=F('result__reason_code'))
               .order_by('-dispatch__confirmed_at', '-pk'))
    page = Paginator(matches, 25).get_page(params.get('page'))
    sources = request_links(page)
    rows = [dict(row(letter, actors, sources), subject=letter.subject,
                 recipients=letter.recipients or [], problem=letter.problem) for letter in page]
    today = timezone.localdate()
    return {
        'form': form, 'tiles': tiles, 'status': status, 'page': page, 'rows': rows,
        'today': today.isoformat(), 'week': (today - timedelta(days=6)).isoformat(),
        'month': (today - timedelta(days=29)).isoformat(),
    }


def detail(user, pk):
    letter = get_object_or_404(with_items(visible_letters(user)).select_related('dispatch'), pk=pk)
    info = row(letter, actor_names([letter.dispatch.actor_id]), request_links([letter]))
    manifest = letter.content['manifest']
    results = {(r.get('role'), r.get('address')): r for r in letter.result.get('recipients', [])}
    recipients = []
    for role, label in [('to', 'Кому'), ('cc', 'Копия')]:
        for address in manifest.get(role, []):
            result = results.get((role, address), {})
            recipients.append(dict(role=label, address=address, state=result.get('state'),
                                   name=letter.recipient_names.get(address.casefold())))
    return dict(
        info, subject=manifest['subject'], body=manifest['body'], recipients=recipients,
        files=[(f['filename'], f['size_bytes']) for f in manifest.get('files', [])],
        sender=letter.dispatch.preview.get('sender'), reply=letter.dispatch.preview.get('reply_to'),
        checked=letter.checked_at or letter.dispatch.checked_at, problem=letter.result.get('reason_code'),
        override=letter.content.get('override_reason'), reason=letter.content.get('reason_code'),
        explanation=letter.content.get('reason_text'), copy_status=letter.result.get('copy_status'),
    )
