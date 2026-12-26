from io import BytesIO
from uuid import uuid4

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from openpyxl import load_workbook
from pypdf import PdfReader

from core.constants import ALLIANCE_LEASING_NAME
from core.templates import EmailTemplateGenerator
from summaries.models import InsuranceCompany, InsuranceOffer, InsuranceSummary, InsurerResponse, PolicyLinkReservation
from summaries.response_sections import requested_risks, required_sections
from summaries.response_template import build_v2
from summaries.services.excel_services import ExcelResponseProcessor
from summaries.services.summary_export_v2 import SummaryExportV2Service
from summaries.test_insurer_response_upload import _fill

from . import test_parser_v2
from .application_export import build_application_context, render_application_pdf
from .models import InsuranceRequest
from .seized import PRESET

PROPERTY = 'страхование имущества'
ATTACHMENT = 'страхование навесного оборудования спецтехники'
XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def example(**overrides):
    return {
        'client_name': 'ООО Учебный клиент', 'inn': '1234567890', 'insurance_type': PROPERTY,
        'insurance_period': '1 год', 'dfa_number': 'УЧ-1201', 'branch': 'Казань',
        'object_description': 'Учебный отвал', 'insured_party': 'lessee', **overrides,
    }


class AttachmentEmailTests(SimpleTestCase):
    def letter(self, **overrides):
        request = InsuranceRequest(**example(**overrides))
        generator = EmailTemplateGenerator()
        data = {**request.to_dict(), 'response_template_v2': True}
        return generator.generate_subject(data), generator.generate_email_body(data)

    def test_property_standard_intro_and_subject_unchanged(self):
        subject, body = self.letter()
        self.assertEqual(subject, 'заявка УЧ-1201 - Казань - Учебный отвал - 1 год')
        for text in ('полный пакет рисков', 'Бой стекол', 'Риск повреждения животными', 'ИНН клиента'):
            self.assertIn(text, body)
        self.assertNotIn('навесного оборудования', body)

    def test_special_intro_replaces_property_specific_requirements(self):
        subject, body = self.letter(is_attachment_equipment=True, has_installment=True, franchise_type='both_variants')
        self.assertEqual(subject, 'Заявка — навесное оборудование — ДФА УЧ-1201 — Казань — Учебный отвал — 1 год')
        for text in ('Правилам страхования навесного оборудования спецтехники', 'перечень рисков',
                     'поле «Примечание»', 'рассрочка платежа', 'два варианта тарифа', 'период страхования: 1 год',
                     'территориальные ограничения', 'время московское', 'файл «Ответ страховщика»'):
            self.assertIn(text, body)
        for text in ('полный пакет рисков', 'Бой стекол', 'Риск повреждения животными', 'санкций'):
            self.assertNotIn(text, body)

    def test_pledge_and_attachment_keep_each_role_once_for_both_policyholders(self):
        for party, holder in [('lessee', 'ООО Учебный клиент'), ('lessor', ALLIANCE_LEASING_NAME)]:
            with self.subTest(party=party):
                subject, body = self.letter(is_attachment_equipment=True, is_pledged_property=True, insured_party=party)
                self.assertIn('залог к УЧ-1201 — навесное оборудование', subject)
                self.assertEqual(body.count(f'Страхователь — {holder}.'), 1)
                self.assertEqual(body.count('Правилам страхования навесного оборудования'), 1)
                self.assertIn('Собственник на начало страхования — ООО Учебный клиент.', body)
                self.assertIn(f'Выгодоприобретатель — {ALLIANCE_LEASING_NAME}.', body)
                self.assertIn('ИНН клиента – 1234567890', body)
                self.assertNotIn('Обращаем особое внимание', body)

    def test_seized_attachment_retains_marker_without_old_operator(self):
        subject, body = self.letter(**PRESET, is_seized_property=True, is_attachment_equipment=True)
        self.assertIn('УЧ-1201 Изъятое', subject)
        self.assertIn('навесное оборудование', subject)
        self.assertIn('Запрос относится к страхованию изъятого имущества.', body)
        self.assertIn(f'выступает {ALLIANCE_LEASING_NAME}.', body)
        self.assertNotIn('эксплуатантом', body)
        self.assertNotIn('ИНН лизингополучателя', body)

    def test_ordinary_lessor_notice_immediately_follows_greeting(self):
        for insurance_type, attachment, operator in (
            ('КАСКО', False, 'транспортного средства'),
            ('страхование спецтехники', False, 'спецтехники'),
            (PROPERTY, False, None),
            (PROPERTY, True, None),
        ):
            with self.subTest(insurance_type=insurance_type, attachment=attachment):
                _, body = self.letter(insurance_type=insurance_type, is_attachment_equipment=attachment, insured_party='lessor')
                paragraph = body.split('\n\n')[1]
                self.assertIn(f'выступает {ALLIANCE_LEASING_NAME}.', paragraph)
                self.assertIn('Просим подготовить страховое предложение с учетом данного условия.', paragraph)
                self.assertIn('ИНН лизингополучателя – 1234567890', body)
                self.assertNotIn('ИНН клиента', body)
                self.assertEqual(body.count('Обращаем особое внимание'), 1)
                if operator:
                    self.assertIn(f'Лизингополучатель является эксплуатантом {operator}.', paragraph)
                else:
                    self.assertNotIn('эксплуатантом', paragraph)
                if insurance_type == 'страхование спецтехники':
                    self.assertIn('Монтаж/демонтаж спецтехники', body)

    def test_casco_lessee_and_unspecified_letter_match(self):
        subject, body = self.letter(insurance_type='КАСКО')
        self.assertEqual(self.letter(insurance_type='КАСКО', insured_party=None), (subject, body))
        self.assertIn('Высылаем заявку на расчет тарифов по КАСКО.', body)
        self.assertIn('ИНН клиента', body)
        self.assertNotIn('Обращаем особое внимание', body)

    def test_existing_automatic_and_manual_risk_rules_apply(self):
        request = InsuranceRequest(**example(
            is_attachment_equipment=True, branch='Краснодар', has_transportation=True,
            has_casco_ce=True, has_construction_work=True,
        ))
        self.assertEqual(requested_risks(request), {'rnpk': True, 'osvr': True})
        self.assertEqual({section.key for section in required_sections(request)},
                         {'rnpk', 'osvr', 'transport', 'ce_risks', 'smr', 'inspection'})
        request.rnpk_request_mode, request.osvr_request_mode = 'disabled', 'disabled'
        self.assertEqual(requested_risks(request), {'rnpk': False, 'osvr': False})
        request.branch = 'Казань'
        request.rnpk_request_mode, request.osvr_request_mode = 'required', 'required'
        self.assertEqual(requested_risks(request), {'rnpk': True, 'osvr': True})
        _, body = self.letter(is_attachment_equipment=True, rnpk_request_mode='disabled', osvr_request_mode='required')
        self.assertNotIn('РНПК', body)
        self.assertIn('блок «Риски ОСВР»', body)
        self.assertNotIn('Монтаж/демонтаж спецтехники', body)


