"""Context processors for navigation and page orientation."""

from django.conf import settings
from django.db.models import Count
from django.urls import NoReverseMatch, reverse

from core.text import plural_form as _plural
from insurance_requests.decorators import can_view_mail_analytics

def _safe_reverse(route_name):
    """Resolve URL name safely for template navigation items."""
    try:
        return reverse(route_name)
    except NoReverseMatch:
        return '#'


MAIN_NAV_ITEMS = [
    {
        'label': 'Загрузить заявку',
        'icon': 'bi-upload',
        'route': 'insurance_requests:upload_excel',
        'match_app': 'insurance_requests',
        'include_urls': {'upload_excel', 'upload_excel_v2'},
        'nav_style': 'action',
    },
    {
        'label': 'Заявки',
        'icon': 'bi-list-ul',
        'route': 'insurance_requests:request_list',
        'match_app': 'insurance_requests',
        'exclude_urls': {'upload_excel', 'upload_excel_v2'},
    },
    {
        'label': 'Своды',
        'icon': 'bi-collection',
        'route': 'summaries:summary_list',
        'match_app': 'summaries',
        'exclude_urls': {
            'analytics',
            'analytics_insurance_companies',
            'analytics_insurance_company_card',
            'analytics_tariffs',
            'analytics_tariff_group',
            'analytics_mail',
            'analytics_mail_detail',
            'analytics_managers',
            'analytics_manager_detail',
            'analytics_parser_edits',
            'analytics_post_creation',
            'deal_list',
            'deal_summary',
        },
    },
    {
        'label': 'Сделки',
        'icon': 'bi-briefcase',
        'route': 'summaries:deal_list',
        'match_app': 'summaries',
        'include_urls': {'deal_list', 'deal_summary'},
    },
    {
        'label': 'Аналитика',
        'icon': 'bi-bar-chart-line',
        'route': 'summaries:analytics',
        'match_app': 'summaries',
        'include_urls': {
            'analytics',
            'analytics_insurance_companies',
            'analytics_insurance_company_card',
            'analytics_tariffs',
            'analytics_tariff_group',
            'analytics_mail',
            'analytics_mail_detail',
            'analytics_managers',
            'analytics_manager_detail',
            'analytics_parser_edits',
            'analytics_post_creation',
        },
        'children': [
            ('Обзор аналитики', 'summaries:analytics'),
            ('Страховые компании', 'summaries:analytics_insurance_companies'),
            ('Тарифы', 'summaries:analytics_tariffs'),
            ('Сотрудники', 'summaries:analytics_managers'),
            ('Письма', 'summaries:analytics_mail'),
            ('Служебное: качество распознавания', 'summaries:analytics_parser_edits'),
        ],
    },
]


SECTION_CONFIG = {
    'insurance_requests': {
        'label': 'Заявки',
        'icon': 'bi-list-ul',
        'root': 'insurance_requests:request_list',
        'links': [
            ('Список заявок', 'insurance_requests:request_list'),
            ('Справка по заявкам', 'insurance_requests:help'),
        ],
    },
    'summaries': {
        'label': 'Своды',
        'icon': 'bi-collection',
        'root': 'summaries:summary_list',
        'links': [
            ('Список сводов', 'summaries:summary_list'),
            ('Справка по сводам', 'summaries:help'),
        ],
    },
    'deals': {
        'label': 'Сделки',
        'icon': 'bi-briefcase',
        'root': 'summaries:deal_list',
        'links': [
            ('Список сделок', 'summaries:deal_list'),
        ],
    },
    'analytics': {
        'label': 'Аналитика',
        'icon': 'bi-bar-chart-line',
        'root': 'summaries:analytics',
        'links': [
            ('Обзор аналитики', 'summaries:analytics'),
            ('Страховые компании', 'summaries:analytics_insurance_companies'),
            ('Тарифы', 'summaries:analytics_tariffs'),
            ('Сотрудники', 'summaries:analytics_managers'),
            ('Письма', 'summaries:analytics_mail'),
            ('Служебное: распознавание', 'summaries:analytics_parser_edits'),
        ],
    },
}


# Пункты меню, скрытые от не-администраторов. Раздел «Аналитика» виден всем: страница «Сотрудники»
# остаётся в меню, но сама закрыта декоратором admin_required и показывает «Доступ запрещен».
ADMIN_ONLY_ROUTES = set()


SUPERUSER_ONLY_ROUTES = set()


