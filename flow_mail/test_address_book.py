"""Employee address book, based on the active quote rule for each request's branch."""
from unittest.mock import patch

from django.test import override_settings

from insurance_requests.models import InsuranceRequest

from . import dispatch
from .models import BranchMapping, Dispatch
from .test_workflow import WorkflowFixture


@override_settings(FLOW_MAIL_OWNER_ONLY=False, FLOW_MAIL_REVIEW_REQUIRED=True)
class EmployeeRoutingTests(WorkflowFixture):
    def setUp(self):
        super().setUp()
        self.primary = 'general@example.test'
        self.copy = ['one@example.test', 'two@example.test']

        def rule(payload):
            self.assertEqual(payload['purpose'], 'quote')
            local = payload['branch_ref'] == 4001
            return dict(
                routing_state='ready', route_revision=self.api.version,
                to=['office@example.test' if local else self.primary],
                cc=[] if local else self.copy, contacts=['extra@example.test'],
            )

        self.rules = patch.object(self.api, 'resolve', side_effect=rule)
        self.lookup = self.rules.start()
        self.addCleanup(self.rules.stop)
        self.key = f'{self.companies[0].pk}_{self.source.pk}'

    def variant(self, page):
        return next(v for row in page.context['rows'] for v in row['variants'] if v['key'] == self.key)

    def test_autofill_still_requires_explicit_approval(self):
        page = self.client.get(self.path('editor'))
        self.assertFalse(page.context['manual_recipient'])
        self.assertContains(page, f'name="to_{self.key}" value="{self.primary}"')
        self.assertContains(page, f'name="cc_{self.key}" value="{", ".join(self.copy)}"')
        self.assertContains(page, 'extra@example.test')
        _, data = self.draft()
        self.lookup.reset_mock()
        self.assertEqual(self.client.post(self.path('editor'), data.dict()).status_code, 302)
        self.assertEqual(self.lookup.call_count, 1)
        group = Dispatch.objects.get()
        letter = group.letters.get()
        self.assertEqual(letter.content['override_reason'], '')
        self.assertEqual(letter.content['cc'], self.copy)
        self.assertEqual(letter.content['to'], [self.primary])
        proof = dispatch.approval_id(group)
        path = self.path('action', group.pk)
        post = dict(action='confirm', proof=proof)
        self.assertEqual(self.client.post(path, post).status_code, 409)
        self.assertFalse(self.api.confirmed)
        self.assertEqual(self.client.post(path, dict(post, approve_recipients=proof)).status_code, 302)
        self.assertEqual(len(self.api.confirmed), 1)
        self.assertTrue(dispatch.operation_allowed(letter.pk, self.user.pk))

    def test_each_position_uses_its_own_branch(self):
        self.batch(2)
        branch = 'Санкт-Петербург'
        BranchMapping.objects.create(branch=branch, approved_by=self.user, ref=4001, active=True)
        InsuranceRequest.objects.filter(item_no=2).update(branch=branch)
        ctx, _ = self.draft(mode='batch_separate')
        self.assertTrue(ctx['rows'][0]['available'])
        self.assertEqual([(v['to'], v['cc']) for v in ctx['rows'][0]['variants']],
                         [(self.primary, ', '.join(self.copy)), ('office@example.test', '')])

    def change_rule(self):
        self.primary = 'new@example.test'
        self.copy = ['newcopy@example.test']
        self.api.version = 'v2'

    def test_stale_address_cannot_become_an_override(self):
        _, data = self.draft()
        self.change_rule()
        page = self.client.post(self.path('editor'), data.dict())
        self.assertEqual(page.status_code, 409)
        self.assertFalse(Dispatch.objects.exists())
        self.assertFalse(self.api.operations)
        v = self.variant(page)
        self.assertEqual((v['to'], v['cc']), (self.primary, self.copy[0]))
        self.assertTrue(page.context['rows'][0]['checked'])
        self.assertFalse(v.get('override'))

    def test_re_edit_uses_live_rule_and_does_not_change_preview(self):
        _, data = self.draft()
        response = self.client.post(self.path('editor'), data.dict())
        edit = self.client.get(response.url).context['edit_url']
        self.change_rule()
        v = self.variant(self.client.get(edit))
        self.assertEqual((v['to'], v['cc']), (self.primary, self.copy[0]))
        self.assertEqual(Dispatch.objects.get().letters.get().content['to'], ['general@example.test'])
        self.assertFalse(self.api.confirmed)

    def test_deliberate_recipient_change_preserves_the_entire_pair(self):
        _, data = self.draft()
        data['to_' + self.key] = 'custom@example.test'
        data['cc_' + self.key] = ''
        page = self.client.post(self.path('editor'), data.dict())
        self.assertContains(page, 'Укажите причину', status_code=409)
        self.assertFalse(Dispatch.objects.exists())
        data['override_' + self.key] = 'По согласованию'
        response = self.client.post(self.path('editor'), data.dict())
        edit = self.client.get(response.url).context['edit_url']
        self.change_rule()
        v = self.variant(self.client.get(edit))
        self.assertEqual((v['to'], v['cc'], v['override']), ('custom@example.test', '', 'По согласованию'))
        self.assertEqual(v['original_cc'], self.copy[0])
        self.assertFalse(self.api.confirmed)
