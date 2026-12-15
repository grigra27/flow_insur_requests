from datetime import date

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TransactionTestCase

from core.constants import ALLIANCE_LEASING_NAME
from core.templates import EmailTemplateGenerator
from .forms import ParserV2PreviewForm
from .models import InsuranceRequest


class PledgeEmailTests(SimpleTestCase):
    def test_existing_email_is_unchanged_when_pledge_flag_is_off(self):
        request = InsuranceRequest(
            client_name='ООО Пример', dfa_number='ТС-10001', branch='Москва',
            insurance_type='КАСКО', insurance_period='1 год', object_description='Учебный автомобиль',
            request_insurance_sum_from_insurers=True,
        )
        generator = EmailTemplateGenerator()
        data = {**request.to_dict(), 'response_template_v2': True}
        body = generator.generate_email_body(data)
        regular_data = {key: value for key, value in data.items() if key not in {
            'is_pledged_property', 'insured_party', 'request_insurance_sum_from_insurers', 'pledge_owner_name',
        }}
        self.assertEqual(body, generator.generate_email_body(regular_data))
        self.assertIn('предмета лизинга', body)
        self.assertNotIn('Собственник', body)
        self.assertEqual(generator.generate_subject(data), 'заявка ТС-10001 - Москва - Учебный автомобиль - 1 год')

    def test_pledge_email_covers_roles_period_and_standard_conditions(self):
        request = InsuranceRequest(
            client_name='ООО Пример', dfa_number='ТС-10001', branch='Москва',
            insurance_type='страхование спецтехники', insured_party='lessee',
            is_pledged_property=True, request_insurance_sum_from_insurers=True,
            insurance_period='1 год', lease_start_date=date(2026, 12, 14), lease_end_date=date(2029, 12, 14),
            object_description='Учебный экскаватор', has_installment=True, has_autostart=True,
            has_casco_ce=True, has_transportation=True, transportation_departure='Москва',
            transportation_destination='Тверь', transportation_days=2, has_construction_work=True,
            rnpk_request_mode='required', osvr_request_mode='required', franchise_type='both_variants',
            notes='Внутренняя запись, которую нельзя отправлять',
        )
        generator = EmailTemplateGenerator()
        for party, policyholder, request_sum in (
            ('lessee', request.client_name, True),
            ('lessor', ALLIANCE_LEASING_NAME, False),
        ):
            with self.subTest(party=party):
                request.insured_party = party
                request.request_insurance_sum_from_insurers = request_sum
                data = {**request.to_dict(), 'response_template_v2': True}
                body = generator.generate_email_body(data)
                self.assertEqual(
                    generator.generate_subject(data), 'заявка — залог к ТС-10001 — Москва — Учебный экскаватор — 1 год',
                )
                self.assertLess(body.index('добрый день!'), body.index('планирует принять'))
                self.assertLess(body.index('планирует принять'), body.index('Высылаем заявку'))
                self.assertIn('в обеспечение договора лизинга ТС-10001', body)
                self.assertIn(f'Собственник на начало страхования — {request.client_name}.', body)
                self.assertIn(f'Страхователь — {policyholder}.', body)
                self.assertIn(f'Выгодоприобретатель — {ALLIANCE_LEASING_NAME}.', body)
                self.assertEqual('готова принять указанное имущество на страхование' in body, request_sum)
                for phrase in (
                    'максимальный пакет', 'страхование вне дорог общего пользования', 'блок «Доп. риски C/E»',
                    'риски РНПК', 'риски ОСВР', 'Монтаж/демонтаж спецтехники', 'блок «СМР»', 'пункт назначения — Тверь',
                    'рассрочка платежа', 'тариф с франшизой и без франшизы', 'имеется автозапуск',
                    'Необходимый период страхования: 1 год.', 'с 14.12.2026 по 14.12.2029',
                    'территориальные ограничения', 'время московское', 'файл «Ответ страховщика»',
                ):
                    self.assertIn(phrase, body)
                self.assertNotIn('предмета лизинга', body)
                self.assertNotIn('лизинговое имущество', body)
                self.assertNotIn(request.notes, body)

    def test_pledge_preview_rejects_artificial_dfa_markers(self):
        for dfa in ('ТС-10001 залог', 'ТС-10001 Изъятое', ''):
            with self.subTest(dfa=dfa):
                form = ParserV2PreviewForm(data={
                    'draft_id': 'synthetic', 'client_name': 'ООО Пример',
                    'dfa_number': dfa, 'is_pledged_property': 'on',
                })
                self.assertIn('dfa_number', form.errors)


class PledgeMigrationTests(TransactionTestCase):
    def test_existing_dfa_roles_and_email_are_preserved(self):
        previous = [('insurance_requests', '0051_insurancerequest_osvr_request_mode_and_more')]
        added = [('insurance_requests', '0052_pledged_property')]
        executor = MigrationExecutor(connection)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(executor.loader.graph.leaf_nodes()))
        executor.migrate(previous)
        old_model = executor.loader.project_state(previous).apps.get_model('insurance_requests', 'InsuranceRequest')
        saved = [
            old_model.objects.create(
                dfa_number=dfa, client_name='ООО Пример', insured_party='lessor',
                email_body='Сохранённое письмо', insurance_period='1 год',
            )
            for dfa in ('ТС-10001', 'ТС-10001 залог', 'ТС-10001 Изъятое')
        ]
        executor = MigrationExecutor(connection)
        executor.migrate(added)
        model = executor.loader.project_state(added).apps.get_model('insurance_requests', 'InsuranceRequest')
        for old in saved:
            request = model.objects.get(pk=old.pk)
            self.assertFalse(request.is_pledged_property)
            self.assertFalse(request.request_insurance_sum_from_insurers)
            self.assertEqual(request.dfa_number, old.dfa_number)
            self.assertEqual(request.insured_party, old.insured_party)
            self.assertEqual(request.email_body, old.email_body)
