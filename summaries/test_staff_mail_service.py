"""Журнал сотрудников. Синтетические письма, без обращений к почтовому сервису."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import Group, User
from django.http import Http404
from django.test import TestCase
from django.urls import reverse

from flow_mail.models import Dispatch, Item, Letter
from insurance_requests.models import InsuranceRequest
from summaries.models import InsuranceCompany, InsuranceSummary
from summaries.services.analytics_mail import detail, journal


class StaffMailServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        staff = Group.objects.get_or_create(name='Пользователи')[0]
        cls.actor = User.objects.create_user('sender')
        cls.other = User.objects.create_user('colleague')
        staff.user_set.add(cls.actor, cls.other)
        cls.company = InsuranceCompany.objects.create(name='Тест', display_name='СК Тест')
        cls.when = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
        cls.sources = [
            InsuranceRequest.objects.create(
                client_name='Мороз и Солнце', dfa_number='LEASE-TEST', inn='1234567890',
                insurance_type='страхование имущества', response_deadline=cls.when,
                item_no=i, item_count=2, brand='Тест', model=f'Модель {i}',
            ) for i in (1, 2)
        ]

    def setUp(self):
        transport = patch('flow_mail.policy.MailClient', side_effect=AssertionError('No API'))
        transport.start()
        self.addCleanup(transport.stop)

    def letter(self, state='accepted', *, actor=None, group=None, sources=None, kind='quote',
               when=None, confirmed=True):
        group = group or Dispatch.objects.create(
            origin_id=self.sources[0].pk, actor_id=(actor or self.actor).pk, executor='polis',
            confirmed_at=(when or self.when) if confirmed else None, issue='PRIVATE-ISSUE',
            preview={'preview_token': 'PRIVATE-TOKEN'},
        )
        letter = Letter.objects.create(
            dispatch=group, company=self.company, company_name=str(self.company),
            state=state, kind=kind, purpose=kind, content={
                'recipient_names': {'to@example.invalid': 'Анна', 'bcc@example.invalid': 'PRIVATE-BCC'},
                'override_reason': 'PRIVATE-OVERRIDE',
                'manifest': {
                    'subject': 'Согласование (объект)', 'body': 'Текст для проверки',
                    'to': ['to@example.invalid'], 'cc': ['cc@example.invalid'], 'bcc': ['bcc@example.invalid'],
                    'files': [
                        {'filename': 'Тест.pdf', 'size_bytes': 42, 'upload_id': str(uuid4()), 'sha256': 'f' * 64},
                        {'filename': 'Архив.pdf', 'size_bytes': 1, 'upload_id': 'PRIVATE-ID'},
                    ],
                },
            }, result={'reason_code': 'PRIVATE-CODE', 'copy_status': 'PRIVATE-COPY', 'recipients': [
                {'address': 'to@example.invalid', 'state': 'accepted', 'role': 'to'},
                {'address': 'bcc@example.invalid', 'state': 'accepted', 'role': 'bcc'},
            ]},
        )
        for position, source in enumerate(sources or self.sources, 1):
            Item.objects.create(request_id=source.pk, letter=letter, position=position, fields={})
        return letter

    def outbox(self, **params):
        return journal(self.actor, params)

    def test_only_confirmed_outgoing_letters_and_safe_links(self):
        letter = self.letter()
        self.letter(confirmed=False)
        self.letter('draft')
        page = self.outbox()
        self.assertEqual(page['page'].paginator.count, 1)
        self.assertEqual(page['rows'], list(page['page']))
        info = detail(self.other, letter.pk)
        self.assertEqual([r['role'] for r in info['recipients']], ['Кому', 'Копия'])
        self.assertEqual(info['recipients'][0]['name'], 'Анна')
        self.assertEqual(info['files'], [
            {'filename': 'Тест.pdf', 'size': 42, 'url': reverse('flow_mail:download', args=[
                letter.pk, letter.content['manifest']['files'][0]['upload_id']])},
            {'filename': 'Архив.pdf', 'size': 1, 'url': ''},
        ])
        for record in (info, page['rows'][0]):
            self.assertNotIn('PRIVATE-', str(record))
            self.assertNotIn('bcc@example.invalid', str(record))
        for q in ('PRIVATE-', 'bcc@example.invalid', 'Текст для проверки'):
            self.assertEqual(self.outbox(q=q)['rows'], [])

    def test_search_preserves_batch_and_all_object_links(self):
        letter = self.letter()
        first, second = self.sources
        summary = InsuranceSummary.objects.create(request=first)
        closed = InsuranceSummary.objects.create(
            request=second, status='completed_accepted', selected_company=self.company.name)
        for q in ('мороз', 'lease-test', f'№ {second.pk}', 'Re: согласование (объект)', f'ZS-{letter.pk}'):
            with self.subTest(q=q):
                page = self.outbox(q=q)
                self.assertEqual(page['tiles'][0][2], 1)
                row, = page['rows']
                self.assertEqual(row['deal_name'], 'LEASE-TEST')
                self.assertEqual(row['client'], first.client_name)
                self.assertFalse(row['deal_url'])
                with self.assertNumQueries(0):
                    a, b = row['requests']
                    self.assertEqual(a.mail_url, reverse('insurance_requests:request_detail', args=[first.pk]))
                    self.assertEqual(b.mail_history_url, reverse('flow_mail:history', args=[second.pk]))
                    self.assertEqual(a.mail_summary_url, reverse('summaries:summary_detail', args=[summary.pk]))
                    self.assertFalse(a.mail_deal_url)
                    self.assertEqual(b.mail_deal_url, reverse('summaries:deal_summary', args=[closed.pk]))
                    self.assertIn('объект 2', b.get_display_name())
                    self.assertEqual(b.mail_object, 'Тест Модель 2')
        single = self.letter(sources=[second])
        info = detail(self.actor, single.pk)
        self.assertEqual(info['deal_url'], reverse('summaries:deal_summary', args=[closed.pk]))

    def test_mine_and_attention_are_intersections_with_existing_filters(self):
        self.letter(actor=self.other)
        self.assertEqual(self.outbox(actor='me')['rows'], [])
        self.letter('failed', actor=self.other, kind='reminder')
        self.letter('failed', kind='reminder', when=self.when - timedelta(days=1))
        self.letter('failed', kind='update')
        for state in ('partial', 'failed', 'unknown', 'accepted', 'queued'):
            self.letter(state, kind='reminder')
        filters = dict(kind='reminder', company=self.company.pk, actor='me', start_date='2026-12-10')
        page = self.outbox(status='attention', **filters)
        self.assertTrue(page['mine'])
        self.assertEqual([t[2] for t in page['tiles'][:2]], [5, 3])
        self.assertEqual(sum(t[2] for t in page['tiles'][2:]), 5)
        self.assertEqual({r['state'] for r in page['rows']}, {'partial', 'failed', 'unknown'})
        self.assertTrue(all(r['next_step'] for r in page['rows']))
        self.assertEqual(len(self.outbox(status='accepted', **filters)['rows']), 1)
        self.assertEqual(len(self.outbox(actor=str(self.other.pk))['rows']), 2)

    def test_full_page_uses_bulk_lookups_and_stable_order_for_equal_dates(self):
        letters = [self.letter() for _ in range(26)]
        expected = sorted([letter.pk for letter in letters], reverse=True)
        # Справочники, счётчики, страница, объекты письма и заявки со сводами.
        with self.assertNumQueries(8):
            page = self.outbox()
        self.assertEqual([r['id'] for r in page['rows']], expected[:25])
        self.assertEqual([r['id'] for r in self.outbox(page='2')['rows']], expected[25:])
        with self.assertNumQueries(4):
            detail(self.other, expected[0])

    def test_missing_or_restricted_sibling_hides_dispatch_everywhere(self):
        first, second = self.sources
        letter = self.letter(sources=[first])
        self.letter(group=letter.dispatch, sources=[second])
        with self.settings(FLOW_MAIL_OBJECT_ACCESS=lambda user, obj: obj.pk != second.pk):
            page = self.outbox(q='мороз', actor='me')
            self.assertEqual(page['rows'], [])
            self.assertFalse(any(t[2] for t in page['tiles']))
            self.assertNotIn('СК Тест', str(page['form']['company']))
            self.assertNotIn('sender', str(page['form']['actor']))
            with self.assertRaises(Http404):
                detail(self.actor, letter.pk)
        second.delete()
        self.assertEqual(self.outbox()['rows'], [])
        with self.assertRaises(Http404):
            detail(self.actor, letter.pk)
