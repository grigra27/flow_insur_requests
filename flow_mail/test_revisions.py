"""Version and rejection boundaries with the in-memory synthetic executor."""
from datetime import timedelta

from django.urls import reverse
from django.utils.datastructures import MultiValueDict

from insurance_requests.forms import InsuranceRequestForm
from summaries.models import InsuranceSummary

from . import composer, dispatch, ledger, policy
from .models import ExternalMark
from .test_workflow import WorkflowFixture


class EditRevisionTests(WorkflowFixture):
    def setUp(self):
        super().setUp()
        self.source.response_deadline = self.source.response_deadline.replace(second=0, microsecond=0)
        self.source.save()

    def edit_form(self, **changes):
        form = InsuranceRequestForm(instance=self.source)
        data = {f.name: value for f in form if (value := f.value()) is not None and value is not False}
        data['response_deadline'] = self.source.response_deadline_moscow.strftime('%Y-%m-%dT%H:%M')
        data.update(changes)
        path = reverse('insurance_requests:edit_request', args=[self.source.pk])
        self.assertEqual(self.client.post(path, data).status_code, 302)
        self.source.refresh_from_db()

    def test_internal_note_keeps_accepted_revision(self):
        first = self.accepted()
        before = policy.snapshot(self.source)
        self.edit_form(notes='Внутренняя заметка', legal_address='', postal_address='  ',
                       business_activity='', guard_conditions='')
        self.assertEqual(self.source.notes, 'Внутренняя заметка')
        self.assertEqual(policy.snapshot(self.source), before)
        self.assertFalse(self.source.additional_data.get('email_update_required'))
        self.assertFalse(ledger.required(self.source, first.company))
        self.assertTrue(self.source.can_create_summary())

    def test_existing_empty_strings_keep_their_revision(self):
        self.source.legal_address = self.source.postal_address = ''
        self.source.business_activity = self.source.guard_conditions = ''
        self.source.save()
        preview = self.prepare()
        before = policy.snapshot(self.source)
        self.edit_form()
        self.assertEqual(policy.snapshot(self.source), before)
        self.confirm(preview)

    def test_history_ignores_only_equivalent_empty_text(self):
        first = self.accepted()
        previous = first.items.get().fields
        current = dict(previous)
        for key in ('legal_address', 'postal_address', 'business_activity', 'guard_conditions'):
            self.assertEqual(previous[key], policy.digest(None))
            current[key] = policy.digest('')
        self.assertEqual(policy.changed_labels(previous, current), '')
        self.assertEqual(policy.changed_labels(current, previous), '')
        current['response_deadline'] = policy.digest(None)
        self.assertEqual(policy.changed_labels(previous, current), 'Срок ответа')
        self.assertEqual(policy.changed_labels({'brand': policy.digest(None)}, {'brand': policy.digest('')}), 'Марка')
        self.assertEqual(policy.changed_labels({}, {'legal_address': policy.digest('')}), 'Юридический адрес')

    def test_stale_preview_still_blocked_when_only_empty_representation_changed(self):
        preview = self.prepare()
        self.source.legal_address = ''
        self.source.save()
        with self.assertRaisesRegex(policy.Invalid, 'Изменилась версия заявки'):
            self.confirm(preview)
        self.assertEqual(self.api.confirmed, [])

    def test_batch_allows_equivalent_empty_fields_but_not_different_addresses(self):
        self.batch(2)
        members = list(type(self.source).objects.order_by('item_no'))
        members[1].postal_address = ''
        policy.check_members(members, 'batch_common')
        members[1].postal_address = 'Учебный адрес'
        with self.assertRaisesRegex(policy.Invalid, 'Почтовый адрес'):
            policy.check_members(members, 'batch_common')

    def test_deadline_change_lists_only_the_deadline(self):
        first = self.accepted()
        new_deadline = self.source.response_deadline_moscow + timedelta(hours=1)
        self.edit_form(response_deadline=new_deadline.strftime('%Y-%m-%dT%H:%M'))
        self.assertEqual(self.source.additional_data['mail_changed_fields'], 'Срок ответа')
        self.assertTrue(ledger.required(self.source, first.company))

    def test_filling_address_and_clearing_guard_conditions_require_review(self):
        self.source.guard_conditions = 'Охраняемая стоянка'
        self.source.save()
        first = self.accepted()
        self.edit_form(legal_address='Учебный адрес', guard_conditions='')
        self.assertEqual(self.source.legal_address, 'Учебный адрес')
        self.assertFalse(self.source.guard_conditions)
        self.assertEqual(self.source.additional_data['mail_changed_fields'],
                         'Условия охраны/хранения, Юридический адрес')
        self.assertTrue(ledger.required(self.source, first.company))