class RequestWorkflowMixin:
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user('attachment-demo')
        cls.user.groups.add(Group.objects.get_or_create(name='Пользователи')[0])

    def setUp(self):
        self.client.force_login(self.user)

    def url(self, name, source=None):
        return reverse(f'insurance_requests:{name}', args=[source.pk] if source else [])

    def upload(self, count=1, *, selected=True):
        factory = test_parser_v2.ParserV2UploadTests
        main = factory._xlsx_upload_with_multiple_objects(self, object_count=count)
        workbook = load_workbook(main)
        workbook.active['D21'] = None
        workbook.active['D23'] = 'страхование имущества'
        buffer = BytesIO()
        workbook.save(buffer)
        upload = SimpleUploadedFile('Учебная заявка.xlsx', buffer.getvalue(), content_type=XLSX)
        return self.client.post(self.url('upload_excel'), {
            'excel_file': upload, 'is_attachment_equipment': 'on' if selected else '',
        })

    def submit_preview(self, preview, **changes):
        payload = test_parser_v2.ParserV2UploadTests._post_data_from_preview(self, preview)
        return self.client.post(self.url('upload_excel'), {**payload, **changes})

    def edit(self, source, **changes):
        payload = {
            'client_name': source.client_name, 'inn': source.inn, 'dfa_number': source.dfa_number,
            'insurance_type': source.insurance_type, 'insurance_period': source.insurance_period,
            'branch': source.branch, 'deal_status': source.deal_status, 'franchise_type': source.franchise_type,
            'franchise_unit': source.franchise_unit, 'source_object_count': source.source_object_count,
            'insured_party': source.insured_party, 'response_deadline': source.response_deadline_moscow.strftime('%Y-%m-%dT%H:%M'),
            'rnpk_request_mode': source.rnpk_request_mode, 'osvr_request_mode': source.osvr_request_mode,
        }
        return self.client.post(self.url('edit_request', source), {**payload, **changes})


