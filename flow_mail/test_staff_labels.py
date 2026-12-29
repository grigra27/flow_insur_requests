"""Visible message states in Flow. The fixture uses only the in-memory test executor."""
from datetime import timedelta

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from . import ledger
from .models import Decision, SavedEdit
from .test_workflow import WorkflowFixture


@override_settings(FLOW_MAIL_OWNER_ONLY=False)
class StaffMailLabelTests(WorkflowFixture):
    def test_history_labels_expired_reviews_and_archived_changes(self):
        self.user.first_name = 'Сотрудник'
        self.user.last_name = 'Проверяющий'
        self.user.save()
        group = self.prepare()
        group.expires_at = timezone.now() - timedelta(minutes=1)
        group.save(update_fields=['expires_at'])
        for company, reason in zip(self.companies, ('accepted', 'superseded')):
            Decision.objects.create(request_id=self.source.pk, company=company,
                                    closed_at=timezone.now(), reason=reason)
        SavedEdit.objects.create(actor_id=self.user.pk, origin_id=self.source.pk, mode='single',
                                 item_ids=[self.source.pk], fields=dict(kind='resend', reason='not_received'))
        page = self.client.get(self.path('history'))
        for label in ('Сотрудник Проверяющий', 'Срок истёк', 'Новые условия отправлены',
                      'Условия изменились ещё раз', 'письмо не получили'):
            self.assertContains(page, label)
        for code in ('not_received', 'superseded', '· accepted', 'сотрудник №'):
            self.assertNotContains(page, code)

    def test_accepted_is_sent_on_each_screen_without_promising_delivery(self):
        letter = self.accepted()
        urls = (
            self.path('detail', letter.dispatch_id), self.path('history'),
            reverse('insurance_requests:request_detail', args=[self.source.pk]),
        )
        for url in urls:
            with self.subTest(url=url):
                page = self.client.get(url)
                self.assertContains(page, 'Отправлено')
                for technical in ('SMTP', 'Реальная отправка', 'Номер операции', 'Доставлено'):
                    self.assertNotContains(page, technical)
        self.assertEqual(letter.state, 'accepted')

    def result_page(self, state, recipient, code, reason, copy='not_sent'):
        letter = self.confirm(self.prepare()).letters.get()
        result = self.api.operation(str(letter.pk))
        result.update(state=state, reason_code=reason, copy_status=copy)
        result['recipients'][0].update(state=recipient, code=code)
        ledger.observe(letter.pk, result)
        response = self.client.get(self.path('detail', letter.dispatch_id))
        self.assertEqual(response.status_code, 200)
        text = strip_tags(response.content.decode())
        self.assertNotIn('SMTP', text)
        self.assertNotIn(reason, text)
        return text

    def test_address_rejection_is_distinct_from_unavailable_mail(self):
        text = self.result_page('failed', 'rejected', 551, 'no_primary_recipient')
        self.assertIn('Все адреса в поле «Кому» отклонены', text)
        self.assertIn('Отклонено', text)
        self.assertNotIn('Отклонено 551', text)

    def test_connection_issue_does_not_blame_the_recipient(self):
        text = self.result_page('failed', 'not_sent', 0, 'smtp_unavailable')
        self.assertIn('Не удалось подключиться к почте', text)
        self.assertNotIn('Отклонено', text)

    def test_uncertain_result_is_not_a_failure_or_an_invitation_to_retry(self):
        text = self.result_page('unknown', 'unknown', 0, 'no_final_response', copy='unknown')
        self.assertIn('Нужна проверка', text)
        self.assertIn('Повтор заблокирован', text)
        self.assertNotIn('Подготовить повтор', text)
        self.assertNotIn('Не отправлено', text)

    def test_bcc_problem_does_not_suggest_repeating_the_primary_send(self):
        text = self.result_page('accepted', 'accepted', 250, 'copy_refused', copy='rejected')
        self.assertIn('Скрытая копия · отклонена', text)
        self.assertIn('Письмо отправлено основным получателям', text)
        self.assertNotIn('Подготовить повтор', text)