SECTION_ROUTE_OVERRIDES = {
    **{('flow_mail', page): 'insurance_requests' for page in ('editor', 'retry', 'history', 'detail', 'action')},
    ('summaries', 'deal_list'): 'deals',
    ('summaries', 'deal_summary'): 'deals',
    ('summaries', 'analytics'): 'analytics',
    ('summaries', 'analytics_insurance_companies'): 'analytics',
    ('summaries', 'analytics_insurance_company_card'): 'analytics',
    ('summaries', 'analytics_tariffs'): 'analytics',
    ('summaries', 'analytics_tariff_group'): 'analytics',
    ('summaries', 'analytics_mail'): 'analytics',
    ('summaries', 'analytics_mail_detail'): 'analytics',
    ('summaries', 'analytics_managers'): 'analytics',
    ('summaries', 'analytics_manager_detail'): 'analytics',
    ('summaries', 'analytics_parser_edits'): 'analytics',
    ('summaries', 'analytics_post_creation'): 'analytics',
}


PAGE_LABELS = {
    ('flow_mail', 'editor'): 'Письма страховщикам',
    ('flow_mail', 'retry'): 'Повторная отправка',
    ('flow_mail', 'history'): 'История отправок',
    ('flow_mail', 'detail'): 'Проверка и отправка',
    ('flow_mail', 'action'): 'Состояние отправки',
    ('insurance_requests', 'request_list'): 'Список заявок',
    ('insurance_requests', 'upload_excel'): 'Загрузить заявку',
    ('insurance_requests', 'upload_excel_v2'): 'Загрузить заявку',
    ('insurance_requests', 'request_detail'): 'Карточка заявки',
    ('insurance_requests', 'edit_request'): 'Редактирование заявки',
    ('insurance_requests', 'preview_email'): 'Предпросмотр письма',
    ('insurance_requests', 'access_denied'): 'Недостаточно прав',
    ('insurance_requests', 'help'): 'Справка',
    ('summaries', 'summary_list'): 'Список сводов',
    ('summaries', 'deal_list'): 'Список сделок',
    ('summaries', 'summary_detail'): 'Карточка свода',
    ('summaries', 'add_offer'): 'Добавление предложения',
    ('summaries', 'edit_offer'): 'Редактирование предложения',
    ('summaries', 'copy_offer'): 'Копирование предложения',
    ('summaries', 'deal_summary'): 'Резюме по сделке',
    ('summaries', 'analytics'): 'Аналитика',
    ('summaries', 'analytics_insurance_companies'): 'Аналитика страховых компаний',
    ('summaries', 'analytics_insurance_company_card'): 'Карточка страховой компании',
    ('summaries', 'analytics_tariffs'): 'Тарифы',
    ('summaries', 'analytics_tariff_group'): 'Тарифы по марке',
    ('summaries', 'analytics_mail'): 'Письма',
    ('summaries', 'analytics_mail_detail'): 'Карточка письма',
    ('summaries', 'analytics_managers'): 'Аналитика по сотрудникам',
    ('summaries', 'analytics_manager_detail'): 'Досье сотрудника',
    ('summaries', 'analytics_parser_edits'): 'Служебное: качество распознавания',
    ('summaries', 'analytics_post_creation'): 'Служебное: качество распознавания',
    ('summaries', 'help'): 'Справка',
    ('summaries', 'offer_search'): 'Поиск предложений',
}