@override_settings(RESPONSE_TEMPLATE_V2_FOR_ALL=True)
class AttachmentWorkflowTests(RequestWorkflowMixin, TestCase):
    def test_upload_default_and_single_preview_persist_selection_after_type_error(self):
        self.assertNotContains(self.client.get(self.url('upload_excel')), 'name="is_attachment_equipment" checked')
        preview = self.upload()
        self.assertTrue(preview.context['object_formset'][0]['is_attachment_equipment'].value())
        rejected = self.submit_preview(preview, insurance_type='КАСКО')
        self.assertContains(rejected, 'Навесное оборудование выбирается для вида')
        self.assertTrue(rejected.context['object_formset'][0]['is_attachment_equipment'].value())
        self.assertFalse(InsuranceRequest.objects.exists())
        created = self.submit_preview(preview, insurance_type=PROPERTY)
        self.assertEqual(created.status_code, 302)
        self.assertTrue(InsuranceRequest.objects.get().is_attachment_equipment)

    def test_mixed_batch_requires_position_selection_and_has_individual_kit(self):
        preview = self.upload(2)
        self.assertContains(preview, 'Отметьте нужные позиции')
        self.assertFalse(preview.context['object_formset'][0]['is_attachment_equipment'].value())
        created = self.submit_preview(preview, insurance_type=PROPERTY, **{'objects-1-is_attachment_equipment': 'on'})
        self.assertEqual(created.status_code, 302)
        first, second = InsuranceRequest.objects.order_by('item_no')
        self.assertFalse(first.is_attachment_equipment)
        self.assertTrue(second.is_attachment_equipment)
        self.assertEqual(first.source_batch_id, second.source_batch_id)
        self.assertEqual(self.client.get(self.url('export_batch_application', second)).status_code, 302)
        card = self.client.get(self.url('request_detail', second))
        self.assertFalse(card.context['insurer_kit']['is_batch'])
        self.assertContains(card, 'Навесное оборудование')
        self.assertContains(self.client.get(self.url('request_list')), 'Навесное оборудование')

    def test_edit_toggle_preserves_legacy_letter_and_allows_reverting_warning(self):
        source = InsuranceRequest.objects.create(**example(email_body='Ручное письмо', status='email_generated'))
        self.assertContains(self.client.get(self.url('edit_request', source)), 'name="is_attachment_equipment"')
        rejected = self.edit(source, insurance_type='КАСКО', is_attachment_equipment='on')
        self.assertContains(rejected, 'Навесное оборудование выбирается для вида')
        self.assertTrue(rejected.context['form']['is_attachment_equipment'].value())
        self.assertEqual(self.edit(source, is_attachment_equipment='on').status_code, 302)
        source.refresh_from_db()
        self.assertTrue(source.is_attachment_equipment)
        self.assertTrue(source.additional_data['email_update_required'])
        self.assertEqual(source.email_body, 'Ручное письмо')
        self.assertEqual(self.edit(source).status_code, 302)
        source.refresh_from_db()
        self.assertFalse(source.is_attachment_equipment)
        self.assertNotIn('email_update_required', source.additional_data)

    def test_changed_policyholder_requires_current_letter_and_preserves_offer_and_link(self):
        source = InsuranceRequest.objects.create(**example(status='emails_sent', email_subject='Тема', email_body='Ручной текст'))
        summary = InsuranceSummary.objects.create(request=source, status='ready')
        offer = InsuranceOffer.objects.create(summary=summary, company_name='Согаз', insurance_year=1,
                                              insurance_sum=200000, premium_with_franchise_1=10000)
        link = PolicyLinkReservation.objects.create(id=uuid4(), summary=summary, revision='a' * 64,
            property_kind='ordinary', property_kind_version=0, state=PolicyLinkReservation.State.COMMITTED)
        preview_url = self.url('preview_email', source)
        opened = self.client.get(preview_url).context['confirmed_revision']
        self.assertEqual(self.edit(source, insured_party='lessor').status_code, 302)
        source.refresh_from_db()
        self.assertTrue(source.additional_data['email_update_required'])
        self.assertTrue(source.additional_data['quote_resend_required'])
        self.assertContains(self.client.get(reverse('summaries:summary_detail', args=[summary.pk])), 'соответствуют ли полученные предложения')
        self.assertEqual(self.client.post(self.url('send_email', source)).status_code, 409)
        status_url = self.url('change_request_status', source)
        self.assertEqual(self.client.post(status_url, {'status': 'emails_sent'}).status_code, 409)
        self.assertEqual(self.client.post(preview_url, {
            'confirmed_revision': opened, 'email_subject': 'Тема', 'email_body': 'Изменение со старой страницы',
        }).status_code, 409)
        refreshed = self.client.get(preview_url).context['confirmed_revision']
        self.assertEqual(self.client.post(preview_url, {
            'confirmed_revision': refreshed, 'email_subject': 'Новая тема', 'email_body': 'Ручной текст',
        }).status_code, 302)
        source.refresh_from_db()
        self.assertTrue(source.additional_data['email_update_required'])
        generate = self.url('generate_email', source)
        self.assertEqual(self.client.post(generate).status_code, 409)
        confirmation = self.client.get(generate)
        self.assertContains(confirmation, 'Ручной текст')
        self.assertContains(confirmation, 'Новый стандартный текст')
        self.assertEqual(self.client.post(generate, {'confirmed_revision': confirmation.context['confirmed_revision']}).status_code, 302)
        source.refresh_from_db()
        self.assertNotIn('email_update_required', source.additional_data)
        self.assertIn('ИНН лизингополучателя', source.email_body)
        self.assertEqual(source.status, 'emails_sent')
        self.assertEqual(source.inn, '1234567890')
        self.assertEqual(source.property_kind_version, 0)
        self.assertTrue(source.additional_data['quote_resend_required'])
        self.assertTrue(self.client.post(status_url, {'status': 'emails_sent'}).json()['success'])
        source.refresh_from_db()
        self.assertNotIn('quote_resend_required', source.additional_data)
        self.assertTrue(InsuranceOffer.objects.filter(pk=offer.pk, summary=summary).exists())
        self.assertTrue(PolicyLinkReservation.objects.filter(pk=link.pk, summary=summary, state='committed').exists())

    def test_valid_seized_attachment_keeps_validation(self):
        source = InsuranceRequest.objects.create(**example(**PRESET, is_seized_property=True, insurance_territory='Учебный склад'))
        saved = self.edit(source, is_attachment_equipment='on', is_seized_property='on',
                          manager_name=PRESET['manager_name'], insurance_territory=source.insurance_territory)
        self.assertEqual(saved.status_code, 302)
        source.refresh_from_db()
        self.assertTrue(source.is_attachment_equipment)
        self.assertEqual(self.client.get(self.url('export_request_application', source)).status_code, 200)
        InsuranceRequest.objects.filter(pk=source.pk).update(insured_party='lessee')
        self.assertRedirects(self.client.get(self.url('export_request_application', source)),
                             self.url('edit_request', source), fetch_redirect_response=False)

    def test_two_attachment_positions_produce_one_pdf_until_policyholders_differ(self):
        batch = uuid4()
        common = example(is_attachment_equipment=True, source_batch_id=batch, item_count=2,
                         insured_party='lessor', acquisition_cost_value=100000, acquisition_cost_currency='RUB')
        first = InsuranceRequest.objects.create(**common, item_no=1, source_object_count=2)
        InsuranceRequest.objects.create(**{**common, 'object_description': 'Учебная щётка'}, item_no=2)
        response = self.client.get(self.url('export_batch_application', first))
        self.assertEqual(response.status_code, 200)
        text = pdf_text(response.content)
        self.assertIn(ATTACHMENT, text)
        self.assertIn('Учебная щётка', text)
        self.assertIn('300 000 руб.', text)
        InsuranceRequest.objects.filter(source_batch_id=batch, item_no=2).update(insured_party='lessee')
        self.assertEqual(self.client.get(self.url('export_batch_application', first)).status_code, 302)

    def test_single_pdf_assigns_details_to_lessee(self):
        source = InsuranceRequest(**example(
            is_attachment_equipment=True, insured_party='lessor', brand='Учебная марка',
            legal_address='Учебная юридическая улица', postal_address='Учебная почтовая улица',
            acquisition_cost_value=240000, source_object_count=3,
        ))
        rows = dict(build_application_context(source)['insured_rows'])
        self.assertEqual(rows['Страхователь'], ALLIANCE_LEASING_NAME)
        self.assertEqual(rows['Лизингополучатель'], source.client_name)
        self.assertEqual(rows['ИНН лизингополучателя'], source.inn)
        self.assertEqual(rows['Юридический адрес лизингополучателя'], source.legal_address)
        self.assertEqual(rows['Почтовый адрес лизингополучателя'], source.postal_address)
        text = pdf_text(render_application_pdf(source))
        self.assertIn(f'Вид страхования: {ATTACHMENT}', text)
        self.assertNotIn('Страхование имущества', text)
        self.assertIn('720 000 руб.', text)
        self.assertIn('ИНН лизингополучателя', text)
        self.assertIn(source.legal_address, text)

    def test_response_risks_use_existing_notes_and_both_summary_versions(self):
        InsuranceCompany.objects.get_or_create(name='Согаз', defaults={'display_name': 'Согаз', 'is_active': True})
        source = InsuranceRequest.objects.create(**example(is_attachment_equipment=True, rnpk_request_mode='disabled'))
        summary = InsuranceSummary.objects.create(request=source, status='collecting')
        workbook = load_workbook(BytesIO(build_v2(source, summary.pk)))
        self.assertIn(ATTACHMENT, workbook.active['A12'].value)
        self.assertIn('Перечень рисков', workbook.active['D2'].value)
        note = 'Пожар, затопление, опрокидывание'
        workbook.active['F2'] = note
        response = SimpleUploadedFile('Учебный ответ.xlsx', _fill(workbook), content_type=XLSX)
        self.assertTrue(ExcelResponseProcessor().process_excel_file(response, summary, user=self.user)['success'])
        self.assertEqual(InsurerResponse.objects.get(summary=summary).notes, note)
        card = self.client.get(reverse('summaries:summary_detail', args=[summary.pk]))
        self.assertContains(card, note)
        self.assertContains(card, 'Навесное оборудование')
        self.assertContains(self.client.get(reverse('summaries:summary_list')), 'Навесное оборудование')
        summary.status = 'ready'
        summary.save(update_fields=['status'])
        summary_pdf = self.client.get(reverse('summaries:generate_summary_pdf', args=[summary.pk]))
        self.assertIn(ATTACHMENT.capitalize(), pdf_text(summary_pdf.content))
        for is_client in (False, True):
            with self.subTest(is_client=is_client):
                xlsx = load_workbook(SummaryExportV2Service().generate(summary, is_client))
                self.assertIn('навесное оборудование', xlsx['Свод']['A1'].value)
                self.assertTrue(any(note in str(cell.value) for row in xlsx['Свод'] for cell in row))
                if not is_client:
                    self.assertTrue(any(ATTACHMENT == cell.value for row in xlsx['Параметры запроса'] for cell in row))


