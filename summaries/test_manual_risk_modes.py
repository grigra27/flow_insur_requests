import json
from datetime import datetime
from io import BytesIO

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from core.templates import EmailTemplateGenerator
from insurance_requests.models import InsuranceRequest
from summaries.models import InsuranceSummary, InsurerResponse
from summaries.response_sections import OSVR, OSVR_SINCE, RNPK, requested_risks, shown_sections
from summaries.response_template import META_SHEET, SHEET_TITLE, build_v2
from summaries.services.insurer_response import display_lines, update_from_form
from summaries.services.summary_export_v2 import SummaryExportV2Service

XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
AFTER = timezone.make_aware(datetime(2026, 10, 20, 12, 0))
BEFORE = timezone.make_aware(datetime(2026, 10, 10, 12, 0))


def request_data(**changes):
    data = {
        'insurance_type': 'КАСКО', 'branch': 'Москва', 'created_at': AFTER,
        'rnpk_request_mode': 'auto', 'osvr_request_mode': 'auto',
        'inn': '1234567890', 'insurance_period': '1 год', 'response_deadline': '12:00 01.01.2027',
    }
    data.update(changes)
    return data


def defined_cell(workbook, name):
    sheet, ref = next(iter(workbook.defined_names[name].destinations))
    return workbook[sheet][ref.replace('$', '')]


class ManualRiskRuleTests(SimpleTestCase):
    def test_all_automatic_rules_and_manual_transitions(self):
        for insurance_type, expected in (
            ('КАСКО', False), ('страхование спецтехники', True),
            ('страхование имущества', True), ('другое', False),
        ):
            with self.subTest(insurance_type=insurance_type):
                self.assertEqual(RNPK.is_required(request_data(insurance_type=insurance_type)), expected)

        self.assertTrue(OSVR.is_required(request_data(branch='Краснодар', created_at=AFTER)))
        rollout_start = timezone.make_aware(datetime.combine(OSVR_SINCE, datetime.min.time()))
        self.assertTrue(OSVR.is_required(request_data(branch='Краснодар', created_at=rollout_start)))
        self.assertFalse(OSVR.is_required(request_data(branch='Краснодар', created_at=BEFORE)))
        self.assertFalse(OSVR.is_required(request_data(branch='Москва', created_at=AFTER)))

        for mode in ('required', 'disabled', 'auto'):
            data = request_data(rnpk_request_mode=mode, osvr_request_mode=mode)
            expected = mode == 'required'
            self.assertEqual(requested_risks(data), {'rnpk': expected, 'osvr': expected})

        independent = request_data(rnpk_request_mode='required', osvr_request_mode='disabled', branch='Краснодар')
        self.assertEqual(requested_risks(independent), {'rnpk': True, 'osvr': False})
        independent.update(insurance_type='страхование имущества', rnpk_request_mode='auto')
        self.assertEqual(requested_risks(independent), {'rnpk': True, 'osvr': False})
        independent.update(branch='Москва', rnpk_request_mode='disabled', osvr_request_mode='required')
        self.assertEqual(requested_risks(independent), {'rnpk': False, 'osvr': True})

    def test_historical_krasnodar_can_be_enabled_manually(self):
        data = request_data(branch='Краснодар', created_at=BEFORE)
        self.assertFalse(OSVR.is_required(data))
        data['osvr_request_mode'] = 'required'
        self.assertTrue(OSVR.is_required(data))