BREADCRUMB_TEMPLATES = {
    ('insurance_requests', 'request_list'): [('Заявки', None)],
    ('insurance_requests', 'upload_excel'): [
        ('Заявки', 'insurance_requests:request_list'),
        ('Загрузить заявку', None),
    ],
    ('insurance_requests', 'upload_excel_v2'): [
        ('Заявки', 'insurance_requests:request_list'),
        ('Загрузить заявку', None),
    ],
    ('insurance_requests', 'request_detail'): [
        ('Заявки', 'insurance_requests:request_list'),
        ('Карточка заявки', None),
    ],
    ('insurance_requests', 'edit_request'): [
        ('Заявки', 'insurance_requests:request_list'),
        ('Карточка заявки', None),
        ('Редактирование', None),
    ],
    ('insurance_requests', 'preview_email'): [
        ('Заявки', 'insurance_requests:request_list'),
        ('Карточка заявки', None),
        ('Предпросмотр письма', None),
    ],
    ('insurance_requests', 'help'): [
        ('Заявки', 'insurance_requests:request_list'),
        ('Справка', None),
    ],
    ('summaries', 'summary_list'): [('Своды', None)],
    ('summaries', 'deal_list'): [('Сделки', None)],
    ('summaries', 'summary_detail'): [
        ('Своды', 'summaries:summary_list'),
        ('Карточка свода', None),
    ],
    ('summaries', 'create_summary'): [
        ('Своды', 'summaries:summary_list'),
        ('Создание свода', None),
    ],
    ('summaries', 'add_offer'): [
        ('Своды', 'summaries:summary_list'),
        ('Карточка свода', None),
        ('Добавить предложение', None),
    ],
    ('summaries', 'edit_offer'): [
        ('Своды', 'summaries:summary_list'),
        ('Карточка свода', None),
        ('Редактировать предложение', None),
    ],
    ('summaries', 'copy_offer'): [
        ('Своды', 'summaries:summary_list'),
        ('Карточка свода', None),
        ('Копировать предложение', None),
    ],
    ('summaries', 'deal_summary'): [
        ('Сделки', 'summaries:deal_list'),
        ('Резюме по сделке', None),
    ],
    ('summaries', 'analytics'): [('Аналитика', None)],
    ('summaries', 'analytics_insurance_companies'): [
        ('Аналитика', 'summaries:analytics'),
        ('Страховые компании', None),
    ],
    ('summaries', 'analytics_insurance_company_card'): [
        ('Аналитика', 'summaries:analytics'),
        ('Страховые компании', 'summaries:analytics_insurance_companies'),
        ('Карточка', None),
    ],
    ('summaries', 'analytics_tariffs'): [
        ('Аналитика', 'summaries:analytics'),
        ('Тарифы', None),
    ],
    ('summaries', 'analytics_tariff_group'): [
        ('Аналитика', 'summaries:analytics'),
        ('Тарифы', 'summaries:analytics_tariffs'),
        ('Марка', None),
    ],
    ('summaries', 'analytics_mail'): [
        ('Аналитика', 'summaries:analytics'),
        ('Письма', None),
    ],
    ('summaries', 'analytics_mail_detail'): [
        ('Аналитика', 'summaries:analytics'),
        ('Письма', 'summaries:analytics_mail'),
        ('Карточка письма', None),
    ],
    ('summaries', 'analytics_managers'): [
        ('Аналитика', 'summaries:analytics'),
        ('Сотрудники', None),
    ],
    ('summaries', 'analytics_manager_detail'): [
        ('Аналитика', 'summaries:analytics'),
        ('Сотрудники', 'summaries:analytics_managers'),
        ('Досье', None),
    ],
    ('summaries', 'analytics_parser_edits'): [
        ('Аналитика', 'summaries:analytics'),
        ('Служебное', None),
        ('Качество распознавания', None),
    ],
    ('summaries', 'analytics_post_creation'): [
        ('Аналитика', 'summaries:analytics'),
        ('Служебное', None),
        ('Правки после создания', None),
    ],
    ('summaries', 'help'): [
        ('Своды', 'summaries:summary_list'),
        ('Справка', None),
    ],
    ('summaries', 'offer_search'): [
        ('Своды', 'summaries:summary_list'),
        ('Поиск предложений', None),
    ],
}


LAYOUT_MODE_BY_PAGE = {
    ('insurance_requests', 'request_list'): 'wide',
    ('insurance_requests', 'upload_excel'): 'wide',
    ('insurance_requests', 'upload_excel_v2'): 'wide',
    ('insurance_requests', 'request_detail'): 'wide',
    ('summaries', 'summary_list'): 'wide',
    ('summaries', 'deal_list'): 'wide',
    ('summaries', 'analytics'): 'wide',
    ('summaries', 'analytics_insurance_companies'): 'wide',
    ('summaries', 'analytics_insurance_company_card'): 'wide',
    ('summaries', 'analytics_tariffs'): 'wide',
    ('summaries', 'analytics_tariff_group'): 'wide',
    ('summaries', 'analytics_mail'): 'wide',
    ('summaries', 'analytics_mail_detail'): 'wide',
    ('summaries', 'analytics_managers'): 'wide',
    ('summaries', 'analytics_manager_detail'): 'wide',
    ('summaries', 'analytics_parser_edits'): 'wide',
    ('summaries', 'analytics_post_creation'): 'wide',
    ('summaries', 'deal_summary'): 'wide',
    ('summaries', 'summary_detail'): 'wide',
}


LAYOUT_CLASS_BY_MODE = {
    'default': 'container app-layout-default',
    'wide': 'container app-layout-wide',
    'full': 'container-fluid app-layout-full',
}


