"""Заметки сотрудников не должны попадать в документы страховой компании."""
from io import BytesIO

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from pypdf import PdfReader

from core.templates import EmailTemplateGenerator

from . import test_attachment_equipment as fixtures
from .application_export import render_application_pdf
from .models import InsuranceRequest


PRIVATE = 'Проверить исходный файл Parser V2'
PUBLIC = 'Цена указана по ДКП 2023 года.'


class InsurerNoteTests(fixtures.RequestWorkflowMixin, TestCase):
    def test_preview_both_pdfs_and_individual_letters(self):
        preview = self.upload(2, selected=False)
        self.assertContains(preview, 'Примечание для страховой компании')
        self.assertContains(preview, 'Внутреннее примечание')
        self.assertContains(preview, 'сохранится у всех объектов')
        self.assertEqual(self.submit_preview(preview, insurer_note=PUBLIC, notes=PRIVATE).status_code, 302)
        first, second = InsuranceRequest.objects.order_by('item_no')
        self.assertEqual(first.insurer_note, PUBLIC)
        self.assertEqual(second.notes, PRIVATE)
        common = fixtures.pdf_text(render_application_pdf(second, batch=True))
        self.assertEqual(common.count(PUBLIC), 1)
        self.assertNotIn(PRIVATE, common)
        other = 'Стоимость без НДС'
        self.assertEqual(self.edit(second, insurer_note=other, notes=PRIVATE).status_code, 302)
        second.refresh_from_db()
        individual = fixtures.pdf_text(render_application_pdf(second))
        self.assertNotIn(PUBLIC, individual)
        self.assertIn(other, individual)
        for source in first, second:
            batch = fixtures.pdf_text(render_application_pdf(source, batch=True))
            self.assertIn('Объект № 1. ' + PUBLIC, batch)
            self.assertIn('Объект № 2. ' + other, batch)
            self.assertNotIn(PRIVATE, batch)
            self.client.post(self.url('generate_email', source))
            source.refresh_from_db()
            self.assertIn(f'объект № {source.item_no}', source.email_body)
            self.assertIn(source.insurer_note, source.email_body)
            self.assertNotIn(PRIVATE, source.email_body)
        self.edit(second, insurer_note='', notes=PRIVATE)
        second.refresh_from_db()
        batch = fixtures.pdf_text(render_application_pdf(second, batch=True))
        self.assertIn('Объект № 1. ' + PUBLIC, batch)
        self.assertNotIn(other, batch)

    def test_legacy_snapshot_and_manual_edits(self):
        source = InsuranceRequest.objects.create(**fixtures.example(
            status='email_generated', email_subject='Тема', email_body='Ручной текст',
            additional_data={'email_quote_terms': {'is_attachment_equipment': False, 'insured_party': 'lessee'}},
        ))
        self.assertEqual(self.edit(source, notes=PRIVATE).status_code, 302)
        source.refresh_from_db()
        self.assertNotIn('email_update_required', source.additional_data)
        self.assertEqual(self.edit(source, notes=PRIVATE, insurer_note=PUBLIC).status_code, 302)
        source.refresh_from_db()
        self.assertTrue(source.additional_data['email_update_required'])
        self.assertEqual(source.email_body, 'Ручной текст')
        self.assertEqual(self.client.post(self.url('send_email', source)).status_code, 409)
        generate = self.url('generate_email', source)
        self.assertEqual(self.client.post(generate).status_code, 409)
        confirm = self.client.get(generate)
        self.assertContains(confirm, PUBLIC)
        self.assertContains(confirm, 'Ручной текст')
        self.assertNotContains(confirm, PRIVATE)
        self.client.post(generate, {'confirmed_revision': confirm.context['confirmed_revision']})
        source.refresh_from_db()
        self.assertNotIn('email_update_required', source.additional_data)
        self.assertIn(PUBLIC, source.email_body)
        self.edit(source, insurer_note='', notes=PRIVATE)
        source.refresh_from_db()
        self.assertTrue(source.additional_data['email_update_required'])
        self.assertIn(PUBLIC, source.email_body)
        self.assertNotIn(PUBLIC, fixtures.pdf_text(render_application_pdf(source)))

    def test_plain_text_and_long_note(self):
        source = InsuranceRequest(**fixtures.example(notes=PRIVATE, insurer_note='Цена < 100 & НДС\n' + PUBLIC))
        generator = EmailTemplateGenerator()
        body = generator.generate_email_body(source.to_dict())
        self.assertIn(source.insurer_note, body)
        self.assertLess(body.index(PUBLIC), body.index('Необходимый период'))
        self.assertNotIn(PRIVATE, body)
        pdf = PdfReader(BytesIO(render_application_pdf(source)))
        self.assertEqual(len(pdf.pages), 1)
        self.assertIn('Цена < 100 & НДС', pdf.pages[0].extract_text())
        source.insurer_note = 'Комментарий ' * 165 + 'Последняя строка'
        self.assertIn('Последняя строка', fixtures.pdf_text(render_application_pdf(source)))
        source.insurer_note = ''
        self.assertNotIn('ПРИМЕЧАНИЕ К ЗАЯВКЕ', fixtures.pdf_text(render_application_pdf(source)))
        self.assertNotIn('Примечание к заявке', generator.generate_email_body(source.to_dict()))


class InsurerNoteMigrationTests(TransactionTestCase):
    def test_existing_private_notes_are_never_published(self):
        executor = MigrationExecutor(connection)
        before = [('insurance_requests', '0055_attachment_equipment')]
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        executor.migrate(before)
        old = executor.loader.project_state(before).apps.get_model('insurance_requests', 'InsuranceRequest')
        saved = old.objects.create(**fixtures.example(notes=PRIVATE, email_body='Сохранённый текст'))
        MigrationExecutor(connection).migrate(latest)
        current = InsuranceRequest.objects.get(pk=saved.pk)
        self.assertEqual((current.notes, current.insurer_note, current.email_body), (PRIVATE, '', 'Сохранённый текст'))