def pdf_text(content):
    return ' '.join(' '.join(page.extract_text().split()) for page in PdfReader(BytesIO(content)).pages)


class AttachmentMigrationTests(TransactionTestCase):
    def test_existing_rows_keep_dfa_policyholder_and_text(self):
        prior = [('insurance_requests', '0054_insurancerequest_property_kind_version')]
        target = [('insurance_requests', '0055_attachment_equipment')]
        executor = MigrationExecutor(connection)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(executor.loader.graph.leaf_nodes()))
        executor.migrate(prior)
        old_model = executor.loader.project_state(prior).apps.get_model('insurance_requests', 'InsuranceRequest')
        saved = old_model.objects.create(**example(insured_party='lessor', email_body='Сохранённое письмо',
                                                   is_pledged_property=True))
        executor = MigrationExecutor(connection)
        executor.migrate(target)
        model = executor.loader.project_state(target).apps.get_model('insurance_requests', 'InsuranceRequest')
        request = model.objects.get(pk=saved.pk)
        self.assertFalse(request.is_attachment_equipment)
        self.assertEqual((request.dfa_number, request.insured_party, request.email_body, request.is_pledged_property),
                         (saved.dfa_number, saved.insured_party, saved.email_body, True))
        with self.assertRaises(IntegrityError), transaction.atomic():
            model.objects.create(**example(insurance_type='КАСКО', is_attachment_equipment=True))