CONTEXT_LABEL_OVERRIDES = {
    ('insurance_requests', 'upload_excel'): 'Заявки / Alla Borisovna Magic Parser',
    ('insurance_requests', 'upload_excel_v2'): 'Заявки / Alla Borisovna Magic Parser',
}


def _is_nav_item_active(item, app_name, url_name):
    if app_name != item.get('match_app'):
        return False

    include_urls = item.get('include_urls')
    if include_urls is not None:
        return url_name in include_urls

    exclude_urls = item.get('exclude_urls', set())
    return url_name not in exclude_urls


def _humanize_url_name(url_name):
    if not url_name:
        return 'Раздел'
    return url_name.replace('_', ' ').strip().capitalize()


def _has_admin_navigation_access(user):
    """Check whether user can access admin-only navigation items."""
    if not getattr(user, 'is_authenticated', False):
        return False

    user_groups = getattr(user, 'groups', None)
    if user_groups is None:
        return False

    return user_groups.filter(name='Администраторы').exists()


def _has_superuser_navigation_access(user):
    """Check whether user can access superuser-only navigation items."""
    return bool(getattr(user, 'is_authenticated', False) and getattr(user, 'is_superuser', False))


def navigation_context(request):
    """Global navigation context for active menu, breadcrumbs and quick links."""
    resolver_match = getattr(request, 'resolver_match', None)
    app_name = getattr(resolver_match, 'app_name', '') or ''
    url_name = getattr(resolver_match, 'url_name', '') or ''
    section_key = SECTION_ROUTE_OVERRIDES.get((app_name, url_name), app_name)

    section = SECTION_CONFIG.get(section_key, {
        'label': 'Система',
        'icon': 'bi-grid-1x2',
        'root': 'insurance_requests:request_list',
        'links': [
            ('Заявки', 'insurance_requests:request_list'),
            ('Своды', 'summaries:summary_list'),
        ],
    })
    user_has_admin_access = _has_admin_navigation_access(getattr(request, 'user', None))
    user_has_superuser_access = _has_superuser_navigation_access(getattr(request, 'user', None))

    show_mail = can_view_mail_analytics(getattr(request, 'user', None), admin_group=user_has_admin_access)
    main_items = []
    for item in MAIN_NAV_ITEMS:
        if item.get('requires_admin') and not user_has_admin_access:
            continue
        children = []
        for child_label, child_route in item.get('children', []):
            if child_route == 'summaries:analytics_mail' and not show_mail:
                continue
            if child_route in ADMIN_ONLY_ROUTES and not user_has_admin_access:
                continue
            if child_route in SUPERUSER_ONLY_ROUTES and not user_has_superuser_access:
                continue

            child_app, _, child_url_name = child_route.partition(':')
            children.append({
                'label': child_label,
                'url': _safe_reverse(child_route),
                'active': child_app == app_name and child_url_name == url_name,
            })

        is_active = _is_nav_item_active(item, app_name, url_name) or any(
            child['active'] for child in children
        )
        main_items.append({
            'label': item['label'],
            'icon': item['icon'],
            'url': _safe_reverse(item['route']),
            'active': is_active,
            'children': children,
            'nav_style': item.get('nav_style', ''),
        })

    section_items = []
    for label, route_name in section['links']:
        if route_name == 'summaries:analytics_mail' and not show_mail:
            continue
        if route_name in ADMIN_ONLY_ROUTES and not user_has_admin_access:
            continue
        if route_name in SUPERUSER_ONLY_ROUTES and not user_has_superuser_access:
            continue
        route_app, _, route_url_name = route_name.partition(':')
        section_items.append({
            'label': label,
            'url': _safe_reverse(route_name),
            'active': route_app == app_name and route_url_name == url_name,
        })

    current_page_label = PAGE_LABELS.get((app_name, url_name), _humanize_url_name(url_name))
    breadcrumb_template = BREADCRUMB_TEMPLATES.get((app_name, url_name))
    layout_mode = LAYOUT_MODE_BY_PAGE.get((app_name, url_name), 'default')
    layout_container_class = LAYOUT_CLASS_BY_MODE.get(layout_mode, LAYOUT_CLASS_BY_MODE['default'])

    if breadcrumb_template is None:
        breadcrumb_template = []
        if section.get('root'):
            breadcrumb_template.append((section['label'], section['root']))
        if current_page_label != section['label']:
            breadcrumb_template.append((current_page_label, None))
        if not breadcrumb_template:
            breadcrumb_template = [('Раздел', None)]

    # В аналитике фильтры (период, филиал и т.п.) общие для страниц — крошки их сохраняют.
    crumb_query = ''
    if section_key == 'analytics' and getattr(request, 'GET', None):
        crumb_query = request.GET.urlencode()

    breadcrumbs = []
    total = len(breadcrumb_template)
    for index, (label, route_name) in enumerate(breadcrumb_template, start=1):
        is_active = index == total
        url = '' if is_active or not route_name else _safe_reverse(route_name)
        if url and url != '#' and crumb_query:
            url = f'{url}?{crumb_query}'
        breadcrumbs.append({
            'label': label,
            'url': url,
            'active': is_active,
        })

    current_context_label = section['label']
    if breadcrumbs and len(breadcrumbs) > 1:
        trailing_label = breadcrumbs[-1]['label']
        if trailing_label and trailing_label != section['label']:
            current_context_label = f"{section['label']} / {trailing_label}"
    current_context_label = CONTEXT_LABEL_OVERRIDES.get(
        (app_name, url_name),
        current_context_label,
    )

    return {
        'app_navigation': {
            'polis_home_url': settings.FLOW_POLIS_BASE_URL.rstrip('/') + '/',
            'main_items': main_items,
            'section_items': section_items,
            'breadcrumbs': breadcrumbs,
            'current_section': {
                'label': section['label'],
                'icon': section['icon'],
            },
            'current_page': current_page_label,
            'current_context_label': current_context_label,
        },
        'app_layout': {
            'mode': layout_mode,
            'container_class': layout_container_class,
        },
        'app_user': _user_badge(getattr(request, 'user', None), user_has_admin_access),
        'app_work': _work_counters(getattr(request, 'user', None)),
    }


