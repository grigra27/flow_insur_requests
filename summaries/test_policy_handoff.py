from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import Group, User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from insurance_requests.models import InsuranceRequest
from .models import InsuranceOffer, InsuranceSummary, InsurerResponse, PolicyHandoffCode, PolicyVariantDecision


@override_settings(FLOW_HANDOFF_ENABLED=True, FLOW_POLIS_BASE_URL='http://127.0.0.1:8901',
                   FLOW_SERVICE_TOKEN='service-test-key', FLOW_HANDOFF_GROUP='')
class PolicyHandoffTests(TestCase):
    auth = {'HTTP_AUTHORIZATION': 'Bearer service-test-key'}

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user('flow-manager')
        group, _ = Group.objects.get_or_create(name='Пользователи')
        cls.user.groups.add(group)
        cls.req = InsuranceRequest.objects.create(
            client_name='Тест', inn='1234567890', dfa_number='0001-А', insurance_type='КАСКО',
            insurance_period='1 год', branch='Москва', object_description='Автомобиль', manufacturing_year='2025',
        )
        cls.summary = InsuranceSummary.objects.create(
            request=cls.req, status='completed_accepted', selected_company='Абсолют',
            completed_at=timezone.now() - timedelta(days=60),
        )
        cls.offer = InsuranceOffer.objects.create(summary=cls.summary, company_name='Абсолют', insurance_year=1,
            insurance_sum=Decimal('1000'), premium_with_franchise_1=Decimal('100'))
        cls.start = reverse('summaries:policy_start', args=[cls.summary.pk])
        cls.lookup = reverse('flow_current', args=[cls.summary.pk])
        cls.variant = reverse('summaries:policy_variant', args=[cls.summary.pk])

    def setUp(self):
        self.client.force_login(self.user)
        self.service = Client(enforce_csrf_checks=True)

    def snapshot(self):
        return self.service.get(self.lookup, **self.auth).json()['snapshot']

    def code(self):
        return parse_qs(urlsplit(self.client.post(self.start)['Location']).query)['code'][0]

    def exchange(self, code, **auth):
        return self.service.post(reverse('flow_exchange'), {'code':code}, content_type='application/json', **auth)

    @override_settings(FLOW_HANDOFF_GROUP='Пилот оформления')
    @patch('summaries.services.policy_handoff.requests.get')
    def test_ordinary_employee_pilot_access_is_independent_of_destination_account(self, get):
        get.return_value = Mock(status_code=200)
        get.return_value.json.return_value = {'links': [], 'mode': None, 'total': 0}
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_staff)
        self.assertFalse(self.user.is_superuser)
        url = reverse('summaries:summary_detail', args=[self.summary.pk])
        self.assertNotContains(self.client.get(url), 'Создать полис')
        self.assertEqual(self.client.post(self.start).status_code, 403)

        pilot = Group.objects.create(name='Пилот оформления')
        self.user.groups.add(pilot)
        self.assertContains(self.client.get(url), 'Создать полис')
        # The destination exchanges an opaque code without a browser session or user identifiers.
        code = self.code()
        self.assertEqual(PolicyHandoffCode.objects.get().issued_by, self.user)
        reply = self.exchange(code, **self.auth)
        self.assertEqual(reply.status_code, 200)
        self.assertNotIn(self.user.username, reply.content.decode())
        snapshot = reply.json()['snapshot']
        self.assertFalse({'user', 'user_id', 'username', 'issued_by'} & snapshot.keys())

        pending = self.code()
        self.user.groups.remove(pilot)
        self.assertEqual(self.exchange(pending, **self.auth).status_code, 403)

    @patch('summaries.services.policy_handoff.requests.get')
    def test_pledge_blocks_new_handoff_but_keeps_existing_registry_links(self, get):
        code = self.code()
        InsuranceRequest.objects.filter(pk=self.req.pk).update(is_pledged_property=True)
        self.assertEqual(self.client.post(self.start).status_code, 409)
        self.assertEqual(self.client.get(self.variant).status_code, 409)
        self.assertEqual(self.service.get(self.lookup, **self.auth).status_code, 409)
        self.assertEqual(self.exchange(code, **self.auth).status_code, 409)
        get.return_value = Mock(status_code=200)
        get.return_value.json.return_value = {
            'mode': 'separate', 'total': 2,
            'links': [{'policy_id': 25, 'policy_number': 'УЧЕБНЫЙ-25', 'position': 1}],
        }
        detail = self.client.get(reverse('summaries:summary_detail', args=[self.summary.pk]))
        self.assertContains(detail, 'Оформлено 1 из 2')
        self.assertContains(detail, '/policies/25/')
        self.assertContains(detail, 'Залоговые полисы оформляются')
        self.assertNotContains(detail, 'Оформить последний объект')
        self.assertTrue(get.call_args.args[0].endswith(f'/summaries/{self.summary.pk}/links/'))

    @patch('summaries.services.policy_handoff.requests.get')
    def test_seized_reclassification_blocks_old_codes_and_keeps_link_by_summary_id(self, get):
        code = self.code()
        InsuranceRequest.objects.filter(pk=self.req.pk).update(is_seized_property=True)
        self.assertEqual(self.client.post(self.start).status_code, 409)
        self.assertEqual(self.client.get(self.variant).status_code, 409)
        self.assertEqual(self.service.get(self.lookup, **self.auth).status_code, 409)
        self.assertEqual(self.exchange(code, **self.auth).status_code, 409)
        get.return_value = Mock(status_code=200)
        get.return_value.json.return_value = {
            'mode': 'common', 'total': 1,
            'links': [{'policy_id': 25, 'policy_number': 'УЧЕБНЫЙ-25', 'position': 0}],
        }
        detail = self.client.get(reverse('summaries:summary_detail', args=[self.summary.pk]))
        self.assertContains(detail, '/policies/25/')
        self.assertContains(detail, 'Полис на изъятое имущество оформляется')
        self.assertNotContains(detail, 'Создать полис')
        self.assertTrue(get.call_args.args[0].endswith(f'/summaries/{self.summary.pk}/links/'))

    def test_private_one_time_exchange_and_expiry(self):
        code = self.code()
        self.assertNotEqual(code, PolicyHandoffCode.objects.get().digest)
        self.assertEqual(self.service.get(self.lookup).status_code, 401)
        self.assertEqual(self.exchange(code).status_code, 401)
        ok = self.exchange(code, **self.auth)
        self.assertEqual(ok.status_code, 200)
        self.assertIn('no-store', ok['Cache-Control'])
        snapshot = ok.json()['snapshot']
        self.assertEqual(snapshot['offers'], [{'year': 1, 'premium': '100.00', 'franchise': '0.00',
                                               'insurance_sum': '1000.00', 'installments': 1}])
        self.assertEqual(snapshot['property_year'], 2025)
        self.assertEqual(self.exchange(code, **self.auth).status_code, 410)
        expired = self.code()
        PolicyHandoffCode.objects.update(expires_at=timezone.now()-timedelta(seconds=1))
        self.assertEqual(self.exchange(expired, **self.auth).status_code, 410)

    def test_legacy_choice_audited_without_changing_completion_date(self):
        InsuranceOffer.objects.filter(pk=self.offer.pk).update(premium_with_franchise_2=90,
            franchise_2=10, installment_variant_2=True, payments_per_year_variant_2=4)
        old = self.snapshot()
        self.assertIsNone(old['variant'])
        self.assertEqual(old['offers'], [])
        start = self.client.post(self.start)
        self.assertRedirects(start, self.variant, fetch_redirect_response=False)
        self.assertFalse(PolicyHandoffCode.objects.exists())
        revision = self.client.get(start['Location']).context['snapshot']['revision']
        InsuranceOffer.objects.filter(pk=self.offer.pk).update(premium_with_franchise_2=88)
        self.assertEqual(self.client.post(self.variant, {'variant':2, 'revision':revision}).status_code, 409)
        self.assertFalse(PolicyVariantDecision.objects.exists())
        response = self.client.post(self.variant, {'variant':2, 'revision':self.snapshot()['revision']})
        location = urlsplit(response['Location'])
        self.assertEqual(location.path, '/flow/from-zs/')
        code = parse_qs(location.query)['code'][0]
        accepted = self.exchange(code, **self.auth).json()['snapshot']
        self.assertEqual((accepted['variant'],accepted['offers'][0]['premium'],accepted['offers'][0]['installments']), (2,'88.00',4))
        self.assertEqual(PolicyVariantDecision.objects.get().user, self.user)
        self.assertEqual(InsuranceSummary.objects.get(pk=self.summary.pk).completed_at, self.summary.completed_at)

    @patch('requests.sessions.Session.request', side_effect=AssertionError('Список не должен запрашивать реестр полисов'))
    def test_lists_open_source_cards_without_policy_links_or_http_requests(self, external_request):
        for list_name, card_name in [('summary_list', 'summary_detail'), ('deal_list', 'deal_summary')]:
            with self.subTest(list_name=list_name):
                page = self.client.get(reverse(f'summaries:{list_name}'))
                card_url = reverse(f'summaries:{card_name}', args=[self.summary.pk])
                self.assertContains(page, f'href="{card_url}"')
                self.assertNotContains(page, 'href="http://127.0.0.1:8901/policies/')
                self.assertNotContains(page, self.start)
                external_request.assert_not_called()

    def test_revision_tracks_selected_offer_and_request(self):
        initial = self.snapshot()['revision']
        InsuranceOffer.objects.filter(pk=self.offer.pk).update(insurance_sum=1111)
        changed = self.snapshot()['revision']
        self.assertNotEqual(initial, changed)
        InsuranceRequest.objects.filter(pk=self.req.pk).update(manager_name='Другой менеджер')
        self.assertNotEqual(changed, self.snapshot()['revision'])

    def test_multiyear_snapshot_uses_winner_and_separate_costs(self):
        # Вариант 2 не покрывает второй год и не может считаться принятым.
        InsuranceOffer.objects.filter(pk=self.offer.pk).update(premium_with_franchise_2=90)
        InsuranceOffer.objects.create(summary=self.summary, company_name='Абсолют', insurance_year=2,
                                     insurance_sum=900, premium_with_franchise_1=80)
        InsuranceOffer.objects.create(summary=self.summary, company_name='ВСК', insurance_year=1,
                                     insurance_sum=1000, premium_with_franchise_1=60)
        InsurerResponse.objects.update_or_create(summary=self.summary, company_name='Абсолют',
            defaults={'transport_cost':500, 'smr_status':'separate', 'smr_cost':100})
        snapshot = self.snapshot()
        self.assertEqual(snapshot['variant'], 1)
        self.assertEqual([row['premium'] for row in snapshot['offers']], ['100.00', '80.00'])
        self.assertEqual([row['year'] for row in snapshot['offers']], [1, 2])
        self.assertEqual(snapshot['extras']['transport_cost'], '500.00')
        self.assertTrue(snapshot['extras']['smr_status_display'])
        self.assertNotEqual(snapshot['extras']['smr_status_display'], 'separate')

    def test_revoked_acceptance_and_access(self):
        code = self.code()
        InsuranceSummary.objects.filter(pk=self.summary.pk).update(status='collecting')
        self.assertEqual(self.exchange(code, **self.auth).status_code, 409)
        self.assertEqual(self.client.post(self.start).status_code, 409)
        self.assertEqual(self.service.get(self.lookup, **self.auth).status_code, 409)
        with self.settings(FLOW_HANDOFF_GROUP='Пилот'):
            self.assertEqual(self.client.post(self.start).status_code, 403)
        with self.settings(FLOW_HANDOFF_ENABLED=False):
            self.assertEqual(self.service.get(self.lookup, **self.auth).status_code, 404)
        self.assertEqual(Client().post(self.start).status_code, 302)
        external = Client(enforce_csrf_checks=True)
        external.force_login(self.user)
        self.assertEqual(external.post(self.start).status_code, 403)

    @patch('summaries.services.policy_handoff.requests.get')
    def test_ui_distinguishes_incomplete_complete_and_unavailable(self, get):
        url = reverse('summaries:summary_detail', args=[self.summary.pk])
        get.return_value = Mock(status_code=200)
        data = {'links':[], 'mode':None,'total':0}
        get.return_value.json.return_value = data
        self.assertContains(self.client.get(url), 'Создать полис')
        InsuranceRequest.objects.filter(pk=self.req.pk).update(source_object_count=18)
        self.assertContains(self.client.get(url), 'Оформлено 0 из 18')
        data.update(mode='separate', total=4)
        self.assertContains(self.client.get(url), 'Оформлено 0 из 18')
        data.update(mode='separate', total=18, links=[
            {'policy_number': f'Тест-{i}', 'policy_id': i, 'position': i} for i in range(1, 16)
        ])
        partial = self.client.get(url)
        self.assertContains(partial, 'Оформлено 15 из 18')
        self.assertContains(partial, 'Осталось оформить 3 объекта.')
        self.assertContains(partial, 'Оформить оставшиеся 3')
        self.assertContains(partial, 'Открыть 15 полисов')
        group_url = f'http://127.0.0.1:8901/policies/by-summary/{self.summary.pk}/'
        self.assertContains(partial, f'href="{group_url}"')
        with self.settings(FLOW_HANDOFF_GROUP='Другая группа'):
            for route in ('summary_detail', 'deal_summary'):
                get.reset_mock()
                reader = self.client.get(reverse('summaries:' + route, args=[self.summary.pk]))
                get.assert_called_once()
                self.assertEqual(get.call_args.args[0],
                                 f'http://127.0.0.1:8901/internal/flow/v1/summaries/{self.summary.pk}/links/')
                self.assertContains(reader, f'href="{group_url}"')
                self.assertNotContains(reader, self.start)
        data.update(links=[{'policy_number': 'Тест-78', 'policy_id': 3, 'position': 1, 'in_force': False}],
                    mode='separate', total=2)
        split = self.client.get(url)
        self.assertContains(split, 'Оформить последний объект')
        self.assertContains(split, 'Оформлено 1 из 2')
        self.assertContains(split, 'href="http://127.0.0.1:8901/policies/3/"')
        data['mode'] = 'common'
        common = self.client.get(url)
        self.assertContains(common, 'Общий полис на все объекты')
        self.assertContains(common, 'Полис № Тест-78')
        self.assertContains(common, 'Открыть полис')
        self.assertNotContains(common, self.start)
        data['mode'] = 'separate'
        with self.settings(FLOW_HANDOFF_ENABLED=False):
            disabled = self.client.get(url)
            self.assertContains(disabled, 'href="http://127.0.0.1:8901/policies/3/"')
            self.assertNotContains(disabled, self.start)
        InsuranceSummary.objects.filter(pk=self.summary.pk).update(status='collecting',selected_company=None)
        response = self.client.get(url)
        self.assertContains(response, 'href="http://127.0.0.1:8901/policies/3/"')
        self.assertNotContains(response,self.start)
        get.return_value.status_code=503
        unavailable = self.client.get(url)
        self.assertContains(unavailable,'Не удалось проверить связь')
        self.assertNotContains(unavailable, self.start)


