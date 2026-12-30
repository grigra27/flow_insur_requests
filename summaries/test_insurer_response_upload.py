"""Шаблон ответа V2, этап 2: загрузка ответа с дополнительными блоками.

docs/improvement_plans/insurer_response_v2.md, §6 и §8. Контур V2 (строгие проверки блоков) —
у суперпользователя, пока RESPONSE_TEMPLATE_V2_FOR_ALL выключен; сотрудники загружают как раньше.
"""
import json
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from openpyxl import load_workbook

from insurance_requests.models import InsuranceRequest
from summaries.exceptions import MissingDataError
from summaries.models import InsuranceCompany, InsuranceOffer, InsuranceSummary, InsurerResponse
from summaries.response_template import SHEET_TITLE, V1_TEMPLATE_PATH, build_v2
from summaries.services import company_statuses
from summaries.services.excel_services import ExcelResponseProcessor, ResponseTargetMismatch

XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def _fill(workbook, company='Согаз', territory='Российская Федерация', blocks=None, years=1,
          inspection='Требуется осмотр'):
    """Заполнить файл ответа как страховщик. Блок «Осмотр» нужен во всех ответах V2 — заполняется по
    умолчанию (inspection=None — оставить пустым)."""
    blocks = dict(blocks or {})
    if inspection is not None and 'resp_inspection_status' in workbook.defined_names:
        blocks.setdefault('resp_inspection_status', inspection)
    ws = workbook[SHEET_TITLE] if SHEET_TITLE in workbook.sheetnames else workbook.active
    ws['B2'], ws['B3'] = company, territory
    for offset in range(years):
        row = 6 + offset
        for col, value in zip('BDEF', (2_000_000 - offset * 100_000, 80_000, 0, 1)):
            ws[f'{col}{row}'] = value
    for name, value in blocks.items():
        sheet, ref = next(iter(workbook.defined_names[name].destinations))
        workbook[sheet][ref.replace('$', '')] = value
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _upload(content, name='ответ.xlsx'):
    return SimpleUploadedFile(name, content, content_type=XLSX)


class InsurerResponseUploadBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        for order, name in enumerate(['Согаз', 'ВСК'], start=1):
            InsuranceCompany.objects.get_or_create(
                name=name, defaults={'display_name': name, 'sort_order': order, 'is_active': True})
        cls.superuser = User.objects.create_superuser('root', password='p')
        cls.staff = User.objects.create_user('staff', password='p')
        users = Group.objects.get_or_create(name='Пользователи')[0]
        admins = Group.objects.get_or_create(name='Администраторы')[0]
        cls.staff.groups.add(users)
        cls.superuser.groups.add(admins)
        # Имущество с перевозкой (по мотивам ОБ-20702-ЛО-КР): нужны оба блока
        cls.property_request = InsuranceRequest.objects.create(
            client_name='ООО Тест', inn='1234567890', dfa_number='ОБ-20702-ЛО-КР', object_description='GIANFRANCO',
            insurance_type='страхование имущества', has_transportation=True,
            transportation_departure='Москва', transportation_destination='Армавир', transportation_days=3,
        )
        cls.property_summary = InsuranceSummary.objects.create(request=cls.property_request, status='collecting')
        cls.casco_request = InsuranceRequest.objects.create(
            client_name='ООО Тест', inn='1234567890', dfa_number='ТС-20848-ЛА-КЗ', object_description='Mercedes',
            insurance_type='КАСКО',
        )
        cls.casco_summary = InsuranceSummary.objects.create(request=cls.casco_request, status='collecting')

    def _v2(self, summary, blocks=None, generic=False, **kwargs):  # kwargs → _fill (в т. ч. inspection)
        data = build_v2(None if generic else summary.request, None if generic else summary.pk)
        return _fill(load_workbook(BytesIO(data)), blocks=blocks, **kwargs)

    def _v1(self, **kwargs):
        return _fill(load_workbook(V1_TEMPLATE_PATH), **kwargs)

    def _process(self, content, summary, user):
        return ExcelResponseProcessor().process_excel_file(_upload(content), summary, user=user)