class ManualRiskTemplateTests(SimpleTestCase):
    def test_manual_activation_unlocks_fields_and_adds_existing_dropdowns(self):
        request = InsuranceRequest(**request_data(rnpk_request_mode='required', osvr_request_mode='required'))
        workbook = load_workbook(BytesIO(build_v2(request, summary_id=77)))
        for name, choices in (
            ('resp_rnpk_status', 'Будут прописаны в полисе'),
            ('resp_osvr_status', 'Включены с ограничениями'),
        ):
            cell = defined_cell(workbook, name)
            self.assertFalse(cell.protection.locked)
            lists = [dv.formula1 for dv in workbook[SHEET_TITLE].data_validations.dataValidation
                     if str(dv.sqref) == cell.coordinate]
            self.assertEqual(len(lists), 1)
            self.assertIn(choices, lists[0])
        self.assertFalse(defined_cell(workbook, 'resp_osvr_terms').protection.locked)
        self.assertEqual(workbook[META_SHEET]['B2'].value, 77)

    def test_manual_disable_locks_fields_and_removes_dropdowns(self):
        request = InsuranceRequest(**request_data(
            insurance_type='страхование имущества', branch='Краснодар',
            rnpk_request_mode='disabled', osvr_request_mode='disabled',
        ))
        workbook = load_workbook(BytesIO(build_v2(request)))
        validated = {str(dv.sqref) for dv in workbook[SHEET_TITLE].data_validations.dataValidation}
        for name in ('resp_rnpk_status', 'resp_osvr_status', 'resp_osvr_terms'):
            cell = defined_cell(workbook, name)
            self.assertTrue(cell.protection.locked)
            self.assertEqual(cell.value, '—')
            self.assertNotIn(cell.coordinate, validated)


class ManualRiskEmailTests(SimpleTestCase):
    def test_v1_and_v2_follow_same_manual_decisions_without_duplicates(self):
        for response_template_v2 in (False, True):
            with self.subTest(v2=response_template_v2):
                enabled = EmailTemplateGenerator().generate_email_body(request_data(
                    rnpk_request_mode='required', osvr_request_mode='required',
                    response_template_v2=response_template_v2,
                ))
                self.assertEqual(enabled.lower().count('будут ли прописаны в полисе риски рнпк'), 1)
                self.assertEqual(enabled.count('включены ли в расчёт риски ОСВР'), 1)
                if response_template_v2:
                    self.assertIn('блок «Риски РНПК»', enabled)
                    self.assertIn('блок «Риски ОСВР»', enabled)
                else:
                    self.assertIn('Просим указать в ответном письме, будут ли прописаны', enabled)
                    self.assertNotIn('блок «Риски РНПК»', enabled)

                disabled = EmailTemplateGenerator().generate_email_body(request_data(
                    insurance_type='страхование имущества', branch='Краснодар',
                    rnpk_request_mode='disabled', osvr_request_mode='disabled',
                    response_template_v2=response_template_v2,
                ))
                self.assertNotIn('РНПК', disabled)
                self.assertNotIn('ОСВР', disabled)
                self.assertIn('1. Есть ли у вас ограничения', disabled)
                self.assertIn('2. Просим указать наличие рисков', disabled)

    def test_old_external_template_gets_each_enabled_risk_once(self):
        generator = EmailTemplateGenerator()
        generator.template = 'Коллеги!\n${ins_type}\nЗаранее благодарим.'
        body = generator.generate_email_body(request_data(
            rnpk_request_mode='required', osvr_request_mode='required'))
        self.assertEqual(body.count('РНПК'), 1)
        self.assertEqual(body.count('риски ОСВР'), 1)
        self.assertNotIn('${', body)


def filled_template(request, summary, values, company='Согаз'):
    workbook = load_workbook(BytesIO(build_v2(request, summary.pk)))
    sheet = workbook[SHEET_TITLE]
    sheet['B2'], sheet['B3'] = company, 'Российская Федерация'
    for column, value in zip('BDEF', (1_000_000, 50_000, 0, 1)):
        sheet[f'{column}6'] = value
    for name, value in values.items():
        defined_cell(workbook, name).value = value
    output = BytesIO()
    workbook.save(output)
    return SimpleUploadedFile('ответ.xlsx', output.getvalue(), content_type=XLSX)


