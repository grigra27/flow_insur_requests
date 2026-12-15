"""Сценарий «Изъятое имущество» (analytics_redesign_2026_09, задача 6.8)."""
import shutil
import tempfile
import json
from io import BytesIO, StringIO

from openpyxl import load_workbook
from pypdf import PdfReader

from django.contrib.auth.models import Group, User
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.core.management import call_command
from django.urls import reverse

from core.templates import EmailTemplateGenerator
from summaries.models import InsuranceOffer, InsuranceSummary, InsurerResponse
from .models import InsuranceRequest
from .parsers.excel_v2.parser import ParserV2Result
from .seized import PRESET, apply_seized_preset, is_seized_filename, seized_dfa_number
from . import test_parser_v2

xlsx_upload = test_parser_v2.ParserV2UploadTests._xlsx_upload  # импорт класса запустил бы его тесты повторно


class SeizedPresetTests(SimpleTestCase):
    def test_filename_marker(self):
        self.assertTrue(is_seized_filename('Заявка 20555-ЛТ-СТ ИЗЪЯТОЕ.xlsx'))
        self.assertTrue(is_seized_filename('изъятие экскаватор.xlsx'))
        self.assertFalse(is_seized_filename('Заявка ТС 20842.xlsx'))
        self.assertFalse(is_seized_filename(None))

    def test_dfa_suffix_added_once(self):
        self.assertEqual(seized_dfa_number('ТС-20555-ЛТ-СТ'), 'ТС-20555-ЛТ-СТ Изъятое')
        self.assertEqual(seized_dfa_number('ТС-20555 изъятое'), 'ТС-20555 изъятое')
        self.assertEqual(seized_dfa_number(''), 'Изъятое')

    def test_preset_replaces_lessee_data(self):
        result = ParserV2Result(data={
            'client_name': 'ООО Ромашка', 'inn': '1234567890', 'insured_party': 'lessee',
            'insurance_type': 'страхование спецтехники', 'insurance_period': 'на весь срок лизинга',
            'manager_name': 'Иванов Иван', 'dfa_number': 'ТС-20555-ЛТ-СТ',
            'legal_address': 'г. Казань', 'postal_address': 'г. Казань', 'business_activity': 'стройка',
            'birth_date': '1961-02-20', 'insurance_territory': '', 'guard_conditions': 'без ограничений',
        }, warnings=[])

        apply_seized_preset(result)

        self.assertEqual(result.data['client_name'], 'ЗАО "Альянс-Лизинг"')
        self.assertEqual(result.data['inn'], '7825496985')
        self.assertEqual(result.data['insured_party'], 'lessor')
        self.assertEqual(result.data['insurance_type'], 'страхование имущества')
        self.assertEqual(result.data['insurance_period'], '1 год')
        self.assertEqual(result.data['manager_name'], 'Овдина Е.М.')
        self.assertEqual(result.data['dfa_number'], 'ТС-20555-ЛТ-СТ')
        self.assertTrue(result.data['is_seized_property'])
        for field in ('legal_address', 'postal_address', 'business_activity', 'birth_date', 'guard_conditions'):
            self.assertEqual(result.data[field], '')
        self.assertEqual(result.warnings[-1]['field'], 'seized')


class SeizedApplicationPdfTests(SimpleTestCase):
    """PDF изъятого: без «Охраны и хранения» прежнего клиента (отзыв сотрудника 2026-10-01)."""

    def tiles(self, dfa_number, *, seized=False):
        from .application_export import _risk_items
        from .models import InsuranceRequest

        request = InsuranceRequest(
            dfa_number=dfa_number, insurance_type='страхование имущества', is_seized_property=seized,
            guard_conditions='без ограничений', usage_purposes='не эксплуатируется',
        )
        return {item['label']: item['value'] for item in _risk_items(request)}

    def test_seized_request_hides_guard_conditions(self):
        tiles = self.tiles('ТС-20371-ЛТ-КР', seized=True)
        self.assertNotIn('Охрана и хранение', tiles)
        self.assertEqual(tiles['Цели использования'], 'не эксплуатируется')

    def test_regular_request_keeps_guard_conditions(self):
        self.assertEqual(self.tiles('ТС-20371-ЛТ-КР Изъятое')['Охрана и хранение'], 'без ограничений')


