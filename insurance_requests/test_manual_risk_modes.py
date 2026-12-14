import uuid

from django.contrib.auth.models import Group, User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from .forms import InsuranceRequestForm
from .models import InsuranceRequest, RequestFieldEdit


class RiskRequestModeModelTests(TestCase):
    def test_new_request_defaults_and_to_dict(self):
        request = InsuranceRequest.objects.create(client_name='ООО Тест', inn='1234567890')
        self.assertEqual(request.rnpk_request_mode, 'auto')
        self.assertEqual(request.osvr_request_mode, 'auto')
        data = request.to_dict()
        self.assertEqual(data['rnpk_request_mode'], 'auto')
        self.assertEqual(data['osvr_request_mode'], 'auto')
        self.assertEqual(data['created_at'], request.created_at)

    def test_invalid_mode_rejected_by_model_and_form(self):
        request = InsuranceRequest(client_name='ООО Тест', inn='1234567890', rnpk_request_mode='unknown')
        with self.assertRaises(ValidationError):
            request.full_clean()
        form = InsuranceRequestForm(data={'rnpk_request_mode': 'unknown'}, instance=request)
        self.assertIn('rnpk_request_mode', form.errors)


class RiskRequestModeViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user('risk-staff', password='p')
        cls.user.groups.add(Group.objects.get_or_create(name='Пользователи')[0])
        cls.request_obj = InsuranceRequest.objects.create(
            client_name='ООО Тест', inn='1234567890', dfa_number='ДФА-1', branch='Москва',
            insurance_type='КАСКО', insurance_period='1 год', created_by=cls.user,
        )

    def setUp(self):
        self.client.force_login(self.user)

    def _payload(self, **changes):
        data = {
            'client_name': self.request_obj.client_name,
            'inn': self.request_obj.inn,
            'insurance_type': self.request_obj.insurance_type,
            'insurance_period': self.request_obj.insurance_period,
            'object_description': self.request_obj.object_description,
            'dfa_number': self.request_obj.dfa_number,
            'branch': self.request_obj.branch,
            'deal_status': self.request_obj.deal_status,
            'franchise_type': self.request_obj.franchise_type,
            'franchise_amounts': '',
            'franchise_unit': self.request_obj.franchise_unit,
            'source_object_count': self.request_obj.source_object_count,
            'acquisition_cost_currency': self.request_obj.acquisition_cost_currency or '',
            'rnpk_request_mode': self.request_obj.rnpk_request_mode,
            'osvr_request_mode': self.request_obj.osvr_request_mode,
        }
        data.update(changes)
        return data

    def _edit(self, **changes):
        response = self.client.post(
            reverse('insurance_requests:edit_request', args=[self.request_obj.pk]),
            self._payload(**changes), follow=True,
        )
        if response.context and response.context.get('form') is not None:
            self.assertFalse(response.context['form'].errors, response.context['form'].errors)
        return response

    def test_form_and_card_show_effective_states(self):
        response = self.client.get(reverse('insurance_requests:edit_request', args=[self.request_obj.pk]))
        self.assertContains(response, 'data-risk-mode="rnpk"')
        self.assertContains(response, 'data-risk-mode="osvr"')
        self.assertContains(response, 'Не запрашивается автоматически: КАСКО')
        self.assertContains(response, 'risk-auto-matrix')
        self.assertIn('КАСКО|Москва', response.context['risk_auto_matrix'])
        self.assertFalse(response.context['risk_auto_matrix']['КАСКО|Москва']['rnpk']['required'])

        self._edit(rnpk_request_mode='required', osvr_request_mode='required')
        self.request_obj.refresh_from_db()
        self.assertEqual(self.request_obj.rnpk_request_mode, 'required')
        self.assertEqual(self.request_obj.osvr_request_mode, 'required')
        card = self.client.get(reverse('insurance_requests:request_detail', args=[self.request_obj.pk]))
        self.assertContains(card, 'Запрашивается по решению сотрудника', count=2)
        self.assertContains(card, 'Будет запрошено', count=2)

    def test_audit_records_mode_but_parser_statistics_do_not(self):
        from easyaudit.models import CRUDEvent

        with self.captureOnCommitCallbacks(execute=True):
            response = self._edit(rnpk_request_mode='required')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(RequestFieldEdit.objects.exists())
        event = CRUDEvent.objects.filter(object_id=str(self.request_obj.pk), event_type=CRUDEvent.UPDATE).latest('datetime')
        self.assertEqual(event.user, self.user)
        self.assertIn('rnpk_request_mode', event.changed_fields)

    def test_existing_email_is_not_rewritten_and_sent_status_is_kept(self):
        self.request_obj.email_subject = 'Ручная тема'
        self.request_obj.email_body = 'Ручной текст с индивидуальными условиями'
        self.request_obj.status = 'emails_sent'
        self.request_obj.save()

        response = self._edit(rnpk_request_mode='required', osvr_request_mode='required')
        self.request_obj.refresh_from_db()
        self.assertEqual(self.request_obj.email_body, 'Ручной текст с индивидуальными условиями')
        self.assertTrue(self.request_obj.additional_data['email_update_required'])
        self.assertContains(response, 'Изменились условия запроса страховщикам')
        self.assertContains(response, 'ранее были отправлены запросы страховщикам')

        card = self.client.get(reverse('insurance_requests:request_detail', args=[self.request_obj.pk]))
        self.assertContains(card, 'Актуализировать')
        confirm = self.client.get(reverse('insurance_requests:generate_email', args=[self.request_obj.pk]))
        self.request_obj.refresh_from_db()
        self.assertEqual(self.request_obj.email_body, 'Ручной текст с индивидуальными условиями')
        self.assertContains(confirm, 'ручные правки, будут заменены')

        self.client.post(reverse('insurance_requests:generate_email', args=[self.request_obj.pk]))
        self.request_obj.refresh_from_db()
        self.assertEqual(self.request_obj.status, 'emails_sent')
        self.assertNotEqual(self.request_obj.email_body, 'Ручной текст с индивидуальными условиями')
        self.assertNotIn('email_update_required', self.request_obj.additional_data)
        self.assertEqual(self.request_obj.additional_data['email_requested_risks'], {'rnpk': True, 'osvr': True})

    def test_equivalent_mode_change_does_not_require_email_update(self):
        self.request_obj.email_body = 'Стандартное письмо'
        self.request_obj.save()
        self._edit(rnpk_request_mode='disabled', osvr_request_mode='disabled')
        self.request_obj.refresh_from_db()
        self.assertNotIn('email_update_required', self.request_obj.additional_data)

    def test_return_to_generated_risks_clears_warning_without_rewriting_email(self):
        self.client.get(reverse('insurance_requests:generate_email', args=[self.request_obj.pk]))
        self.request_obj.refresh_from_db()
        generated = self.request_obj.email_body
        self.assertEqual(self.request_obj.additional_data['email_requested_risks'], {'rnpk': False, 'osvr': False})

        self._edit(rnpk_request_mode='required')
        self.request_obj.refresh_from_db()
        self.assertTrue(self.request_obj.additional_data['email_update_required'])
        self.assertEqual(self.request_obj.email_body, generated)

        response = self._edit(rnpk_request_mode='auto')
        self.request_obj.refresh_from_db()
        self.assertNotIn('email_update_required', self.request_obj.additional_data)
        self.assertEqual(self.request_obj.email_body, generated)
        self.assertNotContains(response, 'Изменились условия запроса страховщикам')

    def test_manual_email_save_resolves_persistent_warning(self):
        self.request_obj.email_body = 'Старый текст'
        self.request_obj.additional_data = {'email_update_required': True}
        self.request_obj.save()
        response = self.client.post(
            reverse('insurance_requests:preview_email', args=[self.request_obj.pk]),
            {'email_subject': 'Тема', 'email_body': 'Проверенный и дополненный текст'}, follow=True,
        )
        self.request_obj.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.request_obj.email_body, 'Проверенный и дополненный текст')
        self.assertNotIn('email_update_required', self.request_obj.additional_data)
        self.assertEqual(self.request_obj.additional_data['email_requested_risks'], {'rnpk': False, 'osvr': False})

    def test_changing_pledge_terms_marks_sent_email_and_preserves_manual_text(self):
        obj = self.request_obj
        obj.insured_party = 'lessor'
        obj.status = 'emails_sent'
        obj.email_body = 'Условия, добавленные сотрудником'
        obj.email_subject = 'Ручная тема'
        obj.dfa_number += ' залог'
        obj.save()
        response = self._edit(
            dfa_number='ДФА-1', is_pledged_property='on', insured_party='lessor',
            request_insurance_sum_from_insurers='on',
        )
        obj.refresh_from_db()
        self.assertEqual(obj.dfa_number, 'ДФА-1')
        self.assertEqual(obj.insured_party, 'lessor')
        self.assertEqual(obj.insurance_period, '1 год')
        self.assertTrue(obj.additional_data['email_update_required'])
        self.assertEqual(obj.email_subject, 'Ручная тема')
        self.assertEqual(obj.email_body, 'Условия, добавленные сотрудником')
        self.assertContains(response, 'Направьте актуализированное письмо и документы')

        url = reverse('insurance_requests:preview_email', args=[obj.pk])
        self.client.post(url, {'email_subject': 'Тема', 'email_body': 'Ручной текст после проверки'})
        for changes in (
            {'insured_party': 'lessee'},
            {'pledge_owner_name': 'ООО Будущий собственник'},
            {'insurance_period': 'на весь срок лизинга'},
            {'client_name': 'ООО Новый собственник'},
            {'dfa_number': 'ДФА-2'},
            {'request_insurance_sum_from_insurers': ''},
        ):
            with self.subTest(changes=changes):
                self._edit(**{
                    'is_pledged_property': 'on', 'insured_party': 'lessor',
                    'request_insurance_sum_from_insurers': 'on', **changes,
                })
                obj.refresh_from_db()
                self.assertTrue(obj.additional_data['email_update_required'])
                self.assertEqual(obj.email_body, 'Ручной текст после проверки')
                self._edit(
                    is_pledged_property='on', insured_party='lessor', request_insurance_sum_from_insurers='on',
                    dfa_number='ДФА-1', client_name='ООО Тест', insurance_period='1 год',
                )
                obj.refresh_from_db()
                self.assertNotIn('email_update_required', obj.additional_data)
        self._edit(insured_party='lessor', request_insurance_sum_from_insurers='on')
        obj.refresh_from_db()
        self.assertFalse(obj.is_pledged_property)
        self.assertFalse(obj.request_insurance_sum_from_insurers)
        self.assertEqual(obj.insured_party, 'lessor')
        self.assertEqual(obj.status, 'emails_sent')
        self.assertTrue(obj.additional_data['email_update_required'])

    def test_pledge_owner_edit_and_email_replacement_require_review_of_current_version(self):
        obj = self.request_obj
        detail = self._edit(
            is_pledged_property='on', insured_party='lessee', pledge_owner_name='ООО Новый собственник',
        )
        self.assertContains(detail, 'Собственник на начало страхования')
        self.assertContains(detail, 'ООО Новый собственник')
        obj.refresh_from_db()
        self.assertEqual(obj.client_name, 'ООО Тест')
        self.assertEqual(obj.pledge_owner, 'ООО Новый собственник')
        self.assertEqual(obj.pledge_policyholder, 'ООО Тест')
        manual = reverse('insurance_requests:preview_email', args=[obj.pk])
        self.client.post(manual, {'email_subject': 'Тема', 'email_body': 'Договоры ТС-01 и ТС-02. Идёт выкуп.'})

        generate = reverse('insurance_requests:generate_email', args=[obj.pk])
        comparison = self.client.get(generate)
        self.assertContains(comparison, 'Договоры ТС-01 и ТС-02. Идёт выкуп.')
        self.assertContains(comparison, 'Собственник на начало страхования — ООО Новый собственник.')
        self.assertContains(comparison, 'Страхователь — ООО Тест.')
        self.assertEqual(self.client.post(generate).status_code, 409)

        self.client.post(manual, {'email_subject': 'Тема', 'email_body': 'Новое уточнение о выкупе.'})
        stale = self.client.post(generate, {'confirmed_revision': comparison.context['confirmed_revision']})
        self.assertContains(stale, 'Новое уточнение о выкупе.', status_code=409)
        obj.refresh_from_db()
        self.assertEqual(obj.email_body, 'Новое уточнение о выкупе.')
        confirmed = self.client.post(generate, {'confirmed_revision': stale.context['confirmed_revision']})
        self.assertEqual(confirmed.status_code, 302)
        obj.refresh_from_db()
        self.assertIn('Собственник на начало страхования — ООО Новый собственник.', obj.email_body)

    def test_batch_siblings_keep_independent_modes(self):
        batch_id = uuid.uuid4()
        sibling = InsuranceRequest.objects.create(
            client_name=self.request_obj.client_name, inn=self.request_obj.inn,
            source_batch_id=batch_id, item_no=2, item_count=2,
            insurance_type='КАСКО', branch='Москва',
        )
        self.request_obj.source_batch_id = batch_id
        self.request_obj.item_no = 1
        self.request_obj.item_count = 2
        self.request_obj.rnpk_request_mode = 'required'
        self.request_obj.save()
        sibling.refresh_from_db()
        self.assertEqual(sibling.rnpk_request_mode, 'auto')
        self.assertEqual(sibling.osvr_request_mode, 'auto')