class StrictContourTests(InsurerResponseUploadBase):
    """Контур V2 — суперпользователь."""

    FULL_BLOCKS = {'resp_inspection_status': 'Требуется осмотр, возможен осмотр по фотографиям',
                   'resp_rnpk_status': 'Будут прописаны в полисе',
                   'resp_transport_cost': 5330, 'resp_transport_terms': 'на время перевозки'}

    def test_filled_v2_file_saves_offers_and_response(self):
        content = self._v2(self.property_summary, self.FULL_BLOCKS, years=2)
        result = self._process(content, self.property_summary, self.superuser)

        self.assertEqual(result['years'], [1, 2])
        self.assertEqual(result['template_version'], 2)
        self.assertEqual(result['response_warnings'], [])
        response = InsurerResponse.objects.get(summary=self.property_summary, company_name='Согаз')
        self.assertEqual(response.template_version, InsurerResponse.TEMPLATE_V2)
        self.assertEqual(response.rnpk_status, 'included')
        self.assertEqual(response.inspection_status, 'photo')
        self.assertEqual(response.transport_cost, Decimal('5330.00'))
        self.assertEqual(response.transport_terms, 'на время перевозки')
        self.assertEqual(response.created_by, self.superuser)
        self.assertTrue(response.source_file.name.startswith('responses/'))

    def test_empty_required_block_rejects_file(self):
        content = self._v2(self.property_summary, {'resp_transport_cost': 5330})
        with self.assertRaises(MissingDataError) as ctx:
            self._process(content, self.property_summary, self.superuser)
        self.assertIn('не заполнен блок «Риски РНПК». Запросите', str(ctx.exception))
        self.assertIn('Ответ СК «Согаз» не загружен', str(ctx.exception))
        self.assertFalse(InsuranceOffer.objects.filter(summary=self.property_summary).exists())
        self.assertFalse(InsurerResponse.objects.exists())

    def test_dash_in_money_counts_as_empty(self):
        content = self._v2(self.property_summary, {'resp_rnpk_status': 'Не будут прописаны в полисе', 'resp_transport_cost': '—'})
        with self.assertRaises(MissingDataError) as ctx:
            self._process(content, self.property_summary, self.superuser)
        self.assertIn('«Перевозка (транспортировка) предмета лизинга»', str(ctx.exception))

    def test_invalid_choice_and_money_are_rejected(self):
        for blocks, expected in (
            ({'resp_rnpk_status': 'Требуется согласование', 'resp_transport_cost': 100},
             'ожидается одно из: Будут прописаны в полисе, Не будут прописаны в полисе'),
            ({'resp_rnpk_status': 'Будут прописаны в полисе', 'resp_transport_cost': 'дорого'}, 'ожидается сумма в рублях'),
        ):
            with self.subTest(blocks=blocks), self.assertRaises(MissingDataError) as ctx:
                self._process(self._v2(self.property_summary, blocks), self.property_summary, self.superuser)
            self.assertIn(expected, str(ctx.exception))

    def test_hand_written_values_are_normalised(self):
        content = self._v2(self.property_summary,
                           {'resp_rnpk_status': ' риски РНПК не будут прописаны в полисе. ',
                            'resp_transport_cost': '5 330 руб.'})
        self._process(content, self.property_summary, self.superuser)
        response = InsurerResponse.objects.get(summary=self.property_summary)
        self.assertEqual(response.rnpk_status, 'not_included')
        self.assertEqual(response.transport_cost, Decimal('5330.00'))

    def test_old_template_rejected_when_blocks_required(self):
        with self.assertRaises(MissingDataError) as ctx:
            self._process(self._v1(), self.property_summary, self.superuser)
        message = str(ctx.exception)
        self.assertIn('файл в старом шаблоне ответа', message)
        self.assertIn('обязательны блоки «Осмотр предмета лизинга», «Риски РНПК», '
                      '«Перевозка (транспортировка) предмета лизинга»', message)

    def test_old_template_rejected_even_for_casco_inspection_always_required(self):
        with self.assertRaises(MissingDataError) as ctx:
            self._process(self._v1(), self.casco_summary, self.superuser)
        self.assertIn('обязателен блок «Осмотр предмета лизинга»', str(ctx.exception))

    def test_empty_inspection_rejected(self):
        content = self._v2(self.casco_summary, inspection=None)
        with self.assertRaises(MissingDataError) as ctx:
            self._process(content, self.casco_summary, self.superuser)
        self.assertIn('не заполнен блок «Осмотр предмета лизинга»', str(ctx.exception))

    def test_inspection_values_and_aliases(self):
        for text, code in (('Осмотр не требуется', 'not_required'), ('требуется', 'required'),
                           ('по фото', 'photo'), ('Требуется осмотр (возможен через выезд эксперта)', 'expert'),
                           ('Требуется осмотр (возможен любой вариант)', 'any')):
            with self.subTest(text=text):
                InsuranceOffer.objects.filter(summary=self.casco_summary).delete()
                self._process(self._v2(self.casco_summary, inspection=text), self.casco_summary, self.superuser)
                self.assertEqual(InsurerResponse.objects.get(summary=self.casco_summary).inspection_status, code)

    def test_generic_template_checked_against_request(self):
        # Общий шаблон: КАСКО — заполненный РНПК не сохраняется (блок по заявке не нужен)
        content = self._v2(self.casco_summary, {'resp_rnpk_status': 'Будут прописаны в полисе'}, generic=True)
        self._process(content, self.casco_summary, self.superuser)
        saved = InsurerResponse.objects.get(summary=self.casco_summary)
        self.assertEqual((saved.rnpk_status, saved.inspection_status), ('', 'required'))
        # Общий шаблон для имущества с перевозкой — пустые блоки отклоняются, как в персональном
        with self.assertRaises(MissingDataError):
            self._process(self._v2(self.property_summary, generic=True), self.property_summary, self.superuser)

    def test_wrong_target_blocks_import_for_staff_and_admin(self):
        # Оба идентификатора сверяются независимо, даже если один из них совпал.
        for source, summary_id, expected in (
            (self.property_request, None, f'для заявки №{self.property_request.pk}'),
            (self.property_request, self.casco_summary.pk, f'для заявки №{self.property_request.pk}'),
            (self.casco_request, self.property_summary.pk, f'для свода №{self.property_summary.pk}'),
        ):
            content = _fill(load_workbook(BytesIO(build_v2(source, summary_id))))
            for user in (self.staff, self.superuser):
                with self.subTest(expected=expected, user=user):
                    with self.assertRaises(ResponseTargetMismatch) as ctx:
                        self._process(content, self.casco_summary, user)
                    self.assertIn(expected, str(ctx.exception))
                    self.assertFalse(InsuranceOffer.objects.exists())
                    self.assertFalse(InsurerResponse.objects.exists())

    def test_early_summary_template_checked_by_summary(self):
        # Шаблон со свода до появления номера заявки в _meta.
        wb = load_workbook(BytesIO(build_v2(self.casco_request, 999)))
        wb['_meta']['A3'] = wb['_meta']['B3'] = None
        content = _fill(wb)
        with self.assertRaisesRegex(ResponseTargetMismatch, 'для свода №999'):
            self._process(content, self.casco_summary, self.superuser)
        wb = load_workbook(BytesIO(content))
        wb['_meta']['B2'] = str(self.casco_summary.pk)
        self.assertTrue(self._process(_fill(wb), self.casco_summary, self.superuser)['success'])

    def test_unreadable_target_is_rejected_without_echoing_input(self):
        wb = load_workbook(BytesIO(build_v2(self.casco_request)))
        wb['_meta']['B3'] = 'поврежденный номер'
        with self.assertRaises(ResponseTargetMismatch) as ctx:
            self._process(_fill(wb), self.casco_summary, self.staff)
        self.assertNotIn('поврежденный номер', str(ctx.exception))
        self.assertFalse(InsuranceOffer.objects.exists())

    def test_own_request_template_has_no_warning(self):
        content = _fill(load_workbook(BytesIO(build_v2(self.casco_request))))
        self.assertEqual(self._process(content, self.casco_summary, self.superuser)['response_warnings'], [])

    @override_settings(RESPONSE_TEMPLATE_V2_FOR_ALL=True)
    def test_flag_turns_strict_checks_on_for_staff(self):
        with self.assertRaises(MissingDataError):
            self._process(self._v1(), self.property_summary, self.staff)