class SeizedUploadTests(TestCase):
    def setUp(self):
        self.media_root = tempfile.mkdtemp()
        self.settings_override = override_settings(MEDIA_ROOT=self.media_root)
        self.settings_override.enable()
        user = User.objects.create_user(username='seized_user', password='pwd')
        user.groups.add(Group.objects.get_or_create(name='Пользователи')[0])
        self.client.login(username='seized_user', password='pwd')

    def tearDown(self):
        self.settings_override.disable()
        shutil.rmtree(self.media_root, ignore_errors=True)

    def _upload(self, filename, **extra):
        return self.client.post(
            reverse('insurance_requests:upload_excel'),
            {'excel_file': xlsx_upload(self, filename), **extra},
        )

    def _submit(self, preview, **fields):
        post_data = test_parser_v2.ParserV2UploadTests._post_data_from_preview(self, preview)
        post_data.update(fields)
        return self.client.post(reverse('insurance_requests:upload_excel'), post_data)

    def test_checkbox_applies_preset_and_saves_flag(self):
        response = self._upload('заявка 20213-ЛТ-КЗ изъятое.xlsx', seized_mode='on')

        initial = response.context['form'].initial
        self.assertEqual(initial['client_name'], 'ЗАО "Альянс-Лизинг"')
        self.assertEqual(initial['insured_party'], 'lessor')
        self.assertEqual(initial['manager_name'], 'Овдина Е.М.')
        self.assertTrue(initial['is_seized_property'])
        self.assertNotIn('Изъятое', initial['dfa_number'])
        self.assertEqual(self._submit(response, insurance_territory='Учебный склад').status_code, 302)
        request = InsuranceRequest.objects.get()
        self.assertTrue(request.is_seized_property)
        self.assertEqual(request.dfa_number, initial['dfa_number'])
        self.assertEqual(request.insurance_territory, 'Учебный склад')

    def test_seized_filename_offers_mode_without_applying(self):
        response = self._upload('заявка 20213-ЛТ-КЗ изъятое.xlsx')
        self.assertEqual(response.context['form'].initial['client_name'], 'ООО Ромашка')
        self.assertFalse(response.context['form']['is_seized_property'].value())
        self.assertContains(response, 'Возможно, это изъятое имущество')
        self.assertContains(response, 'id="rf-create-request" disabled')
        refused = self._submit(response, original_filename='обычная.xlsx')
        self.assertEqual(refused.status_code, 200)
        self.assertFalse(InsuranceRequest.objects.exists())
        chosen = self._submit(response, seized_decision='ordinary')
        self.assertContains(chosen, 'Подтверждено оформление без режима изъятого имущества')
        self.assertFalse(InsuranceRequest.objects.exists())
        self.assertEqual(self.client.post(reverse('insurance_requests:upload_excel'), chosen.context['form'].data).status_code, 302)
        request = InsuranceRequest.objects.get()
        self.assertFalse(request.is_seized_property)
        self.assertFalse(request.is_pledged_property)

    def test_regular_filename_allows_explicit_preview_switch_without_javascript(self):
        response = self._upload('заявка 20213-ЛТ-КЗ.xlsx')
        self.assertNotContains(response, 'Возможно, это изъятое имущество')
        self.assertContains(response, 'name="is_seized_property"')
        saved = self._submit(response, is_seized_property='on', dfa_number='ТС-20213-ЛТ-КЗ Изъятое',
                             legal_address='Ненужный старый адрес', guard_conditions='Старая охрана')
        self.assertEqual(saved.status_code, 302)
        request = InsuranceRequest.objects.get()
        self.assertTrue(request.is_seized_property)
        self.assertEqual(request.client_name, 'ЗАО "Альянс-Лизинг"')
        self.assertEqual(request.inn, '7825496985')
        self.assertEqual(request.insured_party, 'lessor')
        self.assertEqual(request.insurance_type, 'страхование имущества')
        self.assertEqual(request.insurance_period, '1 год')
        self.assertEqual(request.manager_name, 'Овдина Е.М.')
        self.assertEqual(request.dfa_number, 'ТС-20213-ЛТ-КЗ')
        self.assertFalse(request.legal_address)
        self.assertFalse(request.guard_conditions)

    def test_batch_shares_flag_and_retains_form_values_after_an_error(self):
        upload = test_parser_v2.ParserV2UploadTests._xlsx_upload_with_multiple_objects(self, filename='Учебная партия изъятое.xlsx')
        response = self.client.post(reverse('insurance_requests:upload_excel'), {'excel_file': upload})
        chosen = self._submit(response, seized_decision='seized')
        fields = chosen.context['form'].data.copy()
        fields.update(manager_name='Уточнённый менеджер', dfa_number='ТС-20213-ЛТ-КЗ', insurance_territory='Учебный склад')
        url = reverse('insurance_requests:upload_excel')
        invalid = self.client.post(url, {**fields.dict(), 'is_pledged_property': 'on'})
        self.assertContains(invalid, 'Выберите только один вид имущества')
        self.assertTrue(invalid.context['form']['is_seized_property'].value())
        self.assertEqual(invalid.context['form']['manager_name'].value(), fields['manager_name'])
        self.assertFalse(InsuranceRequest.objects.exists())

        self.assertEqual(self.client.post(url, fields).status_code, 302)
        requests = list(InsuranceRequest.objects.order_by('item_no'))
        self.assertEqual(len(requests), 3)
        self.assertEqual(len({request.source_batch_id for request in requests}), 1)
        for request in requests:
            self.assertTrue(request.is_seized_property)
            self.assertEqual(request.manager_name, fields['manager_name'])
            self.assertEqual(request.dfa_number, fields['dfa_number'])

        first, second, _ = requests
        url = reverse('insurance_requests:export_batch_application', args=[first.pk])
        pdf = self.client.get(url)
        self.assertIn('ИЗЪЯТОЕ ИМУЩЕСТВО', pdf_text(pdf.content))
        self.assertIn('Toyota Camry', pdf_text(pdf.content))
        InsuranceRequest.objects.filter(pk=second.pk).update(is_seized_property=False)
        self.assertEqual(self.client.get(url).status_code, 302)

    def test_incident_casco_and_trailer_cannot_pass_unconfirmed(self):
        import openpyxl
        from django.core.files.uploadedfile import SimpleUploadedFile

        fixture = xlsx_upload(self)
        book = openpyxl.load_workbook(BytesIO(fixture.read()))
        sheet = book.active
        sheet['D6'] = 'DEMO-20407'
        sheet['D7'] = 'Учебный лизингополучатель'
        sheet['D9'] = '0000000001'
        sheet['B25'] = 'Учебный самосвал и прицеп'
        stream = BytesIO()
        book.save(stream)
        url = reverse('insurance_requests:upload_excel')
        preview = self.client.post(url, {'excel_file': SimpleUploadedFile('ДЕМО ИЗЪЯТОЕ.xlsx', stream.getvalue())})
        initial = preview.context['form'].initial
        self.assertEqual(initial['insurance_type'], 'КАСКО')
        self.assertTrue(initial['has_casco_ce'])
        self.assertEqual(self._submit(preview, is_seized_property='on').status_code, 200)
        self.assertFalse(InsuranceRequest.objects.exists())

        chosen = self._submit(preview, seized_decision='seized')
        data = chosen.context['form'].data.copy()
        self.assertEqual(data['insurance_type'], 'страхование имущества')
        self.assertEqual(data['inn'], '7825496985')
        self.assertEqual(data['has_casco_ce'], 'False')
        data.update(insurance_territory='Учебное хранение')
        self.assertEqual(self.client.post(url, data).status_code, 302)
        source = InsuranceRequest.objects.get()
        self.assertTrue(source.is_seized_property)
        self.assertFalse(source.has_casco_ce)
        body = EmailTemplateGenerator().generate_email_body(source.to_dict())
        self.assertIn('7825496985', body)
        self.assertNotIn('C/E', body)

    def test_refusal_after_enabling_restores_only_unchanged_preset_fields(self):
        preview = self._upload('Изъятое тест.xlsx', seized_mode='on')
        self.assertEqual(self._submit(preview, is_seized_property='').status_code, 200)
        self.assertFalse(InsuranceRequest.objects.exists())
        switched = self._submit(preview, seized_decision='ordinary', insurance_territory='Уточнённый адрес')
        post = switched.context['form'].data
        self.assertEqual(post['client_name'], 'ООО Ромашка')
        self.assertEqual(post['insurance_territory'], 'Уточнённый адрес')
        self.assertEqual(self.client.post(reverse('insurance_requests:upload_excel'), post).status_code, 302)
        self.assertFalse(InsuranceRequest.objects.get().is_seized_property)

    def test_confirmed_choice_not_shared_with_another_upload(self):
        first = self._upload('Изъятое 1.xlsx')
        second = self._upload('Изъятое 2.xlsx')
        self._submit(first, seized_decision='ordinary')
        self.assertContains(self._submit(second), 'Подтвердите сценарий')
        self.assertFalse(InsuranceRequest.objects.exists())