@override_settings(FLOW_HANDOFF_ENABLED=True, FLOW_SEIZED_LINK_ENABLED=True,
                   FLOW_POLIS_BASE_URL='http://127.0.0.1:8901', FLOW_SERVICE_TOKEN='service-test-key')
class PropertyContractTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from insurance_requests.seized import PRESET

        cls.source = InsuranceRequest.objects.create(
            dfa_number='0001-А Изъятое', is_seized_property=True, object_description='Учебный объект', **PRESET,
        )
        cls.summary = InsuranceSummary.objects.create(
            request=cls.source, status='completed_accepted', selected_company='Абсолют', completed_at=timezone.now(),
        )
        InsuranceOffer.objects.create(
            summary=cls.summary, company_name='Абсолют', insurance_year=1,
            insurance_sum=1000, premium_with_franchise_1=100,
        )
        cls.current = reverse('flow_current', args=[cls.summary.pk])

    def setUp(self):
        self.auth = {'HTTP_AUTHORIZATION': 'Bearer service-test-key', 'HTTP_X_FLOW_PROPERTY_CONTRACT': '2'}

    def test_seized_snapshot_and_search_require_version_and_release_flag(self):
        old = dict(self.auth)
        old.pop('HTTP_X_FLOW_PROPERTY_CONTRACT')
        self.assertEqual(self.client.get(self.current, **old).status_code, 409)
        snapshot = self.client.get(self.current, **self.auth).json()['snapshot']
        self.assertEqual((snapshot['schema_version'], snapshot['property_kind'], snapshot['dfa_number']), (2, 'seized', '0001-А'))
        self.assertEqual(snapshot['client_inn'], snapshot['policyholder_inn'])
        ordinary = InsuranceRequest.objects.create(dfa_number=self.source.dfa_number)
        InsuranceSummary.objects.create(request=ordinary, status='completed_accepted', selected_company='Абсолют')
        search = reverse('flow_summary_search')
        response = self.client.get(search, {'summary_ids': self.summary.pk, 'property_kind': 'seized'}, **self.auth)
        self.assertEqual([row['summary_id'] for row in response.json()['results']], [self.summary.pk])
        self.assertEqual(self.client.get(search, {'summary_ids': self.summary.pk}, **self.auth).json()['results'], [])
        with override_settings(FLOW_SEIZED_LINK_ENABLED=False):
            self.assertEqual(self.client.get(self.current, **self.auth).status_code, 409)

    @patch('summaries.services.policy_reservation._registry_status')
    def test_reservation_blocks_edit_until_result_and_live_links_checked(self, registry):
        from django.core.exceptions import ValidationError
        from uuid import uuid4
        from .services import policy_reservation

        registry.return_value = {'property_kind_contract': 2, 'links': []}
        snapshot = self.client.get(self.current, **self.auth).json()['snapshot']
        keys = ('revision', 'property_kind', 'property_kind_version')
        data = {k: snapshot[k] for k in keys}
        operation = uuid4()
        reserve = f'/internal/flow/v1/summaries/{self.summary.pk}/link-operations/{operation}/reserve/'
        self.assertEqual(self.client.post(reserve, data, content_type='application/json').status_code, 401)
        wrong = dict(data, property_kind='ordinary')
        self.assertEqual(self.client.post(reserve, wrong, content_type='application/json', **self.auth).status_code, 409)
        for _ in range(2):
            self.assertEqual(self.client.post(reserve, data, content_type='application/json', **self.auth).status_code, 200)
        self.source.is_seized_property = False
        with self.assertRaisesMessage(ValidationError, 'уточняется результат'):
            self.source.save(update_fields=['is_seized_property'])
        self.assertTrue(policy_reservation.finish(operation, 'committed'))
        registry.return_value['links'] = [{'policy_id': 1}]
        with self.assertRaisesMessage(ValidationError, 'сначала удалите связь'):
            self.source.save(update_fields=['is_seized_property'])
        registry.return_value['links'] = []
        self.source.save(update_fields=['is_seized_property'])
        self.assertEqual(self.source.property_kind_version, 1)
        self.assertEqual(self.client.post(reserve, data, content_type='application/json', **self.auth).status_code, 409)