class StaffContourTests(InsurerResponseUploadBase):
    """Контур V1 — прежние правила заполнения дополнительных блоков."""

    def test_old_template_works_as_before_without_block_values(self):
        result = self._process(self._v1(), self.property_summary, self.staff)
        self.assertEqual(result['offers_created'], 1)
        response = InsurerResponse.objects.get(summary=self.property_summary)  # территория, примечание, файл
        self.assertEqual(response.template_version, InsurerResponse.TEMPLATE_V1)
        self.assertFalse(InsurerResponse.objects.exclude(inspection_status='', rnpk_status='', ce_risks_status='', transport_cost__isnull=True).exists())

    def test_v2_file_with_empty_blocks_is_accepted(self):
        result = self._process(self._v2(self.property_summary), self.property_summary, self.staff)
        self.assertEqual(result['offers_created'], 1)
        response = InsurerResponse.objects.get(summary=self.property_summary)
        self.assertEqual((response.rnpk_status, response.transport_cost), ('', None))

    def test_v2_file_values_saved_silently_and_invalid_skipped(self):
        content = self._v2(self.property_summary,
                           {'resp_rnpk_status': 'Включены в полис', 'resp_transport_cost': 'дорого'})  # прежняя подпись
        self._process(content, self.property_summary, self.staff)
        response = InsurerResponse.objects.get(summary=self.property_summary)
        self.assertEqual(response.rnpk_status, 'included')
        self.assertIsNone(response.transport_cost)


