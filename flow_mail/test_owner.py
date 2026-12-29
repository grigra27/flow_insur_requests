"""Local mail executor, no sockets and no SMTP."""
import json
from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from . import dispatch
from .models import Dispatch, SavedEdit
from .test_workflow import WorkflowFixture


class OwnerPilotTests(WorkflowFixture):
    def setUp(self):
        super().setUp()
        config = self.settings(FLOW_MAIL_OWNER_ONLY=True, FLOW_MAIL_OWNER_ID=self.user.pk)
        config.enable()
        self.addCleanup(config.disable)

    def manual(self, target='chosen@example.test'):
        ctx, data = self.draft()
        variant = ctx['rows'][0]['variants'][0]
        self.assertFalse(ctx['rows'][0]['available'])
        self.assertEqual((variant['to'], variant['cc']), ('', ''))
        data['to_' + variant['key']] = target
        data['override_' + variant['key']] = 'Проверил адрес'
        return data

    def review(self, target='chosen@example.test'):
        data = self.manual(target)
        res = self.client.post(self.path('editor'), data.dict())
        self.assertEqual(res.status_code, 302)
        group = Dispatch.objects.get()
        return group, self.client.get(res.url)

    def approve(self, group):
        proof = dispatch.approval_id(group)
        return self.client.post(self.path('action', group.pk), {
            'action': 'confirm', 'proof': proof, 'approve_recipients': proof})

    def test_owner_real_gate_manual_addresses_and_status(self):
        group, view = self.review()
        self.assertContains(view, 'name="approve_recipients"')
        self.assertContains(view, 'chosen@example.test')
        self.assertEqual(self.client.post(self.path('action', group.pk), {
            'action': 'confirm', 'proof': dispatch.approval_id(group)}).status_code, 409)
        self.assertFalse(self.api.confirmed)
        self.assertEqual(self.approve(group).status_code, 302)
        self.source.refresh_from_db()
        self.assertNotEqual(self.source.status, 'emails_sent')
        self.assertEqual(self.approve(group).status_code, 302)
        self.assertEqual(len(self.api.confirmed), 1)
        letter = group.letters.get()
        self.assertTrue(self.callback(letter))
        self.assertFalse(self.callback(letter, authenticated=False))
        self.assertFalse(dispatch.operation_allowed(letter.pk, self.user.pk + 1))
        dispatch.refresh(group)
        self.source.refresh_from_db()
        self.assertEqual(self.source.status, 'emails_sent')
        self.assertFalse(self.callback(letter))

    def callback(self, letter, authenticated=True):
        res = self.client.post(reverse('check_mail_operation', args=[letter.pk]),
                               json.dumps({'actor_id': self.user.pk, 'operation_id': str(letter.pk)}),
                               secure=True, HTTP_AUTHORIZATION='Bearer synthetic' if authenticated else '',
                               content_type='application/json')
        self.assertEqual(res.status_code, 200 if authenticated else 403)
        return res.json()['allowed']

    def test_review_edit_recovers_text_and_address_without_new_approval(self):
        data = self.manual()
        data['body_' + str(self.source.pk)] = 'Собственная редакция'
        post = self.client.post(self.path('editor'), data.dict())
        view = self.client.get(post.url)
        editor = self.client.get(view.context['edit_url'])
        self.assertContains(editor, 'Собственная редакция')
        self.assertContains(editor, 'chosen@example.test')
        self.assertEqual(sum(bool(r['checked']) for r in editor.context['rows']), 1)
        self.assertEqual(Dispatch.objects.count(), 1)
        self.assertFalse(self.api.confirmed)

    def test_ordinary_staff_preview_cannot_be_upgraded(self):
        with self.settings(FLOW_MAIL_OWNER_ID=self.user.pk + 1):
            group = self.prepare()
            self.assertNotContains(self.client.get(self.path('detail', group.pk)), 'value="confirm"')
            self.assertEqual(self.approve(group).status_code, 403)
        self.assertEqual(self.approve(group).status_code, 403)
        self.assertFalse(self.api.confirmed)
        self.assertIsNone(Dispatch.objects.get().confirmed_at)

    def test_recheck_owner_and_inputs_before_smtp(self):
        group, _ = self.review()
        with self.settings(FLOW_MAIL_OWNER_ID=0):
            with self.assertRaises(PermissionDenied):
                dispatch.confirm(group.pk, self.user, dispatch.approval_id(group))
        self.approve(group)
        letter = group.letters.get()
        self.assertTrue(dispatch.operation_allowed(letter.pk, self.user.pk))
        with self.settings(FLOW_MAIL_SEND_ENABLED=False):
            self.assertFalse(dispatch.operation_allowed(letter.pk, self.user.pk))
        self.source.email_body += ' Правка коллеги'
        self.source.save()
        self.assertFalse(dispatch.operation_allowed(letter.pk, self.user.pk))

    def test_invalid_domain_and_expiry_never_publish(self):
        group, view = self.review('preview@example.invalid')
        self.assertTrue(view.context['invalid_recipients'])
        self.assertNotContains(view, 'value="confirm"')
        self.assertEqual(self.approve(group).status_code, 409)
        group.expires_at = timezone.now() - timedelta(minutes=1)
        group.save()
        view = self.client.get(self.path('detail', group.pk))
        self.assertTrue(view.context['expired'])
        self.assertFalse(self.api.confirmed)

    def test_shared_text_only_by_explicit_current_revision(self):
        p = self.source.pk
        path = self.path('editor')
        version = self.client.get(path).context['source_version']
        data = {'save':'source', 'mode':'single', 'kind':'quote', 'source_version':version,
                'subject_' + str(p):'Обновление', 'body_' + str(p):'Новая редакция'}
        self.assertEqual(self.client.post(path, data).status_code, 200)
        data['body_' + str(p)] = 'Из другой вкладки'
        self.assertEqual(self.client.post(path, data).status_code, 409)
        self.source.refresh_from_db()
        self.assertEqual((self.source.status,self.source.email_body), ('email_generated', 'Новая редакция'))
        self.assertEqual(SavedEdit.objects.order_by('-saved_at').first().fields['body_' + str(p)], 'Из другой вкладки')
        self.assertFalse(self.api.confirmed)


