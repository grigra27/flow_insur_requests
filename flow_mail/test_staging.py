"""One request per file, without touching a real transport, customer data, or storage."""
from datetime import timedelta
import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from easyaudit.models import CRUDEvent

from insurance_requests.models import InsuranceRequest
from summaries.models import InsuranceCompany, InsuranceSummary
from summaries.services.company_statuses import init_for_summary, set_status

from . import dispatch, ledger, policy, staging
from .client import MailError
from .models import CompanyMapping, Decision, Dispatch, UploadBatch
from .test_workflow import WorkflowFixture


class UploadTests(WorkflowFixture):
    def editor(self, mode='single', count=1):
        page = self.client.get(self.path('editor'), {'mode': mode})
        self.assertContains(page, 'id="mail-meter"')
        self.assertContains(page, 'enctype="multipart/form-data"')
        self.token = page.context['upload_context']
        ctx, self.data = self.draft(mode=mode, count=count)
        self.data['upload_context'] = self.token
        self.key = ctx['rows'][0]['variants'][0]['key']
        self.variant = ctx['rows'][0]['variants'][0]
        return ctx

    def upload(self, n=1, *, name=None, data=None, **kwargs):
        fields = dict(context=self.token, variant=self.key, stamp=self.variant['stamp'],
                      file=SimpleUploadedFile(name or f'file-{n}.pdf', data or f'%PDF-{n}-ok'.encode()))
        fields.update(kwargs)
        return self.client.post(self.path('upload'), fields)

    def finish(self, staged, **kwargs):
        return self.client.post(self.path('editor'), {
            **self.data.dict(), 'company': self.data.getlist('company'), 'staged': json.dumps(staged), **kwargs})

    def test_two_files_one_at_a_time_no_reupload_or_cross_company_use(self):
        ctx = self.editor(count=2)
        ids = [self.upload(i).json()['upload_id'] for i in range(2)]
        self.assertFalse(Dispatch.objects.exists())
        self.assertEqual(self.upload(1).json()['upload_id'], ids[1])
        self.assertEqual(len(self.api.uploads), 2)
        other = ctx['rows'][1]['variants'][0]['key']
        self.assertEqual(self.finish({other: ids}).status_code, 409)
        self.assertEqual(self.finish({self.key: ids + ids}).status_code, 409)
        self.assertEqual(self.finish({self.key: ids}, file=SimpleUploadedFile('x.pdf', b'%PDF-x')).status_code, 409)
        self.assertEqual(self.finish({self.key: ids}).status_code, 302)
        self.assertEqual(len(self.api.uploads), 4)
        group = Dispatch.objects.get()
        self.assertEqual(group.pk, UploadBatch.objects.get().pk)
        first, second = group.letters.order_by('company_id')
        self.assertEqual([r['upload_id'] for r in first.content['files'] if r['role'] == 'extra'], ids)
        self.assertEqual(len(second.content['files']), 2)
        self.assertFalse(self.api.confirmed)
        self.assertEqual(self.finish({self.key: ids}).status_code, 409)
        self.assertEqual(self.upload(3).status_code, 409)
        self.assertFalse(CRUDEvent.objects.filter(object_json_repr__contains='file-1.pdf').exists())

    def test_reject_multi_file_invalid_format_stale_revision_and_renamed_session(self):
        self.editor()
        files = [SimpleUploadedFile(f'x{n}.pdf', b'%PDF-x') for n in range(2)]
        self.assertEqual(self.upload(file=files).status_code, 409)
        self.assertEqual(self.upload(data=b'PK\x03\x04').status_code, 409)
        self.assertEqual(self.upload(context=self.token+'x').status_code, 409)
        self.assertEqual(self.upload(stamp='stale').status_code, 409)
        self.assertEqual(self.upload(variant='wrong').status_code, 409)
        self.source.insurer_note = 'Изменения'
        self.source.save()
        self.assertEqual(self.upload().status_code, 409)
        self.assertFalse(self.api.uploads)
        self.assertFalse(UploadBatch.objects.exists())

    def test_per_letter_limit_and_expiry(self):
        self.editor()
        ids = [self.upload(i).json()['upload_id'] for i in range(5)]
        self.assertEqual(self.upload(6).status_code, 409)
        self.assertEqual(len(self.api.uploads), 5)
        self.assertEqual(self.finish({self.key: ids}).status_code, 302)
        now = timezone.now()
        UploadBatch.objects.update(created_at=now - timedelta(hours=23))
        staging.purge_expired()
        self.assertTrue(UploadBatch.objects.exists())
        UploadBatch.objects.update(created_at=now - timedelta(hours=25))
        staging.purge_expired()
        self.assertFalse(UploadBatch.objects.exists())
        self.assertEqual(len(Dispatch.objects.get().letters.get().content['files']), 7)

    def test_sum_counted_with_standard_documents(self):
        self.editor()
        with patch('flow_mail.staging.MAX_FILE_BYTES', 10):
            token = self.upload(data=b'%PDF-12345').json()['upload_id']
            self.assertEqual(self.upload(2, data=b'%PDF-2').status_code, 409)
        # Current total is over the cap only when the built-in XLSX and PDF are included.
        with patch('flow_mail.composer.MAX_FILE_BYTES', 10):
            self.assertContains(self.finish({self.key: [token]}), 'превышают 15 МиБ', status_code=409)
        self.assertFalse(Dispatch.objects.exists())

    def test_every_member_checked_again_on_stage_and_prepare(self):
        self.batch(3)
        self.editor(mode='batch_common')
        token = self.upload().json()['upload_id']
        with self.settings(FLOW_MAIL_OBJECT_ACCESS=lambda user, source: source.item_no != 2):
            self.assertEqual(self.upload(2).status_code, 403)
            self.assertEqual(self.finish({self.key: [token]}).status_code, 403)
        self.user.groups.clear()
        self.assertEqual(self.upload(3).status_code, 403)
        self.assertEqual(self.finish({self.key: [token]}).status_code, 403)
        other = User.objects.create_user('other-employee')
        other.groups.add(self.group)
        self.client.force_login(other)
        self.assertEqual(self.upload(4).status_code, 409)
        self.assertEqual(self.finish({self.key: [token]}).status_code, 409)
        self.client.force_login(self.user)
        self.user.groups.add(self.group)
        self.assertEqual(self.upload(5).status_code, 409)
        self.assertEqual(len(self.api.uploads), 1)
        self.assertFalse(Dispatch.objects.exists())

    def test_expired_signature_and_changed_route(self):
        self.editor()
        with patch('django.core.signing.time.time', return_value=timezone.now().timestamp()+3601):
            self.assertEqual(self.upload().status_code, 409)
        token = self.upload().json()['upload_id']
        self.api.version = 'new'
        self.assertEqual(self.upload(2).status_code, 409)
        self.assertEqual(self.finish({self.key: [token]}).status_code, 409)
        self.assertFalse(Dispatch.objects.exists())

    def test_error_releases_quota(self):
        self.editor()
        with patch.object(self.api, 'upload', side_effect=MailError('invalid_file', 422)):
            self.assertEqual(self.upload().status_code, 409)
        self.assertFalse(UploadBatch.objects.get().receipts)
        self.assertEqual(self.upload().status_code, 200)

    def test_cc_boundaries_and_private_recipient_override(self):
        self.assertEqual(policy.addresses('', cc=True), [])
        for n in (1, 10):
            self.assertEqual(len(policy.addresses(','.join(f'{i}@example.invalid' for i in range(n)), cc=True)), n)
        for bad in ('cc@example.invalid,CC@example.invalid', ','.join(f'{i}@example.invalid' for i in range(11))):
            with self.assertRaises(policy.Invalid):
                policy.addresses(bad, cc=True)
        ctx = self.editor()
        self.assertFalse(self.variant['cc'])
        self.data['cc_' + self.key] = 'employee@example.invalid'
        self.data['override_' + self.key] = 'Копия сотруднику'
        self.assertEqual(self.client.post(self.path('editor'), self.data.dict()).status_code, 302)
        letter = Dispatch.objects.get().letters.get()
        self.assertEqual(letter.content['cc'], ['employee@example.invalid'])
        self.assertEqual(letter.content['manifest']['bcc_count'], 1)
        self.assertFalse(ctx['rows'][0]['variants'][0]['route']['cc'])

    def test_three_company_decisions_do_not_clear_each_other(self):
        third = InsuranceCompany.objects.create(name='Б3', display_name='Б3')
        CompanyMapping.objects.create(company=third, approved_by=self.user, ref=2003, active=True)
        self.companies.append(third)
        dispatch.refresh(self.confirm(self.prepare(count=3)))
        self.source.refresh_from_db()
        before = policy.fields(self.source)
        self.source.insurer_note = 'Новые условия'
        self.source.save()
        ledger.after_edit(self.source, before)
        self.source.additional_data.pop('email_update_required')
        self.source.save()
        dispatch.refresh(self.confirm(self.prepare(kind='update')))
        ledger.waive(self.user, ledger.required(self.source, self.companies[1]).pk, 'agreed', '')
        self.source.refresh_from_db()
        self.assertTrue(self.source.additional_data['quote_resend_required'])
        current = ledger.unresolved(self.source).get()
        self.assertEqual(current.company, third)
        with self.assertRaises(policy.Invalid):
            ledger.waive(self.user, current.pk, 'other', '')
        ledger.waive(self.user, current.pk, 'other', 'Уточнено')
        self.source.refresh_from_db()
        self.assertFalse(self.source.additional_data.get('quote_resend_required'))
        self.assertEqual(Decision.objects.filter(request_id=self.source.pk, closed_at__isnull=False).count(), 3)

    def test_reminder_blocked_without_deadline_or_requested_status(self):
        summary = InsuranceSummary.objects.create(request=self.source)
        init_for_summary(summary)
        company = self.companies[0]
        for state in ('undefined', 'declined', 'not_requested', 'requested'):
            if state != 'undefined':
                set_status(summary, company.pk, state, self.user)
            if state == 'requested':
                self.source.response_deadline = None
            with self.assertRaises(policy.Invalid):
                ledger.reminder_check(self.source, company)

    def test_plan_and_approval_query_counts_bounded_for_100_letters(self):
        self.batch(50)
        with CaptureQueriesContext(connection) as preview:
            self.draft(mode='batch_separate', count=2)
        self.assertLess(len(preview), 55)
        group = self.prepare(mode='batch_separate', count=2)
        with CaptureQueriesContext(connection) as approval:
            dispatch.confirm(group.pk, self.user, dispatch.approval_id(group), policy.digest(group.preview['totals']))
        self.assertLess(len(approval), 65)
        self.assertEqual(len(self.api.confirmed), 1)
        self.assertEqual(group.letters.count(), 100)
        self.assertEqual(InsuranceRequest.objects.filter(status='uploaded').count(), 50)
