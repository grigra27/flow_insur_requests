"""Synthetic end-to-end checks. The fake executor never opens a socket."""
import json
from datetime import timedelta
from hashlib import sha256
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import Group, User
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import QueryDict
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.datastructures import MultiValueDict
from easyaudit.models import CRUDEvent

from insurance_requests.models import InsuranceRequest
from summaries.models import InsuranceCompany, InsuranceSummary, StatusEvent, SummaryCompanyStatus
from summaries.services.company_statuses import init_for_summary, set_status

from . import composer, dispatch, ledger, policy
from .client import MailError
from .models import BranchMapping, CompanyMapping, Dispatch, ExternalMark, SavedEdit


class FakeAPI:
    def __init__(self):
        self.uploads, self.operations, self.confirmed = {}, {}, []
        self.state, self.version = 'ready', 'v1'
        self.lost = False

    def resolve(self, payload):
        assert payload['purpose'] == 'quote'
        addresses = [f"recipient{payload['insurer_ref']}@example.invalid"]
        return dict(routing_state=self.state, route_revision=self.version, contacts=addresses,
                    to=addresses if self.state == 'ready' else [], cc=[])

    def upload(self, group_id, actor_id, filename, data):
        key = str(uuid4())
        info = dict(filename=filename, size_bytes=len(data), sha256=sha256(data).hexdigest(), upload_id=key)
        self.uploads[key] = info, data
        return info

    def file(self, file_id, operation_id):
        return self.uploads[file_id][1]

    def draft(self, payload):
        manifests = []
        ids, companies = set(), set()
        for op in payload['operations']:
            ids.update(i['request_id'] for i in op['items'])
            companies.add(op['insurer_ref'])
            files = [dict(self.uploads[f['upload_id']][0], **f) for f in op['files']]
            if op['kind'] == 'retry':
                files = self.operations[op['previous_operation_id']]['files']
            record = dict(op, files=files, bcc_count=int(op['kind'] != 'retry'), mime_size_bytes=24576,
                          state='draft', body=op['body'] + '\nКод запроса ZS-' + op['operation_id'])
            self.operations[op['operation_id']] = record
            manifests.append(record)
        return dict(group_id=payload['group_id'], sender='sender@example.invalid', reply_to='reply@example.invalid',
                    preview_token='synthetic-token', revision=1, operations=manifests,
                    expires_at=(timezone.now() + timedelta(minutes=30)).isoformat(),
                    totals=dict(objects=len(ids), insurers=len(companies), letters=len(manifests),
                                bcc=sum(m['bcc_count'] for m in manifests)))

    def confirm(self, group_id, payload):
        self.confirmed.append((group_id, payload))
        if self.lost:
            raise MailError('mail_unavailable', 503)
        return dict(group_id=group_id, state='queued')

    def operation(self, operation_id):
        return dict(operation_id=operation_id, state='accepted', changed_at=timezone.now().isoformat(),
                    change_seq=4, recipients=[dict(address=a, role='to', state='accepted', code=250)
                                              for a in self.operations[operation_id]['to']],
                    copy_status='accepted', message_id='synthetic')


@override_settings(FLOW_MAIL_ENABLED=True, FLOW_MAIL_SEND_ENABLED=True, FLOW_MAIL_CHECK_TOKEN='synthetic',
                   FLOW_MAIL_REVIEW_REQUIRED=False, RESPONSE_TEMPLATE_V2_FOR_ALL=True)
class WorkflowFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user('synthetic')
        cls.group = Group.objects.get_or_create(name='Пользователи')[0]
        cls.user.groups.add(cls.group)
        cls.source = InsuranceRequest.objects.create(
            client_name='Синтетика', inn='1234567890', branch='Москва', email_subject='Тест',
            email_body='Ручная редакция', insurance_type='страхование имущества',
            notes='NEVER-IN-LETTERS', insurer_note='Внешняя информация',
            response_deadline=timezone.now() - timedelta(hours=3), dfa_number='DEMO-001',
        )
        cls.companies = [InsuranceCompany.objects.create(name=f'Б{n}', display_name=f'Б{n}') for n in range(2)]
        for n, company in enumerate(cls.companies):
            CompanyMapping.objects.create(company=company, approved_by=cls.user, ref=2000+n, active=True)
        BranchMapping.objects.create(branch='Москва', approved_by=cls.user, ref=4000, active=True)

    def setUp(self):
        self.client.force_login(self.user)
        self.api = FakeAPI()
        self.mock = patch('flow_mail.policy.MailClient', return_value=self.api)
        self.mocked = self.mock.start()
        self.addCleanup(self.mock.stop)
        self.pdf = patch('flow_mail.composer.render_application_pdf', side_effect=lambda s, batch: b'%PDF-' + str(s.pk).encode())
        self.pdf.start()
        self.addCleanup(self.pdf.stop)

    def path(self, name, *args):
        return reverse('flow_mail:' + name, args=args or [self.source.pk])

    def draft(self, mode='single', kind='quote', previous=None, count=1):
        self.source.refresh_from_db()
        ctx = composer.plan(self.user, self.source, mode, kind, previous,
                            only=[c.pk for c in self.companies[:count]])
        data = QueryDict('', mutable=True)
        data.update(dict(kind=kind, mode=mode))
        for text in ctx['texts']:
            data['subject_' + text['key']] = text['subject']
            data['body_' + text['key']] = text['body']
        for row in ctx['rows']:
            self.assertNotIn('error', row, row.get('error'))
            data.appendlist('company', str(row['company'].pk))
            for variant in row['variants']:
                for attr in ['to', 'cc', 'stamp', 'defaults']:
                    data[attr + '_' + variant['key']] = variant[attr]
        return ctx, data

    def prepare(self, **kwargs):
        ctx, data = self.draft(**kwargs)
        return composer.prepare(ctx, self.user, data, MultiValueDict())

    def confirm(self, group):
        return dispatch.confirm(group.pk, self.user, dispatch.approval_id(group))

    def accepted(self):
        group = self.confirm(self.prepare())
        dispatch.refresh(group)
        self.source.refresh_from_db()
        return group.letters.get()

    def batch(self, count):
        self.source.source_batch_id, self.source.item_count, self.source.item_no = uuid4(), count, 1
        self.source.save()
        for pos in range(2, count+1):
            obj = InsuranceRequest.objects.get(pk=self.source.pk)
            obj.pk, obj.item_no, obj.source_object_count = None, pos, pos+1
            obj._state.adding = True
            obj.insurer_note = f'Приписка {pos}'
            obj.save()