class RevisionTests(WorkflowFixture):
    def test_reminder_leaves_signature_to_executor(self):
        _, body = composer.text_for([self.source], 'reminder')
        self.assertNotIn('Заранее благодарим.', body)
        self.assertIn('Просим сообщить о результате рассмотрения.', body)

    def rejected(self, *, complete=True):
        letter = self.confirm(self.prepare()).letters.get()
        result = self.api.operation(str(letter.pk))
        result.update(state='failed', copy_status='not_sent')
        for recipient in result['recipients']:
            recipient.update(state='rejected', code=550)
        if not complete:
            result['recipients'] = []
        return ledger.observe(letter.pk, result)

    def edit(self):
        before = policy.fields(self.source)
        self.source.insurer_note = 'Уточнённые условия страхования'
        self.source.save()
        ledger.after_edit(self.source, before)
        self.source.refresh_from_db()

    def create_summary(self):
        response = self.client.get(reverse('summaries:create_summary', args=[self.source.pk]))
        self.assertEqual(response.status_code, 302)
        return InsuranceSummary.objects.filter(request=self.source).first()

    def mark_external(self):
        result = self.client.post(reverse('insurance_requests:change_request_status', args=[self.source.pk]),
                                  {'status': 'emails_sent'})
        self.assertTrue(result.json()['success'])
        self.source.refresh_from_db()

    def test_first_refusal_correction_and_unchanged_retry(self):
        first = self.rejected()
        ctx, data = self.draft()
        key = ctx['rows'][0]['variants'][0]['key']
        with self.assertRaisesRegex(policy.Invalid, 'повтор после ошибки'):
            composer.prepare(ctx, self.user, data, MultiValueDict())
        data['override_' + key] = 'Проверено'
        data['to_' + key] = data['to_' + key].upper()
        data['cc_' + key] = 'copy@example.invalid'
        with self.assertRaisesRegex(policy.Invalid, 'повтор после ошибки'):
            composer.prepare(ctx, self.user, data, MultiValueDict())
        retry = self.prepare(kind='retry', previous=first)
        self.assertEqual(retry.letters.get().previous_id, first.pk)
        data['to_' + key] = 'corrected@example.invalid'
        group = self.confirm(composer.prepare(ctx, self.user, data, MultiValueDict()))
        second = group.letters.get()
        self.assertEqual(second.kind, 'quote')
        self.assertEqual(second.content['to'], ['corrected@example.invalid'])
        self.assertIsNone(second.content['previous_operation_id'])
        with self.assertRaises(policy.Invalid):
            self.confirm(retry)
        dispatch.refresh(group)
        self.source.refresh_from_db()
        self.assertTrue(self.source.can_create_summary())
        self.assertEqual(first.state, 'failed')

    def test_new_terms_after_first_refusal(self):
        first = self.rejected()
        self.edit()
        with self.assertRaisesRegex(policy.Invalid, 'Условия изменились'):
            ledger.basis(self.source, first.company, 'retry', first)
        self.source.email_body = 'Текст после проверки новых условий'
        self.source.additional_data.pop('email_update_required')
        self.source.save()
        group = self.confirm(self.prepare())
        second = group.letters.get()
        self.assertEqual(second.content['to'], first.content['to'])
        self.assertNotEqual(second.items.get().terms_revision, first.items.get().terms_revision)
        self.assertEqual(second.kind, 'quote')

    def test_incomplete_refusal_does_not_authorize_a_new_quote(self):
        letter = self.rejected(complete=False)
        with self.assertRaisesRegex(policy.Invalid, 'проверка'):
            ledger.basis(self.source, letter.company, 'quote')

    def test_stale_confirmation_shows_conflict_and_preserves_get_only_detail(self):
        group = self.prepare()
        self.edit()
        response = self.client.post(self.path('action', group.pk),
                                    dict(action='confirm', proof=dispatch.approval_id(group)))
        self.assertContains(response, 'Обновите просмотр', status_code=409)
        self.assertContains(response, 'Ручная редакция', status_code=409)
        self.assertEqual(self.client.post(self.path('detail', group.pk)).status_code, 405)
        self.assertEqual(self.api.confirmed, [])

    def test_cancelled_correction_preserves_last_refusal(self):
        first = self.rejected()
        ctx, data = self.draft()
        key = ctx['rows'][0]['variants'][0]['key']
        data['to_' + key], data['override_' + key] = 'next@example.invalid', 'Проверено'
        group = self.confirm(composer.prepare(ctx, self.user, data, MultiValueDict()))
        letter = group.letters.get()
        ledger.observe(letter.pk, dict(operation_id=str(letter.pk), state='cancelled', change_seq=2))
        with self.assertRaisesRegex(policy.Invalid, 'повтор после ошибки'):
            self.prepare()
        self.confirm(self.prepare(kind='retry', previous=first))

    def test_stale_success_cannot_open_summary_until_external_confirmation(self):
        first = self.accepted()
        self.edit()
        self.assertEqual(self.source.status, 'emails_sent')
        self.assertFalse(self.source.can_create_summary())
        self.assertIsNone(self.create_summary())
        card = self.client.get(reverse('insurance_requests:request_detail', args=[self.source.pk]))
        self.assertContains(card, 'id="summary-requires-current"')
        self.mark_external()
        self.assertTrue(self.source.can_create_summary())
        self.assertTrue(self.source.additional_data['quote_resend_required'])
        self.assertTrue(ledger.required(self.source, first.company))
        summary = self.create_summary()
        self.assertEqual(summary.company_statuses.get(company=first.company).status, 'undefined')
        self.assertEqual(len(self.api.confirmed), 1)

    def test_legacy_status_kept_until_edited_and_reconfirmed(self):
        self.source.status = 'emails_sent'
        self.source.save()
        self.assertTrue(self.source.can_create_summary())
        self.assertFalse(ExternalMark.objects.exists())
        self.edit()
        self.assertFalse(self.source.can_create_summary())
        self.mark_external()
        self.assertIsNotNone(self.create_summary())
        self.assertEqual(ExternalMark.objects.count(), 1)

    def test_old_versioned_external_mark_not_reused(self):
        self.mark_external()
        self.edit()
        self.assertIsNone(self.create_summary())
        self.mark_external()
        self.assertIsNotNone(self.create_summary())
        self.assertEqual(ExternalMark.objects.values('terms_revision').distinct().count(), 2)

    def test_one_current_success_unlocks_summary_before_other_decisions(self):
        first = self.confirm(self.prepare(count=2))
        dispatch.refresh(first)
        self.source.refresh_from_db()
        self.edit()
        self.source.email_body = 'Условия обновлены, текст проверен'
        self.source.additional_data.pop('email_update_required')
        self.source.save()
        group = self.confirm(self.prepare(kind='update'))
        dispatch.refresh(group)
        self.source.refresh_from_db()
        self.assertTrue(self.source.additional_data['quote_resend_required'])
        summary = self.create_summary()
        self.assertEqual(summary.company_statuses.get(company=self.companies[0]).status, 'requested')
        self.assertEqual(summary.company_statuses.get(company=self.companies[1]).status, 'undefined')