class InsurerResponseSyncTests(InsurerResponseUploadBase):
    def test_response_removed_with_last_offer_only(self):
        content = self._v2(self.property_summary, StrictContourTests.FULL_BLOCKS, years=2)
        self._process(content, self.property_summary, self.superuser)
        offers = InsuranceOffer.objects.filter(summary=self.property_summary, company_name='Согаз').order_by('insurance_year')
        offers.first().delete()
        self.assertTrue(InsurerResponse.objects.filter(summary=self.property_summary).exists())
        offers.last().delete()
        self.assertFalse(InsurerResponse.objects.filter(summary=self.property_summary).exists())


@override_settings(RESPONSE_TEMPLATE_V2_FOR_ALL=True)
class BatchResponseTargetTests(InsurerResponseUploadBase):
    def setUp(self):
        self.client.force_login(self.staff)
        batch = uuid4()
        self.first, self.second = [
            InsuranceRequest.objects.create(
                client_name='Тест', inn='0000000004', dfa_number='Тест 4', insurance_type='КАСКО',
                source_batch_id=batch, item_no=n, item_count=2, brand='DemoCar', model=f'M4{n}',
            )
            for n in (1, 2)
        ]
        self.target = InsuranceSummary.objects.create(request=self.second, status='collecting')
        company_statuses.init_for_summary(self.target)
        self.company = InsuranceCompany.objects.get(name='Согаз')
        company_statuses.set_status(self.target, self.company.pk, 'requested', user=self.staff)
        self.wrong = _fill(load_workbook(BytesIO(build_v2(self.first))), years=2)
        self.correct = _fill(load_workbook(BytesIO(build_v2(self.second))), years=2)

    def bulk(self, *files):
        response = self.client.post(
            reverse('summaries:upload_multiple_company_responses', args=[self.target.pk]),
            {'excel_files': [_upload(data, f'ответ-{n}.xlsx') for n, data in enumerate(files)]},
        )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_sibling_refused_before_writes_in_both_forms_then_correct_file_succeeds(self):
        with patch('summaries.services.insurer_response.attach_source_file') as attach:
            single = self.client.post(
                reverse('summaries:upload_company_response', args=[self.target.pk]),
                {'excel_file': _upload(self.wrong)},
            )
            self.assertEqual(single.status_code, 400)
            self.assertEqual(single.json()['error_type'], 'response_target_mismatch')
            rejected = self.bulk(self.wrong)['results'][0]
            self.assertFalse(rejected['success'])
            self.assertEqual(rejected['error_type'], 'response_target_mismatch')
            self.assertEqual(single.json()['error'], rejected['error_message'])
            self.assertIn('объект 1 из 2 (DemoCar M41)', rejected['error_message'])
            self.assertIn('объект 2 из 2 (DemoCar M42)', rejected['error_message'])
            attach.assert_not_called()
        self.assertFalse(InsuranceOffer.objects.exists())
        self.assertFalse(InsurerResponse.objects.exists())
        self.assertEqual(self.target.company_statuses.get(company=self.company).status, 'requested')
        self.assertEqual(self.bulk(self.correct)['successful_files'], 1)
        self.assertEqual(self.target.offers.count(), 2)
        self.assertEqual(self.target.company_statuses.get(company=self.company).status, 'offered')

    def test_mixed_batch_only_saves_right_file_and_preserves_duplicate_protection(self):
        # Сначала правильный файл. Ошибка чужой позиции приоритетнее проверки дублей.
        result = self.bulk(self.correct, self.wrong, self.correct)
        self.assertEqual((result['successful_files'], result['failed_files']), (1, 2))
        saved, wrong, duplicate = result['results']
        self.assertTrue(saved['success'])
        self.assertEqual(wrong['error_type'], 'response_target_mismatch')
        self.assertEqual(duplicate['error_type'], 'duplicate_offer')
        self.assertEqual(self.target.offers.count(), 2)
        with self.target.insurer_responses.get().source_file.open('rb') as stored:
            self.assertEqual(stored.read(), self.correct)