class WorkflowTests(WorkflowFixture):
    def test_ui_approval_history_download_and_audit(self):
        self.assertContains(self.client.get(self.path('editor')), 'Выбрать все доступные')
        ctx, data = self.draft(count=2)
        variant = ctx['rows'][1]['variants'][0]
        data['body_' + variant['key']] = 'ONLY-FOR-SECOND'
        data['extra_' + variant['key']] = SimpleUploadedFile('extra.pdf', b'%PDF-extra')
        response = self.client.post(self.path('editor'), {**data.dict(), 'company': data.getlist('company')})
        self.assertEqual(response.status_code, 302)
        group = Dispatch.objects.get()
        detail = self.client.get(response.url)
        self.assertContains(detail, 'Ручная редакция')
        self.assertContains(detail, 'ONLY-FOR-SECOND')
        self.assertNotContains(detail, 'NEVER-IN-LETTERS')
        self.assertNotContains(detail, 'synthetic-token')
        self.assertEqual(self.api.confirmed, [])
        self.assertFalse(CRUDEvent.objects.filter(object_json_repr__contains='ONLY-FOR-SECOND').exists())
        for letter in group.letters.all():
            meta = letter.content['manifest']['files']
            self.assertEqual(len(meta), 2 if letter.company_id == self.companies[0].pk else 3)
            url = self.path('download', letter.pk, meta[0]['upload_id'])
            self.assertTrue(self.client.get(url).content.startswith(b'%PDF'))
        self.assertEqual(self.client.post(self.path('action', group.pk), dict(
            action='confirm', proof=dispatch.approval_id(group))).status_code, 302)
        self.assertContains(self.client.get(self.path('history')), 'В очереди')
        self.assertContains(self.client.get(reverse('insurance_requests:request_detail', args=[self.source.pk])),
                            'Подготовить отправку в СК')
        self.confirm(group)
        self.assertEqual(len(self.api.confirmed), 1)

    def test_roles_and_mapping_approval(self):
        self.user.groups.clear()
        self.assertEqual(self.client.get(self.path('editor')).status_code, 403)
        self.user.groups.add(self.group)
        ctx, _ = self.draft()
        self.assertEqual(ctx['rows'][0]['variants'][0]['route']['insurer_ref'], 2000)
        self.companies[0].display_name = 'Переименование'
        self.companies[0].save()
        with self.assertRaises(policy.Invalid):
            policy.mapping(self.companies[0], 'Москва', 'polis')

    def test_override_and_route_conflict(self):
        self.api.state = 'no_rule'
        ctx, data = self.draft()
        key = ctx['rows'][0]['variants'][0]['key']
        self.assertFalse(ctx['rows'][0]['available'])
        data['to_' + key] = 'new@example.invalid'
        with self.assertRaises(policy.Invalid):
            composer.prepare(ctx, self.user, data, MultiValueDict())
        data['override_' + key] = 'Контакт подтверждён отдельно'
        self.api.version = 'changed'
        with self.assertRaises(policy.Invalid):
            composer.prepare(self.draft()[0], self.user, data, MultiValueDict())
        self.api.state = 'blocked'
        reply = self.client.get(self.path('editor'))
        self.assertContains(reply, 'Проверьте правило и контакты компании в Полисах')

    def test_stale_approval_and_revocation(self):
        group = self.prepare()
        self.user.groups.clear()
        self.assertEqual(self.client.get(self.path('detail', group.pk)).status_code, 403)
        self.user.groups.add(self.group)
        self.source.response_deadline += timedelta(days=1)
        self.source.save()
        with self.assertRaisesRegex(policy.Invalid, 'Срок ответа'):
            self.confirm(group)
        self.assertFalse(self.api.confirmed)

    def test_batch_default_counts_and_overlap(self):
        self.source.model = 'M41'  # одинаковые модели должны различаться сразу по началу имени
        self.batch(3)
        self.assertEqual(self.client.get(self.path('editor')).context['mode'], 'batch_common')
        single = self.prepare(mode='single', count=2)
        self.assertEqual(single.preview['totals']['letters'], 2)
        batch = self.prepare(mode='batch_common', count=2)
        self.assertEqual(batch.preview['totals'], dict(letters=2, bcc=2, objects=3, insurers=2))
        for letter in batch.letters.all():
            self.assertEqual(len(letter.content['files']), 4)
            self.assertEqual([f['filename'] for f in letter.content['manifest']['files']],
                             ['Заявка на партию — DEMO-001.pdf'] +
                             [f'0{n} M41 — DEMO-001 — ответ.xlsx' for n in range(1, 4)])
            self.assertIn('Приписка 2', letter.content['body'])
        separate = self.prepare(mode='batch_separate', count=2)
        self.assertEqual(separate.preview['totals']['letters'], 6)
        for letter in separate.letters.all():
            prefix = f"0{letter.content['items'][0]['position']} M41 — DEMO-001 — "
            self.assertEqual([f['filename'] for f in letter.content['manifest']['files']],
                             [prefix + 'заявка.pdf', prefix + 'ответ.xlsx'])
        self.confirm(batch)
        with self.assertRaises(policy.Invalid):
            self.confirm(single)
        with self.assertRaises(policy.Invalid):
            self.confirm(separate)
        dispatch.refresh(batch)
        self.assertEqual(InsuranceRequest.objects.filter(status='emails_sent').count(), 3)

    def test_common_editor_shows_each_saved_letter_and_changed_position(self):
        self.batch(3)
        third = InsuranceRequest.objects.get(item_no=3)
        third.email_body = 'Авторский текст третьего объекта'
        third.save()
        self.assertContains(self.client.get(self.path('editor')), third.email_body)
        group = self.confirm(self.prepare(mode='batch_common'))
        dispatch.refresh(group)
        third.refresh_from_db()
        self.assertEqual(third.email_body, 'Авторский текст третьего объекта')
        third.insurer_note = 'Изменение только в третьей позиции'
        third.save()
        page = self.client.get(self.path('editor'))
        self.assertContains(page, 'Объект № 3. Изменились поля')
        self.assertNotContains(page, 'Объект № 1. Изменились поля')
        self.assertContains(page, 'Предыдущее письмо', count=1)

    def test_incompatible_batch_and_object_access(self):
        self.batch(3)
        group = self.prepare(mode='batch_common')
        with self.settings(FLOW_MAIL_OBJECT_ACCESS=lambda user, obj: obj.item_no != 2):
            self.assertEqual(self.client.get(self.path('detail', group.pk)).status_code, 403)
        InsuranceRequest.objects.filter(item_no=3).update(inn='9999999999')
        with self.assertRaisesRegex(policy.Invalid, 'ИНН'):
            self.confirm(group)
        self.assertEqual(self.client.get(self.path('editor') + '?mode=batch_common').status_code, 409)

    def test_large_dispatch(self):
        self.batch(8)
        group = self.prepare(count=2, mode='batch_separate')
        with self.assertRaisesRegex(policy.Invalid, 'Подтвердите'):
            self.confirm(group)
        dispatch.confirm(group.pk, self.user, dispatch.approval_id(group), policy.digest(group.preview['totals']))
        self.assertEqual(self.api.confirmed[0][1]['acknowledged_totals']['letters'], 16)

    def test_lost_response_and_unknown_no_duplicate(self):
        self.api.lost = True
        group = self.confirm(self.prepare())
        letter = group.letters.get()
        self.assertEqual(letter.state, 'pending')
        self.confirm(group)
        self.assertEqual(len(self.api.confirmed), 1)
        answer = self.api.operation(str(letter.pk))
        ledger.observe(letter.pk, dict(answer, state='new_state', change_seq=2))
        self.assertEqual(group.letters.get().state, 'unknown')
        dispatch.reconcile()
        self.assertEqual(group.letters.get().state, 'accepted')
        ledger.observe(letter.pk, dict(answer, state='failed', change_seq=1))
        self.assertEqual(group.letters.get().state, 'accepted')
        self.assertEqual(len(self.api.confirmed), 1)

    def test_partial_acceptance_then_summary_and_retry(self):
        ctx, data = self.draft()
        key = ctx['rows'][0]['variants'][0]['key']
        data['to_' + key] += ', second@example.invalid'
        data['override_' + key] = 'Проверено'
        group = self.confirm(composer.prepare(ctx, self.user, data, MultiValueDict()))
        letter = group.letters.get()
        answer = self.api.operation(str(letter.pk))
        answer['recipients'][1]['state'] = 'rejected'
        ledger.observe(letter.pk, dict(answer, state='partial'))
        self.source.refresh_from_db()
        self.assertEqual(self.source.status, 'emails_sent')
        response = self.client.get(reverse('summaries:create_summary', args=[self.source.pk]))
        self.assertEqual(response.status_code, 302)
        row = SummaryCompanyStatus.objects.get(summary__request=self.source, company=self.companies[0])
        self.assertEqual(row.status, 'requested')
        self.assertEqual(row.changed_by, self.user)
        prior = group.letters.get()
        retry = self.prepare(kind='retry', previous=prior).letters.get()
        self.assertEqual(retry.content['to'], ['second@example.invalid'])
        self.assertEqual(retry.content['items'], prior.content['items'])
        self.assertEqual(retry.content['manifest']['files'], prior.content['manifest']['files'])
        ledger.observe(letter.pk, answer)
        ct = ContentType.objects.get_for_model(SummaryCompanyStatus)
        self.assertEqual(StatusEvent.objects.filter(content_type=ct, object_id=row.pk, to_status='requested').count(), 1)

    def test_batch_retry_keeps_previous_file_names_and_uploads(self):
        self.batch(2)
        old_names = ['Заявка на партию — DEMO-001.pdf',
                     'Ответ страховщика — DEMO-001 (объект 1 из 2).xlsx',
                     'Ответ страховщика — DEMO-001 (объект 2 из 2).xlsx']
        with patch('flow_mail.composer.kit_filename', side_effect=old_names):
            group = self.confirm(self.prepare(mode='batch_common'))
        letter = group.letters.get()
        answer = self.api.operation(str(letter.pk))
        answer['recipients'][0].update(state='rejected', code=550)
        prior = ledger.observe(letter.pk, dict(answer, state='failed'))
        retry = self.prepare(mode='batch_common', kind='retry', previous=prior).letters.get()
        files = retry.content['manifest']['files']
        self.assertEqual([f['filename'] for f in files], old_names)
        self.assertEqual(files, prior.content['manifest']['files'])
        self.assertEqual(len(self.api.uploads), 3)

    def test_external_mark_and_late_success(self):
        group = self.confirm(self.prepare())
        self.source.insurer_note = 'Новая редакция условий'
        self.source.save()
        dispatch.refresh(group)
        self.source.refresh_from_db()
        self.assertNotEqual(self.source.status, 'emails_sent')
        self.assertTrue(ledger.unresolved(self.source).exists())
        for endpoint in ('send_email', 'change_request_status'):
            reply = self.client.post(reverse('insurance_requests:' + endpoint, args=[self.source.pk]),
                                     {'status': 'emails_sent'})
            self.assertTrue(reply.json()['success'])
            self.source.refresh_from_db()
            self.assertTrue(self.source.additional_data['quote_resend_required'])
        self.assertEqual(ExternalMark.objects.count(), 2)
        self.assertEqual(len(self.api.confirmed), 1)

    def test_versioned_decisions_and_manual_status(self):
        group = self.confirm(self.prepare(count=2))
        dispatch.refresh(group)
        self.source.refresh_from_db()
        before = policy.fields(self.source)
        self.source.notes = 'Исключительно внутренний текст'
        self.source.save()
        ledger.after_edit(self.source, before)
        self.assertFalse(ledger.unresolved(self.source).exists())
        self.source.insurer_note = 'Изменённые условия'
        self.source.save()
        ledger.after_edit(self.source, before)
        self.assertEqual(ledger.unresolved(self.source).count(), 2)
        # The update below targets companies[0], regardless of insertion order.
        decision = ledger.unresolved(self.source).get(company=self.companies[1])
        with self.assertRaises(policy.Invalid):
            ledger.waive(self.user, decision.pk, 'other', '')
        ledger.waive(self.user, decision.pk, 'other', 'Вручную согласовано')
        self.source.additional_data.pop('email_update_required')
        self.source.save()
        update = self.confirm(self.prepare(kind='update'))
        dispatch.refresh(update)
        self.source.refresh_from_db()
        self.assertNotIn('quote_resend_required', self.source.additional_data)
        self.assertTrue(self.source.additional_data['quote_offer_review_required'])

    def test_reminder_check_manual_requested(self):
        summary = InsuranceSummary.objects.create(request=self.source)
        init_for_summary(summary)
        set_status(summary, self.companies[0].pk, 'requested', self.user)
        group = self.confirm(self.prepare(kind='reminder'))
        letter = group.letters.get()
        self.assertTrue(letter.content['previous_event_id'])
        self.assertEqual(letter.content['files'], [])
        url = reverse('check_mail_reminder', args=[letter.pk])
        payload = dict(actor_id=self.user.pk, operation_id=str(letter.pk))
        self.client.logout()
        self.assertEqual(self.client.post(url, payload).status_code, 403)
        self.assertEqual(self.client.post(url, json.dumps(payload), content_type='application/json',
                                          HTTP_AUTHORIZATION='Bearer synthetic').status_code, 403)

        def allowed():
            return self.client.post(url, json.dumps(payload), content_type='application/json', secure=True,
                                    HTTP_AUTHORIZATION='Bearer synthetic').json()['allowed']
        self.assertTrue(allowed())
        set_status(summary, self.companies[0].pk, 'declined', self.user)
        self.assertFalse(allowed())
        dispatch.refresh(group)
        self.source.refresh_from_db()
        self.assertEqual(self.source.status, 'uploaded')

    def test_limits_and_duplicates(self):
        for n in (1, 10):
            self.assertEqual(len(policy.addresses(','.join(f'{k}@example.invalid' for k in range(n)))), n)
        for raw in ('', 'A@example.invalid,a@example.invalid', 'a@example.invalid\nX:',
                    ','.join(f'{k}@example.invalid' for k in range(11))):
            with self.assertRaises(policy.Invalid):
                policy.addresses(raw)

    def test_disabled_send(self):
        group = self.prepare()
        with self.settings(FLOW_MAIL_SEND_ENABLED=False):
            self.assertEqual(self.client.post(self.path('action', group.pk), dict(
                action='confirm', proof=dispatch.approval_id(group))).status_code, 403)
        self.assertFalse(self.api.confirmed)

    def test_outage_keeps_private_copy_without_an_intent(self):
        _, data = self.draft()
        self.api.state = 'blocked'
        reply = self.client.post(self.path('editor'), data.dict())
        self.assertEqual(reply.status_code, 409)
        self.assertEqual(SavedEdit.objects.get().fields[f'body_{self.source.pk}'], 'Ручная редакция')
        self.assertEqual(Dispatch.objects.count(), 0)
        self.assertFalse(self.api.confirmed)

    def test_recovery_and_fallback_executor(self):
        group = self.confirm(self.prepare())
        with self.settings(FLOW_MAIL_EXECUTOR='standby',
                           FLOW_MAIL_EXECUTORS={'standby': dict(url='https://new.invalid/internal/mail/v1',
                                                              token='test-standby')}):
            dispatch.reconcile()
            self.mocked.assert_called_with()
        self.assertEqual(group.letters.get().state, 'accepted')
        self.assertEqual(len(self.api.confirmed), 1)

    def test_pre_smtp_cancel_does_not_block_a_new_quote(self):
        group = self.confirm(self.prepare())
        letter = group.letters.get()
        event = self.api.operation(str(letter.pk))
        ledger.observe(letter.pk, dict(event, state='cancelled', recipients=[], reason_code='route_changed'))
        self.assertNotEqual(self.prepare().pk, group.pk)

    def test_copy_only_and_manual_decision_survive_reconciliation(self):
        summary = InsuranceSummary.objects.create(request=self.source)
        init_for_summary(summary)
        set_status(summary, self.companies[0].pk, 'declined', self.user)
        group = self.confirm(self.prepare(count=2))
        first, second = list(group.letters.order_by('company_id'))
        event = self.api.operation(str(second.pk))
        ledger.observe(second.pk, dict(event, recipients=[], copy_status='accepted'))
        self.assertEqual(group.letters.get(pk=second.pk).state, 'unknown')
        ledger.observe(first.pk, self.api.operation(str(first.pk)))
        self.assertEqual(summary.company_statuses.get(company=first.company).status, 'declined')
        self.assertEqual(summary.company_statuses.get(company=second.company).status, 'undefined')

    def test_reconcile_after_delayed_summary_initialization(self):
        letter = self.accepted()
        summary = InsuranceSummary.objects.create(request=self.source)
        init_for_summary(summary)
        row = summary.company_statuses.get(company=self.companies[0])
        self.assertEqual(row.status, 'undefined')
        before = StatusEvent.objects.count()
        dispatch.reconcile()
        dispatch.reconcile()
        row.refresh_from_db()
        self.assertEqual((row.status, row.changed_by, row.status_changed_at),
                         ('requested', self.user, letter.changed_at))
        self.assertEqual(StatusEvent.objects.count(), before + 1)
        self.assertEqual(len(self.api.confirmed), 1)

    def test_new_staff_reminder_requires_new_review_after_success(self):
        summary = InsuranceSummary.objects.create(request=self.source)
        init_for_summary(summary)
        company = self.companies[0]
        set_status(summary, company.pk, 'requested', self.user)
        due = self.source.response_deadline
        original = self.prepare(kind='reminder')
        stale = self.prepare(kind='reminder')
        dispatch.refresh(self.confirm(original))
        with self.assertRaises(policy.Invalid):
            self.confirm(stale)
        self.assertContains(self.client.get(self.path('editor') + '?kind=reminder'), 'Прежние напоминания (1)')
        second = self.prepare(kind='reminder')
        dispatch.refresh(self.confirm(second))
        self.assertEqual(len(self.api.confirmed), 2)
        self.assertEqual(second.letters.get().state, 'accepted')
        self.source.refresh_from_db()
        self.assertEqual(self.source.response_deadline, due)
        self.assertEqual(summary.company_statuses.get(company=company).status, 'requested')
        self.assertEqual(self.source.status, 'uploaded')

    def test_reminder_deadline_boundaries_and_late_offer(self):
        summary = InsuranceSummary.objects.create(request=self.source)
        init_for_summary(summary)
        company = self.companies[0]
        set_status(summary, company.pk, 'requested', self.user)
        deadline = self.source.response_deadline
        for clock in (deadline, deadline - timedelta(seconds=1)):
            with self.assertRaises(policy.Invalid):
                ledger.reminder_check(self.source, company, clock)
        self.assertTrue(ledger.reminder_check(self.source, company, deadline + timedelta(seconds=1)))
        group = self.prepare(kind='reminder')
        set_status(summary, company.pk, 'declined', self.user)
        with self.assertRaises(policy.Invalid):
            self.confirm(group)
        self.assertFalse(self.api.confirmed)