def pdf_text(content):
    return ' '.join(' '.join(page.extract_text().split()) for page in PdfReader(BytesIO(content)).pages)


@override_settings(FLOW_HANDOFF_ENABLED=False)
class SeizedRequestTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username='seized-editor')
        cls.user.groups.add(Group.objects.get_or_create(name='Пользователи')[0])
        cls.ordinary = InsuranceRequest.objects.create(
            dfa_number='TEST-1234', client_name='Учебный клиент', inn='1111111111', branch='Москва',
            insurance_type='страхование имущества', insurance_period='1 год',
            object_description='Учебный экскаватор', insured_party='lessor',
            insurance_territory='Учебный склад', guard_conditions='Условия бывшего клиента',
            legal_address='Учебный адрес', email_body='Старое письмо',
            additional_data={'email_requested_risks': {'rnpk': True, 'osvr': False}},
        )
        cls.seized = InsuranceRequest.objects.create(
            dfa_number='TEST-1234', is_seized_property=True, client_name=PRESET['client_name'], inn=PRESET['inn'], branch='Москва',
            insurance_type='страхование имущества', insurance_period='1 год',
            object_description='Учебный экскаватор', insured_party='lessor',
            guard_conditions='Условия бывшего клиента', insurance_territory='Учебный склад',
        )
        cls.pledged = InsuranceRequest.objects.create(
            dfa_number='TEST-1234', is_pledged_property=True, client_name='Учебный клиент', branch='Казань',
            insurance_type='страхование имущества', object_description='Учебный экскаватор',
        )
        cls.summaries = [
            InsuranceSummary.objects.create(request=request, status='ready')
            for request in (cls.ordinary, cls.seized, cls.pledged)
        ]

    def setUp(self):
        self.client.force_login(self.user)

    def test_edit_switch_changes_flag_without_overwriting_details(self):
        url = reverse('insurance_requests:edit_request', args=[self.ordinary.pk])
        form = self.client.get(url).context['form']
        data = test_parser_v2.ParserV2UploadTests._post_data_from_preview(self, form)
        rejected = self.client.post(url, {**data, 'is_seized_property': 'on', 'is_pledged_property': 'on'})
        self.assertContains(rejected, 'Выберите только один вид имущества')
        self.ordinary.refresh_from_db()
        self.assertFalse(self.ordinary.is_seized_property)

        for seized in [True, False]:
            switched = self.client.post(url, {**data, 'is_seized_property': 'on' if seized else ''})
            self.assertEqual(switched.status_code, 302, switched.context['form'].errors if switched.status_code == 200 else '')
            self.ordinary.refresh_from_db()
            self.assertEqual(self.ordinary.is_seized_property, seized)
            self.assertEqual(self.ordinary.legal_address, 'Учебный адрес')
            self.assertEqual(self.ordinary.guard_conditions, 'Условия бывшего клиента')
            self.assertEqual(self.ordinary.email_body, 'Старое письмо')
            self.assertEqual(bool(self.ordinary.additional_data.get('email_update_required')), seized)
            card = self.client.get(reverse('insurance_requests:request_detail', args=[self.ordinary.pk]))
            self.assertEqual('seized-badge' in card.content.decode(), seized)

    def test_database_rejects_both_flags_even_when_bypassing_forms(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            InsuranceRequest.objects.filter(pk=self.seized.pk).update(is_pledged_property=True)

    def test_badges_and_filters_for_requests_and_summaries(self):
        for namespace, key, detail, search in (
            ('insurance_requests', 'requests', self.seized.pk, 'dfa_filter'),
            ('summaries', 'summaries', self.summaries[1].pk, 'search'),
        ):
            model = 'request' if namespace == 'insurance_requests' else 'summary'
            listing = reverse(f'{namespace}:{model}_list')
            self.assertContains(self.client.get(listing), 'seized-badge', count=1)
            card = self.client.get(reverse(f'{namespace}:{model}_detail', args=[detail]))
            self.assertContains(card, 'seized-badge')
            self.assertNotContains(card, '>TEST-1234 Изъятое</h1>')

            for kind, number in (('', 3), ('ordinary', 1), ('seized', 1), ('pledged', 1)):
                with self.subTest(namespace=namespace, kind=kind):
                    data = {'request_kind': kind, search: 'TEST-1234', 'sort': 'created_at'}
                    response = self.client.get(listing, data)
                    self.assertEqual(response.context[key].paginator.count, number)
            historical = self.client.get(listing, {search: 'TEST-1234 Изъятое', 'branch': 'Москва'})
            self.assertEqual(historical.context[key].paginator.count, 1)
            self.assertContains(historical, 'seized-badge')
            combined = self.client.get(listing, {'request_kind': 'seized', search: 'TEST', 'branch': 'Казань'})
            self.assertEqual(combined.context[key].paginator.count, 0)

    def test_filter_url_survives_pagination(self):
        extra = InsuranceRequest.objects.bulk_create([
            InsuranceRequest(dfa_number=f'TEST-{index}', branch='Москва', client_name='Учебный клиент',
                             is_seized_property=True, response_deadline=self.seized.response_deadline)
            for index in range(31)
        ])
        InsuranceSummary.objects.bulk_create([InsuranceSummary(request=req, status='ready') for req in extra])
        for namespace, name, search, key in (
            ('insurance_requests', 'request', 'dfa_filter', 'requests'),
            ('summaries', 'summary', 'search', 'summaries'),
        ):
            url = reverse(f'{namespace}:{name}_list')
            params = {'branch': 'Москва', 'request_kind': 'seized', search: 'TEST', 'sort': 'created_at'}
            first = self.client.get(url, params)
            self.assertContains(first, 'request_kind=seized')
            self.assertContains(first, 'page=2')
            second = self.client.get(url, {**params, 'page': 2})
            self.assertEqual(second.context[key].number, 2)
            self.assertEqual(len(second.context[key].object_list), 2)

    def test_subject_uses_flag_without_duplicating_legacy_suffix(self):
        generator = EmailTemplateGenerator()
        for dfa in ('TEST-1234', 'TEST-1234 Изъятое'):
            data = {**self.seized.to_dict(), 'dfa_number': dfa}
            subject = generator.generate_subject(data)
            self.assertIn('заявка TEST-1234 Изъятое', subject)
            self.assertEqual(subject.count('Изъятое'), 1)
        self.assertNotIn('Изъятое', generator.generate_subject(self.ordinary.to_dict()))

    def test_inconsistent_existing_request_saved_but_outgoing_files_require_correction(self):
        from summaries.response_sections import CE_RISKS

        update = {'insurance_type': 'КАСКО', 'insured_party': 'lessee', 'inn': '0000000001',
                  'client_name': 'Прежний учебный клиент', 'has_casco_ce': True, 'has_autostart': True}
        InsuranceRequest.objects.filter(pk=self.seized.pk).update(**update)
        self.seized.refresh_from_db()
        self.assertFalse(CE_RISKS.is_required(self.seized))
        body = EmailTemplateGenerator().generate_email_body(self.seized.to_dict())
        self.assertNotIn('C/E', body)
        self.assertNotIn('автозапуск', body)
        edit_url = reverse('insurance_requests:edit_request', args=[self.seized.pk])
        edit = self.client.get(edit_url)
        for text in ('Вид страхования', 'Страхователь', 'ИНН', 'C/E'):
            self.assertContains(edit, text)
        for endpoint in ('export_request_application', 'generate_email', 'preview_email'):
            self.assertRedirects(self.client.get(reverse(f'insurance_requests:{endpoint}', args=[self.seized.pk])),
                                 edit_url, fetch_redirect_response=False)
        form = edit.context['form']
        values = test_parser_v2.ParserV2UploadTests._post_data_from_preview(self, form)
        applied = self.client.post(edit_url, {**values, 'apply_seized_preset': '1'})
        self.assertEqual(applied.context['form']['inn'].value(), '7825496985')
        self.seized.refresh_from_db()
        self.assertEqual(self.seized.inn, update['inn'])
        self.assertEqual(self.client.post(edit_url, applied.context['form'].data).status_code, 302)
        self.seized.refresh_from_db()
        self.assertEqual(self.seized.inn, PRESET['inn'])
        self.assertFalse(self.seized.has_casco_ce)

    def test_sent_request_revisions_preserve_the_existing_offer(self):
        from insurance_requests.views import _mark_email_current

        summary = self.summaries[1]
        offer = InsuranceOffer.objects.create(summary=summary, company_name='Абсолют', insurance_year=1,
                                              insurance_sum=125000, premium_with_franchise_1=1250)
        self.seized.status = 'emails_sent'
        self.seized.email_body = 'Ранее отправленное письмо'
        _mark_email_current(self.seized)
        self.seized.save()
        url = reverse('insurance_requests:edit_request', args=[self.seized.pk])
        form = self.client.get(url).context['form']
        data = test_parser_v2.ParserV2UploadTests._post_data_from_preview(self, form)
        changed = self.client.post(url, {**data, 'insurance_territory': 'Исправленная территория'})
        self.assertEqual(changed.status_code, 302)
        self.seized.refresh_from_db()
        offer.refresh_from_db()
        self.assertEqual(offer.summary_id, summary.pk)
        self.assertEqual(self.seized.status, 'emails_sent')
        self.assertTrue(self.seized.additional_data['email_update_required'])
        self.assertTrue(self.seized.additional_data['seized_offer_review_required'])
        self.assertEqual(self.seized.email_body, 'Ранее отправленное письмо')

    def test_application_pdf_and_summary_exports(self):
        app = self.client.get(reverse('insurance_requests:export_request_application', args=[self.seized.pk]))
        self.assertEqual(app['Content-Type'], 'application/pdf')
        text = pdf_text(app.content)
        self.assertIn('ИЗЪЯТОЕ ИМУЩЕСТВО', text)
        self.assertIn('Территория Учебный склад', text)
        self.assertIn('Лизингодатель', text)
        self.assertNotIn('Условия бывшего клиента', text)

        summary = self.summaries[1]
        InsuranceOffer.objects.create(summary=summary, company_name='Абсолют', insurance_year=1,
                                      insurance_sum=125000, premium_with_franchise_1=1250)
        InsurerResponse.objects.filter(summary=summary, company_name='Абсолют').update(coverage_territory='Учебный склад')
        response = self.client.get(reverse('summaries:generate_summary_pdf', args=[summary.pk]))
        self.assertEqual(response['Content-Type'], 'application/pdf')
        text = pdf_text(response.content)
        self.assertIn('TEST-1234 · Изъятое имущество', text)
        self.assertIn('Абсолют', text)
        self.assertIn('1 250', text)
        self.assertIn('Учебный склад', text)

        for version in ['full', 'client']:
            response = self.client.get(reverse('summaries:generate_summary_file_v2', args=[summary.pk, version]))
            workbook = load_workbook(BytesIO(response.content))
            self.assertTrue(any(cell.value == 'TEST-1234 Изъятое'
                                for row in workbook['Свод'] for cell in row))
            self.assertIn('_seized_', response['Content-Disposition'])
            if version == 'full':
                self.assertTrue(any(cell.value == 'Изъятое имущество'
                                    for row in workbook['Параметры запроса'] for cell in row))


class SeizedMigrationTests(TransactionTestCase):
    def test_backfill_flags_and_normalizes_only_unambiguous_numbers(self):
        previous = [('insurance_requests', '0052_pledged_property')]
        added = [('insurance_requests', '0053_seized_property')]
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        executor.migrate(previous)
        old_state = executor.loader.project_state([
            *previous, *(node for node in latest if node[0] != 'insurance_requests'),
        ]).apps
        OldRequest = old_state.get_model('insurance_requests', 'InsuranceRequest')
        OldSummary = old_state.get_model('summaries', 'InsuranceSummary')
        OldEdit = old_state.get_model('insurance_requests', 'RequestFieldEdit')
        numbers = ('TEST-9876', 'TEST-9876 Изъятое', 'Изъятое TEST-4321', 'Изъятое', 'TEST-555 Изъятое')
        ordinary, seized, ambiguous, empty, pledged = [
            OldRequest.objects.create(dfa_number=number, is_pledged_property=index == 4,
                                      email_body='Исторический текст', guard_conditions='Старая охрана')
            for index, number in enumerate(numbers)
        ]
        summary_ids = [
            OldSummary.objects.create(request_id=request.pk).pk for request in (ordinary, seized)
        ]
        from insurance_requests.models import RequestFieldEdit
        edit = OldEdit.objects.create(
            request_id=seized.pk, field_name='dfa_number', original_value='TEST-9876', modified_value=numbers[1],
        )
        output = StringIO()
        call_command('audit_seized_property', stdout=output)
        audit = json.loads(output.getvalue())
        self.assertEqual([audit[name] for name in ('historical', 'will_flag', 'normalized', 'ambiguous',
                                                  'empty_original', 'conflicts', 'existing_same_number')],
                         [4, 3, 1, 1, 1, 1, 1])
        self.assertEqual(OldRequest.objects.get(pk=seized.pk).dfa_number, numbers[1])

        MigrationExecutor(connection).migrate(added)
        migrated_state = executor.loader.project_state(added)
        MigratedRequest = migrated_state.apps.get_model('insurance_requests', 'InsuranceRequest')
        migrated = list(MigratedRequest.objects.order_by('pk'))
        self.assertEqual([request.dfa_number for request in migrated],
                         [numbers[0], numbers[0], *numbers[2:]])
        self.assertEqual([request.is_seized_property for request in migrated], [False, True, True, True, False])
        self.assertEqual([request.is_pledged_property for request in migrated], [False, False, False, False, True])
        self.assertEqual(migrated[1].email_body, 'Исторический текст')
        self.assertEqual(list(InsuranceSummary.objects.order_by('pk').values_list('pk', 'request_id')),
                         list(zip(summary_ids, (ordinary.pk, seized.pk))))
        edit = RequestFieldEdit.objects.get(pk=edit.pk)
        self.assertEqual((edit.request_id, edit.modified_value), (seized.pk, numbers[1]))
        from .application_export import render_application_pdf
        MigrationExecutor(connection).migrate(latest)
        text = pdf_text(render_application_pdf(InsuranceRequest.objects.get(pk=seized.pk)))
        self.assertIn('ИЗЪЯТОЕ ИМУЩЕСТВО', text)
        self.assertNotIn('Старая охрана', text)
