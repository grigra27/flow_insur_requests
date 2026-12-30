from django.contrib.auth.models import Group, User
from django.test import Client, RequestFactory, TestCase
from django.urls import resolve, reverse

from onlineservice.context_processors import navigation_context


class AnalyticsPlaceholderAccessTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin_group, _ = Group.objects.get_or_create(name='Администраторы')
        self.user_group, _ = Group.objects.get_or_create(name='Пользователи')

        self.admin_user = User.objects.create_user(
            username='analytics_admin',
            email='analytics_admin@example.com',
            password='testpass123',
        )
        self.admin_user.groups.add(self.admin_group)

        self.regular_user = User.objects.create_user(
            username='analytics_user',
            email='analytics_user@example.com',
            password='testpass123',
        )
        self.regular_user.groups.add(self.user_group)

    def test_analytics_page_available_for_admin_group(self):
        self.client.login(username='analytics_admin', password='testpass123')

        response = self.client.get(reverse('summaries:analytics'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'summaries/analytics_placeholder.html')
        self.assertContains(response, 'Аналитика')

    def test_analytics_page_open_for_regular_user(self):
        self.client.login(username='analytics_user', password='testpass123')

        response = self.client.get(reverse('summaries:analytics'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'summaries/analytics_placeholder.html')

    def test_analytics_companies_page_available_for_admin(self):
        self.client.login(username='analytics_admin', password='testpass123')

        response = self.client.get(reverse('summaries:analytics_insurance_companies'))

        self.assertEqual(response.status_code, 200)

    def test_analytics_companies_page_open_for_regular_user(self):
        self.client.login(username='analytics_user', password='testpass123')

        response = self.client.get(reverse('summaries:analytics_insurance_companies'))

        self.assertEqual(response.status_code, 200)

    def test_employees_pages_forbidden_for_regular_user(self):
        self.client.login(username='analytics_user', password='testpass123')

        for url in (reverse('summaries:analytics_managers'),
                    reverse('summaries:analytics_manager_detail', args=[self.admin_user.pk]),
                    reverse('summaries:export_analytics_managers_widget')):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 403, url)
            self.assertTemplateUsed(response, 'insurance_requests/access_denied.html')

    def test_removed_statistics_pages_redirect_to_analytics(self):
        # Старая «Статистика» удалена (analytics_redesign_2026_09, задача 1.3).
        self.client.login(username='analytics_admin', password='testpass123')

        for path in ('/summaries/statistics/', '/summaries/statistics/export/'):
            with self.subTest(path=path):
                response = self.client.get(path, {'period': '30'})
                self.assertRedirects(
                    response, reverse('summaries:analytics'), fetch_redirect_response=False,
                )

    def test_summary_list_has_no_statistics_button(self):
        self.client.login(username='analytics_user', password='testpass123')

        response = self.client.get(reverse('summaries:summary_list'))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, '/summaries/statistics/')

    def test_top_menu_item_visible_for_everyone(self):
        analytics_url = reverse('summaries:analytics')
        analytics_offers_url = '/summaries/analytics/insurance-offers/'
        analytics_companies_url = reverse('summaries:analytics_insurance_companies')

        self.client.login(username='analytics_admin', password='testpass123')
        admin_response = self.client.get(reverse('summaries:summary_list'))
        self.assertContains(admin_response, analytics_url)
        self.assertNotContains(admin_response, analytics_offers_url)
        self.assertContains(admin_response, analytics_companies_url)
        self.assertContains(admin_response, 'Аналитика')

        self.client.logout()
        self.client.login(username='analytics_user', password='testpass123')
        user_response = self.client.get(reverse('summaries:summary_list'))
        self.assertContains(user_response, analytics_url)
        self.assertNotContains(user_response, analytics_offers_url)
        self.assertContains(user_response, analytics_companies_url)
        # «Сотрудники» остаются в меню, сама страница закрыта (см. test_employees_pages_forbidden_for_regular_user)
        self.assertContains(user_response, reverse('summaries:analytics_managers'))

    def test_analytics_page_uses_its_own_navigation_section(self):
        self.client.login(username='analytics_admin', password='testpass123')

        response = self.client.get(reverse('summaries:analytics'))

        self.assertEqual(response.status_code, 200)
        app_navigation = response.context['app_navigation']
        self.assertEqual(app_navigation['current_section']['label'], 'Аналитика')
        self.assertEqual(app_navigation['current_context_label'], 'Аналитика')

        section_labels = [item['label'] for item in app_navigation['section_items']]
        self.assertIn('Обзор аналитики', section_labels)
        self.assertNotIn('Страховые предложения', section_labels)
        self.assertIn('Страховые компании', section_labels)
        self.assertNotIn('Статистика', section_labels)
        self.assertNotIn('Справка', section_labels)
        self.assertNotContains(response, 'Своды / Аналитика')

    def test_mail_is_a_single_top_level_link_for_both_employee_roles(self):
        outbox = reverse('summaries:mail_outbox')
        for user, role in ((self.regular_user, 'Пользователь'), (self.admin_user, 'Администратор')):
            with self.subTest(role=role):
                self.client.force_login(user)
                response = self.client.get(reverse('summaries:analytics'))
                navigation = response.context['app_navigation']
                items = navigation['main_items']
                labels = [item['label'] for item in items]
                pos = labels.index('Письма')
                self.assertEqual(labels[pos - 1:pos + 2], ['Сделки', 'Письма', 'Аналитика'])
                self.assertEqual(items[pos]['url'], outbox)
                self.assertEqual(items[pos]['children'], [])
                self.assertFalse(items[pos]['active'])
                self.assertTrue(items[pos + 1]['active'])
                self.assertNotIn('Письма', [child['label'] for child in items[pos + 1]['children']])
                self.assertNotIn('Письма', [link['label'] for link in navigation['section_items']])
                self.assertContains(response, f'href="{outbox}"', count=1)
                _, work, reports = response.content.decode().split('<ul class="navbar-nav app-nav-links"')
                self.assertIn('Сделки', work)
                self.assertNotIn(outbox, work)
                self.assertIn(f'href="{outbox}"', reports)
                self.assertIn('Аналитика', reports.split('</ul>', 1)[0])
                self.assertNotContains(response, reverse('summaries:analytics_mail'))
                self.assertNotContains(response, 'Журнал писем')
                self.assertEqual(response.context['app_user']['role'], role)

    def test_mail_pages_keep_one_active_section_and_return_to_filtered_list(self):
        outbox = reverse('summaries:mail_outbox')
        details = reverse('summaries:mail_detail', args=['00000000-0000-0000-0000-000000000001'])
        for path, title in ((outbox, 'Исходящие'), (reverse('summaries:mail_inbox'), 'Входящие'),
                            (details, 'Карточка письма')):
            with self.subTest(path=path):
                request = RequestFactory().get(path, {'kind': 'reminder', 'page': '2'})
                request.resolver_match = resolve(path)
                request.user = self.regular_user
                context = navigation_context(request)
                navigation = context['app_navigation']
                self.assertEqual([item['label'] for item in navigation['main_items'] if item['active']], ['Письма'])
                self.assertEqual(navigation['current_section']['label'], 'Письма')
                self.assertEqual(navigation['current_page'], title)
                self.assertEqual(navigation['section_items'], [])
                self.assertEqual(navigation['breadcrumbs'][0]['url'], f'{outbox}?kind=reminder&page=2')
                self.assertEqual(context['app_layout']['mode'], 'wide')

    def test_mail_menu_is_hidden_without_active_employee_access(self):
        self.regular_user.is_active = False
        for user in (None, User.objects.create_user('guest'), User.objects.create_user('root', is_superuser=True),
                     self.regular_user):
            with self.subTest(user=user):
                request = RequestFactory().get('/')
                request.user = user
                items = navigation_context(request)['app_navigation']['main_items']
                self.assertNotIn('Письма', [item['label'] for item in items])

    def test_manager_analytics_pages_do_not_activate_summaries_menu(self):
        self.client.login(username='analytics_admin', password='testpass123')

        urls = [
            reverse('summaries:analytics_managers'),
            reverse('summaries:analytics_manager_detail', kwargs={'user_id': self.admin_user.pk}),
        ]

        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertEqual(response.status_code, 200)
                main_items = {
                    item['label']: item['active']
                    for item in response.context['app_navigation']['main_items']
                }
                self.assertFalse(main_items['Своды'])
                self.assertTrue(main_items['Аналитика'])
                self.assertEqual(
                    response.context['app_navigation']['current_section']['label'],
                    'Аналитика',
                )

    def test_recognition_quality_pages_live_in_analytics_service_section(self):
        # Задача 1.5: правки парсера — подраздел «Служебное» в меню «Аналитика».
        self.client.login(username='analytics_admin', password='testpass123')

        for query in ('', '?tab=post'):
            with self.subTest(query=query):
                response = self.client.get(reverse('summaries:analytics_parser_edits') + query)

                self.assertEqual(response.status_code, 200)
                navigation = response.context['app_navigation']
                main_items = {item['label']: item['active'] for item in navigation['main_items']}
                self.assertTrue(main_items['Аналитика'])
                self.assertFalse(main_items['Своды'])
                self.assertEqual(navigation['current_section']['label'], 'Аналитика')
                section_labels = [item['label'] for item in navigation['section_items']]
                self.assertIn('Служебное: распознавание', section_labels)
                self.assertNotIn('Служебное: после создания', section_labels)  # теперь вкладка (5.6)

    def test_recognition_quality_link_visible_to_regular_users(self):
        self.client.login(username='analytics_user', password='testpass123')

        response = self.client.get(reverse('summaries:summary_list'))

        self.assertContains(response, reverse('summaries:analytics_parser_edits'))
