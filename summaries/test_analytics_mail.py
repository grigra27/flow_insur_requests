"""Синтетический журнал писем. Все проверки читают локальные записи без вызова исполнителя."""
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import Group, User
from django.test import TestCase, override_settings
from django.urls import reverse

from flow_mail.models import Dispatch, ExternalMark, Item, Letter, SavedEdit
from insurance_requests.models import InsuranceRequest
from summaries.models import InsuranceCompany


class MailJournalTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user('mail-audit')
        cls.admin.groups.add(Group.objects.get_or_create(name='Администраторы')[0])
        cls.actor = User.objects.create_user('sender', first_name='Сотрудник', last_name='Первый')
        cls.actor.groups.add(Group.objects.get_or_create(name='Пользователи')[0])
        cls.company = InsuranceCompany.objects.create(name='Верба', display_name='СК Верба')
        cls.other = InsuranceCompany.objects.create(name='Клён', display_name='Клён')
        cls.start = datetime(2026, 11, 30, 21, 0, tzinfo=dt_timezone.utc)  # 1 декабря 00:00 МСК
        cls.requests = [
            InsuranceRequest.objects.create(
                client_name='Синтетика', inn='1234567890', dfa_number=f'LEASE-XX{n}',
                insurance_type='страхование имущества', response_deadline=cls.start,
            ) for n in range(3)
        ]
        cls.url = reverse('summaries:mail_outbox')

    def setUp(self):
        self.client.force_login(self.admin)
        self.transport = patch('flow_mail.policy.MailClient', side_effect=AssertionError('No API')).start()
        self.addCleanup(patch.stopall)

    def make(self, state='accepted', *, actor=None, company=None, subject='Заявка синтетика',
             group=None, sources=None, when=None, kind='quote', confirmed=True):
        company = company or self.company
        group = group or Dispatch.objects.create(
            actor_id=(actor or self.actor).pk, origin_id=self.requests[0].pk,
            executor='polis', mode='single', state='confirmed' if confirmed else 'draft',
            confirmed_at=(when or self.start) if confirmed else None,
            preview={'sender': 'sender@example.invalid', 'preview_token': 'SECRET-PREVIEW'},
        )
        letter = Letter.objects.create(
            dispatch=group, company=company, company_name=str(company), state=state, kind=kind, purpose=kind,
            content={'original_to': ['PRIVATE-ROUTE'], 'override_reason': 'По указанию директора',
                     'manifest': {
                         'to': ['first@example.invalid'], 'cc': ['second@example.invalid'],
                         'subject': subject, 'body': 'Реальный текст <script>hidden()</script>',
                         'files': [{'filename': 'Договор.pdf', 'size_bytes': 2048, 'upload_id': 'PRIVATE-ID'}],
                         'bcc': ['PRIVATE-BCC'],
                     }},
            result={'recipients': [
                {'role': 'to', 'address': 'first@example.invalid', 'state': 'accepted', 'code': 250},
                {'role': 'cc', 'address': 'second@example.invalid', 'state': 'rejected', 'code': 551},
                {'role': 'bcc', 'address': 'PRIVATE-BCC', 'state': 'accepted'},
                {'role': 'cc', 'address': 'PRIVATE-UNKNOWN', 'state': 'accepted'},
            ]},
        )
        for n, source in enumerate(sources or self.requests[:1], start=1):
            Item.objects.create(request_id=source.pk, position=n, letter=letter, fields={})
        return letter

    def detail(self, letter):
        return reverse('summaries:mail_detail', args=[letter.pk])

    def test_mail_for_active_employees_including_colleagues_get_only(self):
        letter = self.make(actor=self.admin, subject='Письмо коллеги')
        inbox = reverse('summaries:mail_inbox')
        pages = [self.url, self.detail(letter), inbox]
        self.assertEqual(pages, ['/mail/', f'/mail/{letter.pk}/', '/mail/inbox/'])
        for user in (self.actor, self.admin):
            self.client.force_login(user)
            for url in pages:
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertIn('no-store', response.headers['Cache-Control'])
                self.assertEqual(response.context['app_navigation']['current_section']['label'], 'Письма')
                self.assertEqual(self.client.post(url).status_code, 405)
                if url == inbox:
                    self.assertContains(response, 'Входящие')
                    self.assertNotContains(response, 'Письмо коллеги')
                else:
                    self.assertContains(response, 'Письмо коллеги')
        self.client.logout()
        for url in pages:
            self.assertEqual(self.client.get(url).status_code, 302)
        for user in (User.objects.create_user('no-role'), User.objects.create_superuser('admin-not-in-group')):
            self.client.force_login(user)
            for url in pages:
                self.assertNotContains(self.client.get(url), 'Письмо коллеги', status_code=403)
        self.actor.is_active = False
        self.actor.save(update_fields=['is_active'])
        self.client.force_login(self.actor)
        for url in pages:
            self.assertIn(self.client.get(url).status_code, (302, 403))
        self.transport.assert_not_called()

    def test_legacy_links_stay_admin_only_and_employee_analytics_stays_restricted(self):
        letter = self.make()
        self.actor.is_staff = self.actor.is_superuser = True
        self.actor.save(update_fields=['is_staff', 'is_superuser'])
        self.client.force_login(self.actor)
        users = Group.objects.get(name='Пользователи')
        admins = Group.objects.get(name='Администраторы')
        for groups, expected in (([users], 403), ([users, admins], 200), ([users], 403)):
            with self.subTest(status=expected):
                self.actor.groups.set(groups)
                overview = self.client.get(reverse('summaries:analytics'))
                employees = self.client.get(reverse('summaries:analytics_managers'))
                self.assertEqual(employees.status_code, expected)
                for url in (reverse('summaries:analytics_mail'), reverse('summaries:analytics_mail_detail', args=[letter.pk])):
                    response = self.client.get(url)
                    self.assertEqual(response.status_code, employees.status_code)
                    if expected == 403:
                        self.assertNotContains(response, 'first@example.invalid', status_code=403)
                self.assertNotContains(overview, reverse('summaries:analytics_mail'))
                self.assertContains(overview, self.url)
                self.assertEqual(self.client.get(self.detail(letter)).status_code, 200)

    def test_private_edits_external_marks_and_previews_are_excluded(self):
        SavedEdit.objects.create(actor_id=self.actor.pk, origin_id=self.requests[0].pk, item_ids=[],
                                 fields={'subject': 'Секретный текст'})
        ExternalMark.objects.create(request_id=self.requests[0].pk, actor_id=self.actor.pk)
        for state in ('draft', 'expired', 'cancelled', 'accepted'):
            hidden = self.make(state, subject='Секретный текст', confirmed=False)
            self.assertEqual(self.client.get(self.detail(hidden)).status_code, 404)
        hidden = self.make('draft')
        self.assertEqual(self.client.get(self.detail(hidden)).status_code, 404)
        response = self.client.get(self.url)
        self.assertContains(response, 'Журнал пока пуст')
        self.assertNotContains(response, 'Секретный текст')
        self.assertNotContains(response, 'Сотрудник Первый')
        self.assertNotContains(response, 'СК Верба')
        self.assertEqual(response.context['page'].paginator.count, 0)

    def test_group_access_applies_before_stats_and_filters(self):
        colleague = User.objects.create_user('colleague')
        colleague.groups.add(Group.objects.get(name='Пользователи'))
        self.client.force_login(colleague)
        visible = self.make('accepted', sources=self.requests[:1])
        self.make('accepted', group=visible.dispatch, sources=self.requests[1:2])
        with self.settings(FLOW_MAIL_OBJECT_ACCESS=lambda user, obj: obj.pk != self.requests[1].pk):
            response = self.client.get(self.url)
            self.assertEqual(response.context['tiles'][0][2], 0)
            self.assertEqual(self.client.get(self.detail(visible)).status_code, 404)
            self.assertNotContains(response, 'Сотрудник Первый')
            self.assertNotContains(response, 'СК Верба')
        self.requests[1].delete()
        self.assertEqual(self.client.get(self.detail(visible)).status_code, 404)
        self.assertEqual(self.client.get(self.url).context['tiles'][0][2], 0)

    def test_confirmed_manifest_is_escaped_with_only_visible_recipient_results(self):
        self.client.force_login(self.actor)
        letter = self.make(sources=self.requests[:2])
        response = self.client.get(self.detail(letter))
        for text in ('Сотрудник Первый', 'Договор.pdf', 'first@example.invalid',
                     'second@example.invalid', 'Отправлено', 'Реальный текст &lt;script&gt;'):
            self.assertContains(response, text)
        for source in self.requests[:2]:
            self.assertContains(response, reverse('insurance_requests:request_detail', args=[source.pk]))
        for page in (response, self.client.get(self.url)):
            for text in ('SECRET-PREVIEW', 'PRIVATE-', str(letter.dispatch.key), '<script>hidden()', 'SMTP',
                         'ZS-' + str(letter.pk), 'По указанию директора'):
                self.assertNotContains(page, text)
        self.transport.assert_not_called()

    def test_states_do_not_double_count_a_batch_and_are_clickable(self):
        self.make(sources=self.requests[:2])
        for state in ('partial', 'failed', 'queued', 'sending', 'pending', 'unknown', 'cancelled', 'expired'):
            self.make(state)
        response = self.client.get(self.url, {'status': 'active'})
        self.assertEqual({key: amount for key, label, amount in response.context['tiles']},
                         {'': 9, 'attention': 3, 'accepted': 1, 'partial': 1, 'failed': 1, 'unknown': 1,
                          'active': 3, 'stopped': 2})
        self.assertEqual({row['state'] for row in response.context['rows']}, {'queued', 'pending', 'sending'})
        self.assertContains(response, 'status=unknown')

    def test_date_range_and_employee_company_and_kind(self):
        self.make(when=self.start - timedelta(seconds=1))
        midnight = self.make()
        self.make(when=self.start + timedelta(days=1))
        self.make(company=self.other)
        self.make(actor=self.admin)
        self.make(kind='reminder')
        selected = self.client.get(self.url, {
            'start_date': '2026-12-01', 'end_date': '2026-12-01', 'kind': 'quote',
            'actor': self.actor.pk, 'company': self.company.pk,
        })
        self.assertEqual([r['id'] for r in selected.context['rows']], [midnight.pk])
        for bad in ({'actor': 'x'}, {'end_date': '9999-12-31'}, {'status': 'fake'},
                    {'start_date': '2026-12-02', 'end_date': '2026-12-01'}):
            response = self.client.get(self.url, bad)
            self.assertTrue(response.context['form'].errors)
            self.assertFalse(response.context['rows'])

    def test_request_search_and_code_and_pagination(self):
        group = self.make(sources=self.requests[:2])
        for n in range(25):
            self.make('failed', sources=self.requests[2:])
        response = self.client.get(self.url, {'page': 2, 'kind': 'quote'})
        self.assertEqual(len(response.context['rows']), 1)
        self.assertContains(response, 'kind=quote')
        for value in ('№ ' + str(self.requests[1].pk), 'LEASE-XX1', 'ZS-' + str(group.pk), str(group.pk)):
            response = self.client.get(self.url, {'q': value})
            self.assertEqual([r['id'] for r in response.context['rows']], [group.pk])
        self.assertFalse(self.client.get(self.url, {'q': str(uuid4())}).context['rows'])

    def test_return_to_filtered_page_and_follow_links_from_inbox(self):
        letter = self.make()
        query = '?kind=quote&actor=me&page=2'
        expected = (self.url + query).replace('&', '&amp;')
        self.client.force_login(self.actor)
        for url in (self.detail(letter), reverse('summaries:mail_inbox')):
            response = self.client.get(url + query)
            self.assertContains(response, f'href="{expected}"')
        page = self.client.get(self.url + query)
        self.assertContains(page, self.detail(letter) + query.replace('&', '&amp;'))
        self.transport.assert_not_called()

    def test_find_from_copied_reply_and_open_each_position(self):
        # An employee can paste the entire line, quoted text or the mail client header.
        letter = self.make(sources=self.requests, subject='Мельница 42 · партия объектов')
        self.make(subject='Другая партия')
        key = str(letter.pk)
        for query in (
            f'Код запроса: ZS-{key}', f'> Код запроса:\u00a0zs-{key.upper()}',
            f'ZS-{key[:10]}\u200b{key[10:]}', f'<zs.{key}@example.invalid>',
            f'Message-ID: <zs.{key}@example.invalid>', f'In-Reply-To: <zs.{key}@example.invalid>',
            f'zs.{key}@example.invalid', 'Re: Мельница 42 · партия объектов', 'Мельница 42',
        ):
            with self.subTest(query=query):
                response = self.client.get(self.url, {'q': query})
                self.assertEqual([r['id'] for r in response.context['rows']], [letter.pk])
                for source in self.requests:
                    self.assertContains(response, reverse('insurance_requests:request_detail', args=[source.pk]))

    def test_subject_search_respects_visibility_and_filters(self):
        subject = 'Партия ' + 'дом ' * 45 + '№45'
        selected = self.make(subject=subject)
        self.make(subject=subject, confirmed=False)
        self.make(subject=subject, sources=self.requests[1:2])
        with self.settings(FLOW_MAIL_OBJECT_ACCESS=lambda user, obj: obj.pk != self.requests[1].pk):
            for query in (subject, 'RE: Fwd: ' + subject, 'Ответ: ' + subject):
                response = self.client.get(self.url, {'q': query})
                self.assertEqual([r['id'] for r in response.context['rows']], [selected.pk])
            for q in (subject, f'Код запроса: ZS-{selected.pk}'):
                response = self.client.get(self.url, {'q': q, 'company': self.other.pk})
                self.assertFalse(response.context['rows'])
            for q in ('Re:', f'<other.{selected.pk}@example.invalid>', 'PRIVATE-BCC'):
                self.assertFalse(self.client.get(self.url, {'q': q}).context['rows'])

    def test_deleted_sender_still_has_a_visible_record(self):
        sender = User.objects.create_user('former')
        letter = self.make(actor=sender)
        name = f'Сотрудник № {sender.pk}'
        sender.delete()
        self.assertContains(self.client.get(self.url), name)
        self.assertContains(self.client.get(self.detail(letter)), name)
