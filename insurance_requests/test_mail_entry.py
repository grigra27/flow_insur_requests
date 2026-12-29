"""Staff card → letter. No real mail client or recipient data."""
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import Group, User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from flow_mail.models import Dispatch, ExternalMark, SavedEdit
from summaries.models import InsuranceSummary
from .models import InsuranceRequest


@override_settings(FLOW_MAIL_ENABLED=True, FLOW_MAIL_SEND_ENABLED=False, RESPONSE_TEMPLATE_V2_FOR_ALL=True)
class MailEntryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user('staff-preview')
        cls.user.groups.add(Group.objects.get_or_create(name='Пользователи')[0])
        cls.source = InsuranceRequest.objects.create(
            client_name='Учебная заявка', inn='1234567890', insurance_type='страхование имущества',
            insurance_period='1 год', branch='Казань', dfa_number='УЧ-101', status='uploaded',
            insurer_note='Условия для страховщика', notes='Внутреннее примечание',
        )

    def setUp(self):
        self.client.force_login(self.user)
        # Replacing HTTP, rather than the editor, exercises the production ACL and template.
        client = patch('flow_mail.policy.MailClient', autospec=True)
        self.api = client.start().return_value
        self.addCleanup(client.stop)
        self.api.resolve.return_value = {
            'routing_state': 'no_rule', 'to': [], 'cc': [], 'route_revision': 'test', 'contacts': [],
        }

    def url(self, name, source=None):
        return reverse('insurance_requests:' + name, args=[(source or self.source).pk])

    def editor(self):
        return reverse('flow_mail:editor', args=[self.source.pk])

    def status(self, **options):
        return self.client.post(self.url('change_request_status'), {'status': 'email_generated', **options},
                                HTTP_X_REQUESTED_WITH='XMLHttpRequest')

    def assert_no_dispatch(self):
        for model in (Dispatch, SavedEdit, ExternalMark, InsuranceSummary):
            self.assertFalse(model.objects.exists())
        self.api.confirm.assert_not_called()
        self.api.upload.assert_not_called()
        self.api.draft.assert_not_called()

    def test_initial_generation_and_saved_card_link(self):
        card = self.client.get(self.url('request_detail'))
        self.assertContains(card, f'action="{self.url("generate_email")}" method="post"', count=1)
        self.assertContains(card, 'История писем', count=1)
        self.assertContains(card, 'предпросмотр без отправки')
        self.assertNotContains(card, f'href="{self.editor()}"')
        result = self.client.post(self.url('generate_email'))
        self.assertRedirects(result, self.editor())
        self.source.refresh_from_db()
        self.assertEqual(self.source.status, 'email_generated')
        self.assertIn(self.source.insurer_note, self.source.email_body)
        self.assertNotIn(self.source.notes, self.source.email_body)
        card = self.client.get(self.url('request_detail'))
        self.assertContains(card, f'href="{self.editor()}"', count=1)
        self.assertContains(card, 'Подготовить письма', count=1)
        self.assertContains(card, 'data-copy-source="rq-email-body"')
        self.assertNotContains(card, self.url('preview_email'))
        self.assertRedirects(self.client.get(self.url('preview_email')), self.editor())
        self.assert_no_dispatch()

    def test_status_generates_opens_editor_and_never_sends(self):
        card = self.client.get(self.url('request_detail'))
        self.assertContains(card, 'window.location.assign(data.redirect_url)')
        response = self.status(current_status='uploaded', from_card=1).json()
        self.assertEqual(response['new_status'], 'email_generated')
        self.assertEqual(response['redirect_url'], self.editor())
        self.source.refresh_from_db()
        self.assertTrue(self.source.email_subject)
        self.assertTrue(self.source.email_body)
        self.assertIn('email_requested_risks', self.source.additional_data)
        editor = self.client.get(response['redirect_url'])
        self.assertEqual(editor.status_code, 200)
        self.assertEqual(editor.context['texts'][0]['body'], self.source.email_body)
        self.assert_no_dispatch()

    def test_native_form_and_old_get_are_safe(self):
        for target in ('generate_email', 'preview_email'):
            self.assertRedirects(self.client.get(self.url(target)), self.editor())
        self.source.refresh_from_db()
        self.assertEqual((self.source.email_subject, self.source.email_body, self.source.status), ('', '', 'uploaded'))
        result = self.client.post(self.url('change_request_status'), {
            'from_card': '1', 'current_status': 'uploaded', 'status': 'email_generated',
        })
        self.assertRedirects(result, self.editor())
        self.source.refresh_from_db()
        self.assertTrue(self.source.email_body)
        self.assert_no_dispatch()

    def test_status_fills_missing_values_without_overwriting_any_saved_text(self):
        for subject, body in [('Ручная тема', ''), ('', 'Ручная версия'), ('Тема', 'Текст')]:
            with self.subTest(subject=subject, body=body):
                self.source.email_subject, self.source.email_body = subject, body
                self.source.status = 'uploaded'
                self.source.save()
                self.assertTrue(self.status().json()['success'])
                self.source.refresh_from_db()
                self.assertTrue(self.source.email_subject and self.source.email_body)
                if subject:
                    self.assertEqual(self.source.email_subject, subject)
                if body:
                    self.assertEqual(self.source.email_body, body)
        self.assert_no_dispatch()

    def test_status_does_not_downgrade_after_concurrent_send_or_fail_to_generate(self):
        with patch('insurance_requests.views._generate_email_content', side_effect=ValueError('private')):
            result = self.status()
        self.assertEqual(result.status_code, 409)
        self.assertNotIn('private', result.json()['error'])
        self.source.refresh_from_db()
        self.assertEqual(self.source.status, 'uploaded')
        self.assertFalse(self.source.email_body)
        self.source.status = 'emails_sent'
        self.source.save()
        self.assertEqual(self.status(current_status='uploaded').status_code, 409)
        self.source.refresh_from_db()
        self.assertEqual(self.source.status, 'emails_sent')
        self.assert_no_dispatch()

    def test_stale_requires_new_body_and_latest_revision(self):
        self.source.email_subject = 'Сотрудник'
        self.source.email_body = 'Текст\nс изменениями'
        self.source.additional_data = {'mail_changed_fields': ['branch'], 'email_update_required': True}
        self.source.save()
        url = self.url('preview_email')
        self.assertEqual(self.status().json()['redirect_url'], url)
        self.source.refresh_from_db()
        self.assertEqual(self.source.status, 'uploaded')
        form = self.client.get(url)
        self.assertContains(form, 'Сохранить и продолжить')
        edit = dict(email_subject='Новая тема', email_body=self.source.email_body.replace('\n', '\r\n'))
        self.assertEqual(self.client.post(url, edit).status_code, 409)
        edit['confirmed_revision'] = form.context['confirmed_revision']
        self.assertContains(self.client.post(url, edit), 'Обновите текст')
        self.source.refresh_from_db()
        self.assertTrue(self.source.additional_data['email_update_required'])
        self.assertEqual(self.source.email_subject, 'Сотрудник')
        edit['email_body'] = 'Сверено с новыми условиями'
        self.assertRedirects(self.client.post(url, edit), self.editor())
        conflict = self.client.post(url, dict(edit, email_body='Старая версия из соседней вкладки'))
        self.assertContains(conflict, 'Сейчас в заявке', status_code=409)
        self.assertContains(conflict, 'Старая версия из соседней вкладки', status_code=409)
        self.assertContains(conflict, edit['email_body'], status_code=409)
        self.source.refresh_from_db()
        self.assertNotIn('email_update_required', self.source.additional_data)
        self.assertEqual(self.source.status, 'email_generated')
        self.assertEqual(self.source.email_body, edit['email_body'])
        self.assert_no_dispatch()

    def test_regenerate_existing_letter_needs_explicit_current_revision(self):
        self.source.status = 'emails_sent'
        self.source.email_body = 'Ручные примечания'
        self.source.save()
        url = self.url('generate_email')
        page = self.client.get(url)
        self.assertContains(page, self.source.email_body)
        self.assertContains(page, 'Новый стандартный текст')
        self.assertEqual(self.client.post(url).status_code, 409)
        self.source.email_body = 'Более поздняя редакция'
        self.source.save()
        stale = self.client.post(url, {'confirmed_revision': page.context['confirmed_revision']})
        self.assertContains(stale, self.source.email_body, status_code=409)
        self.assertRedirects(self.client.post(url, {'confirmed_revision': stale.context['confirmed_revision']}),
                             self.editor())
        self.source.refresh_from_db()
        self.assertEqual(self.source.status, 'emails_sent')
        self.assertIn(self.source.insurer_note, self.source.email_body)
        self.assert_no_dispatch()

    def test_batch_targets_current_position_and_explains_how_to_resolve_stale_neighbor(self):
        self.source.source_batch_id, self.source.item_count, self.source.item_no = uuid4(), 2, 2
        self.source.save()
        other = InsuranceRequest.objects.get(pk=self.source.pk)
        other.pk, other.item_no, other._state.adding = None, 1, True
        other.email_body = 'Не трогать'
        other.additional_data = {'email_update_required': True}
        other.save()
        expected = self.editor() + '?mode=single'
        self.assertEqual(self.status().json()['redirect_url'], expected)
        card = self.client.get(self.url('request_detail'))
        self.assertContains(card, f'href="{expected}"', count=1)
        self.assertContains(card, self.url('preview_email', other), count=1)
        self.assertEqual(self.client.get(expected).context['mode'], 'single')
        other.refresh_from_db()
        self.assertEqual(other.email_body, 'Не трогать')
        self.assertEqual(other.status, 'uploaded')
        self.assert_no_dispatch()

    def test_forbidden_source_invalid_seized_and_csrf(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        for target in ('generate_email', 'change_request_status'):
            self.assertEqual(strict.post(self.url(target), {'status': 'email_generated'}).status_code, 403)
        with self.settings(FLOW_MAIL_OBJECT_ACCESS=lambda user, source: False):
            self.assertEqual(self.status().status_code, 403)
            self.assertEqual(self.client.post(self.url('generate_email')).status_code, 403)
        self.source.is_seized_property = True
        self.source.save()
        self.assertEqual(self.status().status_code, 409)
        self.assertRedirects(self.client.post(self.url('generate_email')), self.url('edit_request'),
                             fetch_redirect_response=False)
        self.user.groups.clear()
        self.assertEqual(self.status().status_code, 403)
        self.source.refresh_from_db()
        self.assertFalse(self.source.email_body)
        self.assertEqual(self.source.status, 'uploaded')
        self.assert_no_dispatch()

    @override_settings(FLOW_MAIL_ENABLED=False)
    def test_flag_off_retains_legacy_generation_and_status(self):
        self.assertNotIn('redirect_url', self.status().json())
        self.source.refresh_from_db()
        self.assertFalse(self.source.email_body)
        self.assertRedirects(self.client.get(self.url('generate_email')), self.url('request_detail'))
        self.assertContains(self.client.get(self.url('preview_email')), 'Редактирование письма')
        self.assertNotContains(self.client.get(self.url('request_detail')), self.editor())
        self.assert_no_dispatch()