@override_settings(RESPONSE_TEMPLATE_V2_FOR_ALL=True, RESPONSE_TEMPLATE_V2_SINCE='2026-10-08')
class ManualRiskResponseFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user('manual-risk-staff', password='p')
        cls.staff.groups.add(Group.objects.get_or_create(name='Пользователи')[0])
        cls.request_obj = InsuranceRequest.objects.create(
            client_name='ООО Тест', inn='1234567890', dfa_number='ДФА-77', branch='Москва',
            object_description='Тестовый объект', insurance_type='КАСКО', rnpk_request_mode='required', osvr_request_mode='required',
        )
        cls.summary = InsuranceSummary.objects.create(request=cls.request_obj, status='collecting')

    def upload(self, upload):
        self.client.force_login(self.staff)
        response = self.client.post(
            reverse('summaries:upload_multiple_company_responses', args=[self.summary.pk]),
            {'excel_files': [upload]},
        )
        return json.loads(response.content)['results'][0]

    def test_upload_manual_edit_export_and_history_after_disable(self):
        result = self.upload(filled_template(self.request_obj, self.summary, {
            'resp_inspection_status': 'Осмотр не требуется',
            'resp_rnpk_status': 'Будут прописаны в полисе',
            'resp_osvr_status': 'Включены с ограничениями',
            'resp_osvr_terms': 'Лимит 10 млн ₽',
        }))
        self.assertTrue(result['success'], result)
        saved = InsurerResponse.objects.get(summary=self.summary, company_name='Согаз')
        self.assertEqual((saved.rnpk_status, saved.osvr_status), ('included', 'limited'))
        lines = display_lines(self.summary, ['Согаз'])['Согаз']['lines']
        self.assertIn('Будут прописаны в полисе', [line['text'] for line in lines])
        self.assertIn('Включены с ограничениями · Лимит 10 млн ₽', [line['text'] for line in lines])

        worksheet = load_workbook(BytesIO(
            SummaryExportV2Service().generate(self.summary, True).getvalue()))['Свод']
        titles = [worksheet.cell(9, column).value for column in range(1, worksheet.max_column + 1)]
        self.assertIn('Риски РНПК', titles)
        self.assertIn('ОСВР', titles)

        update_from_form(self.summary, 'Согаз', {'rnpk_status': 'Не будут прописаны в полисе'}, user=self.staff)
        saved.refresh_from_db()
        self.assertEqual(saved.rnpk_status, 'not_included')
        self.request_obj.rnpk_request_mode = 'disabled'
        self.request_obj.osvr_request_mode = 'disabled'
        self.request_obj.save()
        saved.refresh_from_db()
        self.assertEqual(saved.osvr_status, 'limited')
        self.assertEqual(saved.rnpk_status, 'not_included')
        self.assertIn(RNPK, shown_sections(self.request_obj, [saved]))
        self.assertIn(OSVR, shown_sections(self.request_obj, [saved]))

    def test_manual_answers_are_saved_for_request_outside_strict_v2_window(self):
        InsuranceRequest.objects.filter(pk=self.request_obj.pk).update(
            created_at=timezone.make_aware(datetime(2026, 10, 1, 12, 0)),
        )
        self.request_obj.refresh_from_db()
        result = self.upload(filled_template(self.request_obj, self.summary, {
            'resp_inspection_status': 'Осмотр не требуется',
            'resp_rnpk_status': 'Будут прописаны в полисе',
            'resp_osvr_status': 'Включены',
        }))
        self.assertTrue(result['success'], result)
        saved = InsurerResponse.objects.get(summary=self.summary, company_name='Согаз')
        self.assertEqual((saved.rnpk_status, saved.osvr_status), ('included', 'included'))

    def test_old_template_without_newly_required_answers_is_rejected(self):
        self.request_obj.rnpk_request_mode = 'auto'
        self.request_obj.osvr_request_mode = 'auto'
        self.request_obj.save()
        old_upload = filled_template(self.request_obj, self.summary, {
            'resp_inspection_status': 'Осмотр не требуется'})
        self.request_obj.rnpk_request_mode = 'required'
        self.request_obj.osvr_request_mode = 'required'
        self.request_obj.save()
        result = self.upload(old_upload)
        self.assertFalse(result['success'])
        self.assertIn('Запросите', result['error_message'])
        self.assertFalse(InsurerResponse.objects.filter(summary=self.summary).exists())

    def test_newly_enabled_missing_answer_is_visible_in_summary(self):
        from decimal import Decimal
        from summaries.models import InsuranceOffer

        InsuranceOffer.objects.create(
            summary=self.summary, company_name='Согаз', insurance_year=1,
            insurance_sum=Decimal('1000000'), franchise_1=Decimal('0'),
            premium_with_franchise_1=Decimal('50000'),
        )
        lines = display_lines(self.summary, ['Согаз'])['Согаз']['lines']
        for title in ('Риски РНПК', 'ОСВР'):
            line = next(line for line in lines if line['label'] == title)
            self.assertTrue(line['missing'])
            self.assertEqual(line['text'], 'нет данных')