class UploadEndpointsTests(InsurerResponseUploadBase):
    def _post(self, user, content):
        self.client.force_login(user)
        response = self.client.post(
            reverse('summaries:upload_multiple_company_responses', args=[self.property_summary.pk]),
            {'excel_files': [_upload(content)]},
        )
        return json.loads(response.content)['results'][0]

    def test_bulk_upload_rejects_for_superuser_and_accepts_for_staff(self):
        rejected = self._post(self.superuser, self._v1())
        self.assertFalse(rejected['success'])
        self.assertIn('файл в старом шаблоне ответа', rejected['error_message'])

        accepted = self._post(self.staff, self._v1())
        self.assertTrue(accepted['success'])
        self.assertEqual(accepted['template_version'], 1)

    def test_bulk_upload_v2_success_reports_version(self):
        result = self._post(self.superuser, self._v2(self.property_summary, StrictContourTests.FULL_BLOCKS))
        self.assertTrue(result['success'], result)
        self.assertEqual(result['template_version'], 2)
        self.assertEqual(result['response_warnings'], [])

    @override_settings(RESPONSE_TEMPLATE_V2_FOR_ALL=True)
    def test_pledged_request_without_cost_accepts_distinct_offers_and_exports_both_summaries(self):
        summary = self.casco_summary
        request = summary.request
        request.is_pledged_property = True
        request.request_insurance_sum_from_insurers = True
        request.insurance_period = '1 год'
        request.source_object_count = 3
        request.save()
        self.assertIsNone(request.acquisition_cost_value)
        self.client.force_login(self.superuser)
        response_template = self.client.get(reverse('insurance_requests:download_response_template', args=[request.pk]))
        self.assertEqual(response_template.status_code, 200)
        workbook = load_workbook(BytesIO(response_template.content))
        self.assertIn('страховые суммы и премии за все 3 ед.', workbook[SHEET_TITLE]['A12'].value)
        uploaded = self.client.post(
            reverse('summaries:upload_multiple_company_responses', args=[summary.pk]),
            {'excel_files': [_upload(_fill(workbook))]},
        ).json()['results'][0]
        self.assertTrue(uploaded['success'], uploaded)

        manual_url = reverse('summaries:add_offer', args=[summary.pk])
        self.assertContains(self.client.get(manual_url), 'за все 3 ед.')
        manual_data = {
            'company_name': 'ВСК', 'insurance_year': 1, 'insurance_sum': '1750000',
            'franchise_1': '0', 'premium_with_franchise_1': '87500', 'payments_per_year_variant_1': 1,
            'coverage_territory': 'Российская Федерация', 'inspection_status': 'required',
        }
        entered = self.client.post(manual_url, manual_data)
        self.assertEqual(entered.status_code, 302, getattr(entered, 'context_data', None))
        self.assertEqual(summary.offers.count(), 2)
        self.assertEqual(summary.offers.get(company_name='Согаз').insurance_sum, Decimal('2000000'))
        self.assertEqual(summary.offers.get(company_name='ВСК').insurance_sum, Decimal('1750000'))
        self.assertEqual(self.client.post(manual_url, manual_data).status_code, 200)
        self.assertEqual(summary.offers.count(), 2)

        for view_name, args in (
            ('summary_list', []), ('summary_detail', [summary.pk]),
        ):
            listing = self.client.get(reverse(f'summaries:{view_name}', args=args))
            self.assertContains(listing, 'Залог к ДФА')
            self.assertContains(listing, 'bi-shield-lock')
        for version in ('client', 'full'):
            with self.subTest(version=version):
                result = self.client.get(reverse('summaries:generate_summary_file_v2', args=[summary.pk, version]))
                self.assertEqual(result.status_code, 200)
                self.assertIn('_zalog_', result['Content-Disposition'])
                book = load_workbook(BytesIO(result.content), data_only=True)
                sheet = book['Свод']
                self.assertIn('Залог к ДФА', sheet['B4'].value)
                self.assertEqual(sheet['B4'].fill.fgColor.rgb, '00FFF2DC')
                self.assertIn('Страховые суммы и премии за все 3 ед.', sheet['B5'].value)
                sums_and_rates = {row[3]: row[5] for row in sheet.iter_rows(min_row=11, values_only=True) if row[3]}
                self.assertEqual(set(sums_and_rates), {1750000, 2000000})
                self.assertAlmostEqual(sums_and_rates[1750000], 0.05)
                self.assertAlmostEqual(sums_and_rates[2000000], 0.04)
                if version == 'full':
                    tech = book['Параметры запроса']
                    labels = {row[0].value for row in tech.rows}
                    self.assertTrue({'Залог к ДФА', 'Участники страхования', 'Объект страхования'} <= labels)
                    self.assertNotIn('Предмет лизинга', labels)
