"""Staff navigation and local company marks. Never use the real mail executor."""
from datetime import timedelta

from django.templatetags.static import static
from django.test import override_settings
from django.utils import timezone

from summaries.models import InsuranceSummary
from summaries.services.insurer_logos import clear_cache

from .test_workflow import WorkflowFixture


@override_settings(FLOW_MAIL_OWNER_ONLY=False)
class StaffMailUITests(WorkflowFixture):
    def test_logos_survive_the_transition_to_stored_company_names(self):
        clear_cache()
        self.addCleanup(clear_cache)
        company = self.companies[0]
        company.logo_code = 'alfa'
        company.display_name = 'Название для сотрудников'
        company.save()
        company.companymapping_set.get().save()
        logo = static('img/insurers/alfa.png')
        editor = self.client.get(self.path('editor'))
        self.assertContains(editor, logo)
        self.assertContains(editor, 'data-letter="Б"')
        group = self.prepare()
        for url in (self.path('detail', group.pk), self.path('history')):
            page = self.client.get(url)
            self.assertContains(page, logo)
            self.assertContains(page, company.display_name)
        self.assertFalse(self.api.confirmed)

    @override_settings(FLOW_MAIL_REVIEW_REQUIRED=True)
    def test_manual_staff_mode_and_choice_explanations(self):
        editor = self.client.get(self.path('editor'))
        for label in ('Новое письмо', 'Повторная отправка', 'Изменение условий',
                      'Напоминание', 'Повтор после отказа', 'История писем'):
            self.assertContains(editor, label)
        self.assertContains(editor, 'rows="19"')
        self.assertContains(editor, 'rows="13"')
        self.assertContains(editor, 'Развернуть текст')
        self.assertContains(editor, 'Реальная отправка')
        self.assertNotContains(editor, 'recipient2000@example.invalid')
        self.assertNotContains(editor, '<datalist')
        self.assertNotContains(editor, 'value="confirm"')
        self.assertFalse(self.api.confirmed)

    def test_reminder_link_requires_open_summary_and_expired_deadline(self):
        url = self.path('editor')
        reminder = f'href="{url}?kind=reminder"'
        self.assertNotContains(self.client.get(url), reminder)
        summary = InsuranceSummary.objects.create(request=self.source)
        self.assertContains(self.client.get(url), reminder)
        self.source.response_deadline = timezone.now() + timedelta(hours=1)
        self.source.save()
        self.assertNotContains(self.client.get(url), reminder)
        self.source.response_deadline = timezone.now() - timedelta(hours=1)
        self.source.save()
        summary.status = 'ready'
        summary.save()
        self.assertNotContains(self.client.get(url), reminder)
        self.assertFalse(self.api.confirmed)