WORK_COUNTERS_CACHE_KEY = 'footer_work_counters'
WORK_COUNTERS_TTL = 60


def _work_counters(user):
    """«Сейчас в работе» для футера: счётчики по всей системе, каждая цифра — ссылка в отфильтрованный список."""
    if not getattr(user, 'is_authenticated', False):
        return []
    from django.core.cache import cache
    from insurance_requests.models import InsuranceRequest
    from summaries.models import InsuranceSummary

    counts = cache.get(WORK_COUNTERS_CACHE_KEY)
    if counts is None:
        summary_counts = dict(
            InsuranceSummary.objects.filter(status__in=['collecting', 'ready', 'sent'])
            .order_by().values_list('status').annotate(total=Count('id'))
        )
        counts = {
            'email_generated': InsuranceRequest.objects.filter(status='email_generated').count(),
            'collecting': summary_counts.get('collecting', 0),
            'ready': summary_counts.get('ready', 0),
            'sent': summary_counts.get('sent', 0),
        }
        cache.set(WORK_COUNTERS_CACHE_KEY, counts, WORK_COUNTERS_TTL)

    requests_url = _safe_reverse('insurance_requests:request_list')
    summaries_url = _safe_reverse('summaries:summary_list')
    n = counts['email_generated']
    items = [{
        'count': n,
        'label': _plural(n, 'письмо ждёт отправки', 'письма ждут отправки', 'писем ждут отправки'),
        'url': f'{requests_url}?status=email_generated',
    }]
    n = counts['collecting']
    items.append({
        'count': n,
        'label': _plural(n, 'свод собирает предложения', 'свода собирают предложения', 'сводов собирают предложения'),
        'url': f'{summaries_url}?status=collecting',
    })
    n = counts['ready']
    items.append({
        'count': n,
        'label': _plural(n, 'готов к отправке', 'готовы к отправке', 'готовы к отправке'),
        'url': f'{summaries_url}?status=ready',
    })
    n = counts['sent']
    items.append({
        'count': n,
        'label': _plural(n, 'ждёт решения клиента', 'ждут решения клиента', 'ждут решения клиента'),
        'url': f'{summaries_url}?status=sent',
        'warn': True,
    })
    return items


def _user_badge(user, is_admin):
    """Имя, инициалы и роль для блока пользователя в шапке."""
    if not getattr(user, 'is_authenticated', False):
        return {}
    name = (user.get_full_name() or '').strip() or user.get_username()
    words = [word for word in name.replace('.', ' ').split() if word]
    if len(words) >= 2:
        initials = words[0][0] + words[1][0]
    else:
        initials = name[:2]
    if is_admin:
        role = 'Администратор'
    elif user.groups.filter(name='Пользователи').exists():
        role = 'Пользователь'
    elif user.is_superuser:
        role = 'Суперпользователь'
    else:
        role = 'Без роли'
    return {'name': name, 'initials': initials.upper(), 'role': role}
