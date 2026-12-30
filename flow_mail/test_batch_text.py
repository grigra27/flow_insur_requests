from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from django.test import SimpleTestCase

from core.templates import EmailTemplateGenerator
from insurance_requests.models import InsuranceRequest

from .composer import checked_text, text_for


class BatchTextTests(SimpleTestCase):
    def setUp(self):
        batch = uuid4()
        self.items = [
            InsuranceRequest(
                source_batch_id=batch, item_no=n, item_count=2, source_object_count=n,
                dfa_number='ДФА-001', branch='Казань', brand='DemoMill', model='M41',
                client_name='Учебная компания', insurance_type='страхование имущества',
                insurance_period='1 год', notes='Внутренняя заметка',
                response_deadline=datetime(2027, 1, 12, 11, tzinfo=timezone.utc),
                rnpk_request_mode='required', has_construction_work=True,
            ) for n in (1, 2)
        ]

    def test_common_uses_numbered_files_and_preserves_terms_and_shared_note(self):
        note = 'Без изменений в приложенном шаблоне ответа.\nОставьте файл «Ответ страховщика».'
        for item in self.items:
            item.insurer_note = note
        subject, body = text_for(self.items, 'quote')
        self.assertEqual(subject, 'Заявка на партию · ДФА-001 · 2 поз.')
        self.assertIn('отдельный шаблон Excel для каждого объекта', body)
        self.assertIn('\n\nОбъект № 1 — DemoMill M41, 1 ед.\nОбъект № 2 — DemoMill M41, 2 ед.', body)
        self.assertEqual(body.count(note), 1)
        self.assertEqual(body.count('Как заполнить шаблоны ответа'), 1)
        self.assertIn('\n\nПримечание к заявке\n' + note + '\n\n', body)
        self.assertNotIn('Внутренняя заметка', body)
        self.assertNotIn('в приложенном шаблоне ответа', body.replace(note, ''))
        self.assertNotIn('файл «Ответ страховщика»', body.replace(note, ''))
        for part in ('санкций', 'Бой стекол', 'повреждения животными', 'Риски РНПК', 'блок «СМР»',
                     'территориальные ограничения', 'за каждый период страхования (по годам)',
                     '«ЗАПОЛНИТЕ»', 'осмотра предмета лизинга', 'без формул', 'обязательных блоков',
                     'по страховым суммам и страховым премиям по годам до 14:00 12.01.2027'):
            self.assertIn(part, body)

    def test_object_notes_stay_with_the_correct_item_and_special_terms_are_preserved(self):
        for item in self.items:
            item.insurance_type = 'страхование спецтехники'
            item.is_pledged_property = True
            item.insurer_note = f'Условие {item.item_no}'
        _, body = text_for(self.items, 'update')
        self.assertIn('Направляем актуальные условия.', body)
        self.assertIn('Примечание к объекту № 1\nУсловие 1\nОбъект № 2', body)
        self.assertIn('Примечание к объекту № 2\nУсловие 2', body)
        self.assertIn('осмотра залогового имущества', body)
        self.assertIn('блок «Монтаж/демонтаж спецтехники» в каждом шаблоне ответа', body)
        self.assertNotIn('«Ответ страховщика»', body)

    def test_seized_and_attachment_specific_wording(self):
        for item in self.items:
            item.is_seized_property = True
            item.is_attachment_equipment = True
        _, body = text_for(self.items, 'quote')
        self.assertIn('осмотра изъятого имущества', body)
        self.assertIn('в поле «Примечание» каждого шаблона ответа', body)
        self.assertNotIn('осмотра предмета лизинга', body)

    def test_long_batch_subject_keeps_dfa_position_and_period_on_update(self):
        item = self.items[0]
        item.dfa_number = 'Д' * 100
        item.branch = 'К' * 255
        item.model = 'М' * 80
        item.is_pledged_property = item.is_attachment_equipment = True
        item.item_no = item.item_count = 2147483647
        item.insurance_period = 'на весь срок лизинга'
        subject, _ = checked_text(*text_for([item], 'update'))
        self.assertLessEqual(len(subject), 255)
        self.assertIn(item.dfa_number, subject)
        self.assertIn('объект 2147483647 из 2147483647', subject)
        self.assertIn('DemoMill', subject)
        self.assertTrue(subject.endswith(item.insurance_period))

    def test_separate_same_models_are_distinct_in_card_and_composer(self):
        for index, item in enumerate(self.items, 1):
            subject, body = text_for([item], 'quote')
            self.assertEqual(subject, EmailTemplateGenerator().generate_subject(item.to_dict()))
            self.assertIn(f'ДФА-001 · объект {index} из 2 - Казань - DemoMill M41', subject)
            self.assertIn('файл Excel с номером объекта', body)
            self.assertNotIn('Как заполнить шаблоны ответа', body)
            self.assertNotIn('«Ответ страховщика»', body)
            item.branch = 'Я' * 255
            subject, _ = checked_text(*text_for([item], 'update'))
            self.assertIn(f'объект {index} из 2', subject)
            self.assertIn('DemoMill M41', subject)

    def test_single_saved_and_retry_text_are_not_rewritten(self):
        item = self.items[0]
        saved = ('Согласованная тема', 'Текст сотрудника, файл «Ответ страховщика»')
        item.email_subject, item.email_body = saved
        self.assertEqual(text_for([item], 'quote'), saved)
        previous = SimpleNamespace(content={'subject': saved[0], 'body': saved[1]})
        self.assertEqual(text_for(self.items, 'retry', previous), saved)
        item.email_subject = item.email_body = ''
        item.item_no = item.item_count = item.source_batch_id = None
        subject, body = text_for([item], 'quote')
        self.assertEqual(subject, 'заявка ДФА-001 - Казань - DemoMill M41 - 1 год')
        self.assertIn('файл «Ответ страховщика»', body)