class StaffReviewTests(WorkflowFixture):
    def setUp(self):
        super().setUp()
        config = self.settings(FLOW_MAIL_OWNER_ONLY=False, FLOW_MAIL_REVIEW_REQUIRED=True,
                               FLOW_MAIL_OWNER_ID=self.user.pk + 100)
        config.enable()
        self.addCleanup(config.disable)

    def review(self, target='selected@example.test'):
        ctx, data = self.draft()
        v = ctx['rows'][0]['variants'][0]
        self.assertEqual((v['to'], v['cc']), ('recipient2000@example.invalid', ''))
        data['to_' + v['key']] = target
        data['override_' + v['key']] = 'Проверка сотрудником'
        response = self.client.post(self.path('editor'), data.dict())
        self.assertEqual(response.status_code, 302)
        group = Dispatch.objects.get()
        proof = dispatch.approval_id(group)
        return group, {'action': 'confirm', 'proof': proof, 'approve_recipients': proof}

    def test_employee_approval_and_permission_recheck(self):
        group, data = self.review()
        view = self.client.get(self.path('detail', group.pk))
        self.assertContains(view, 'name="approve_recipients"')
        action = self.path('action', group.pk)
        self.assertEqual(self.client.post(action, dict(data, approve_recipients='')).status_code, 409)
        self.assertFalse(self.api.confirmed)
        self.assertEqual(self.client.post(action, data).status_code, 302)
        self.assertEqual(len(self.api.confirmed), 1)
        key = group.letters.get().pk
        self.assertTrue(dispatch.operation_allowed(key, self.user.pk))
        self.assertFalse(dispatch.operation_allowed(key, self.user.pk+1))
        self.user.groups.clear()
        self.assertFalse(dispatch.operation_allowed(key, self.user.pk))

    def test_unreviewed_preview_not_sendable_after_staff_rollout(self):
        with self.settings(FLOW_MAIL_OWNER_ONLY=True):
            group = self.prepare()
        self.assertFalse(dispatch.eligible(group, self.user))
        self.assertNotContains(self.client.get(self.path('detail', group.pk)), 'value="confirm"')
        proof = dispatch.approval_id(group)
        with self.assertRaises(PermissionDenied):
            dispatch.confirm(group.pk, self.user, proof, recipients=proof)
        self.assertFalse(self.api.confirmed)

    def test_preview_only_address_does_not_escape(self):
        group, data = self.review('review@example.invalid')
        self.assertNotContains(self.client.get(self.path('detail', group.pk)), 'value="confirm"')
        self.assertEqual(self.client.post(self.path('action', group.pk), data).status_code, 409)
        self.assertFalse(self.api.confirmed)
