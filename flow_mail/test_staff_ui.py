"""Staff navigation and local company marks. Never use the real mail executor."""
from datetime import timedelta

from django.templatetags.static import static
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from summaries.models import InsuranceSummary
from summaries.services.insurer_logos import clear_cache

from .test_workflow import WorkflowFixture


@override_settings(FLOW_MAIL_OWNER_ONLY=False)
class StaffMailUITests(WorkflowFixture):
    def test_card_shortcut_points_to_existing_section_only_for_mail_editor(self):
        url = reverse('insurance_requests:request_detail', args=[self.source.pk])
        page = self.client.get(url)
        self.assertContains(page, 'href="#request-mail"')
        self.assertContains(page, 'id="request-mail"')
        with self.settings(FLOW_MAIL_ENABLED=False):
            self.assertNotContains(self.client.get(url), 'href="#request-mail"')
        self.assertFalse(self.api.confirmed)

    def test_no_updates_offers_next_action_instead_of_disabled_form(self):
        url = self.path('editor')
        page = self.client.get(url, {'kind': 'update'})
        self.assertContains(page, 'Нет доступных компаний')
        self.assertContains(page, 'Подготовить новое письмо')
        self.assertNotContains(page, 'id="mail-editor"')
        self.assertNotContains(page, 'Выберите СК')
        self.accepted()
        page = self.client.get(url, {'kind': 'update'})
        self.assertContains(page, 'Перейти к повторной отправке')
        self.assertNotContains(page, 'id="select-ready"')
        self.assertContains(self.client.get(url, {'kind': 'resend'}), 'id="mail-editor"')

    def test_history_distinguishes_companies_and_escapes_subjects(self):
        group = self.prepare(count=2)
        letter = group.letters.order_by('company_id').first()
        letter.content['manifest']['subject'] = 'Запрос <первый>'
        letter.save(update_fields=['content'])
        page = self.client.get(self.path('history'))
        self.assertContains(page, 'Запрос &lt;первый&gt;')
        for item in group.letters.all():
            self.assertContains(page, f'#letter-{item.pk}')
            self.assertContains(page, item.content['manifest']['to'][0])
        self.assertNotContains(page, 'Код запроса ZS-')
        self.assertFalse(self.api.confirmed)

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
    def test_staff_address_book_and_choice_explanations(self):
        editor = self.client.get(self.path('editor'))
        for label in ('Новое письмо', 'Повторная отправка', 'Изменение условий',
                      'Напоминание', 'Повтор после ошибки', 'История писем'):
            self.assertContains(editor, label)
        self.assertContains(editor, 'rows="19"')
        self.assertContains(editor, 'rows="13"')
        self.assertContains(editor, 'Развернуть текст')
        self.assertNotContains(editor, 'Реальная отправка')
        self.assertContains(editor, 'recipient2000@example.invalid')
        self.assertContains(editor, '<datalist')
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
