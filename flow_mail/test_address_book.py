"""Employee address book, based on the active quote rule for each request's branch."""
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.test import override_settings
from django.urls import reverse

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
        self.names = {}

        def rule(payload):
            self.assertEqual(payload['purpose'], 'quote')
            local = payload['branch_ref'] == 4001
            return dict(
                routing_state='ready', route_revision=self.api.version,
                to=['office@example.test' if local else self.primary],
                cc=[] if local else self.copy, contacts=['extra@example.test'],
                recipient_names=self.names,
            )

        self.rules = patch.object(self.api, 'resolve', side_effect=rule)
        self.lookup = self.rules.start()
        self.addCleanup(self.rules.stop)
        self.key = f'{self.companies[0].pk}_{self.source.pk}'

    def variant(self, page):
        return next(v for row in page.context['rows'] for v in row['variants'] if v['key'] == self.key)

    def test_scoped_labels_keep_addresses_separate_and_do_not_change_approval(self):
        ctx, data = self.draft()
        self.names = {
            self.primary: 'Анна <Отдел>',
            self.copy[0]: 'Ирина',
            self.copy[1]: 'Отдел выплат',
            'extra@example.test': 'Дополнительный контакт',
            'hidden@example.test': 'Чужая компания',
        }
        page = self.client.get(self.path('editor'))
        self.assertEqual(self.variant(page)['stamp'], ctx['rows'][0]['variants'][0]['stamp'])
        self.assertContains(page, 'Анна &lt;Отдел&gt;')
        self.assertContains(page, 'Ирина · one@example.test')
        self.assertContains(page, 'Отдел выплат · two@example.test')
        self.assertContains(page, 'label="Дополнительный контакт"')
        self.assertNotContains(page, 'Чужая компания')
        self.assertNotContains(page, 'Анна <Отдел>')
        self.assertContains(page, f'name="to_{self.key}" value="{self.primary}"')
        response = self.client.post(self.path('editor'), data.dict())
        self.assertEqual(response.status_code, 302)
        letter = Dispatch.objects.get().letters.get()
        self.assertEqual(letter.recipient_names, {email: self.names[email] for email in [self.primary, *self.copy]})
        operation = self.api.operations[str(letter.pk)]
        self.assertNotIn('recipient_names', operation)
        self.assertNotIn('Анна', str(operation))
        self.assertEqual((operation['to'], operation['cc']), ([self.primary], self.copy))
        self.names.clear()
        page = self.client.get(response.url)
        self.assertContains(page, 'Анна &lt;Отдел&gt;', count=2)
        self.assertContains(page, 'Отдел выплат', count=2)
        self.assertFalse(self.api.confirmed)

    def test_manual_changes_drop_unselected_names_and_ignore_submitted_labels(self):
        self.names = {self.primary: 'Исходное имя', self.copy[0]: 'Прежняя копия',
                      'extra@example.test': 'Новый контакт'}
        _, data = self.draft()
        data['to_' + self.key] = 'EXTRA@example.test'
        data['cc_' + self.key] = 'custom@example.test'
        data['recipient_names'] = 'Поддельная подпись'
        data['override_' + self.key] = 'Согласовано'
        response = self.client.post(self.path('editor'), data.dict())
        group = Dispatch.objects.get()
        letter = group.letters.get()
        self.assertEqual(letter.recipient_names, {'extra@example.test': 'Новый контакт'})
        page = self.client.get(response.url)
        self.assertContains(page, 'Новый контакт &lt;EXTRA@example.test&gt;')
        self.assertContains(page, 'custom@example.test')
        for wrong in ('Прежняя копия', 'Исходное имя', 'Поддельная подпись'):
            self.assertNotContains(page, wrong)
        proof = dispatch.approval_id(group)
        dispatch.confirm(group.pk, self.user, proof, recipients=proof)
        self.user.groups.add(Group.objects.get_or_create(name='Администраторы')[0])
        details = self.client.get(reverse('summaries:analytics_mail_detail', args=[letter.pk]))
        self.assertContains(details, 'Новый контакт &lt;EXTRA@example.test&gt;')
        self.assertNotContains(details, 'Исходное имя')

    def test_same_address_in_two_branches_keeps_the_matching_name(self):
        self.batch(2)
        BranchMapping.objects.create(branch='Санкт-Петербург', approved_by=self.user, ref=4001, active=True)
        InsuranceRequest.objects.filter(item_no=2).update(branch='Санкт-Петербург')
        self.primary = 'office@example.test'
        base = self.lookup.side_effect

        def resolve(payload):
            response = base(payload)
            response['recipient_names'] = {self.primary: 'Регион' if payload['branch_ref'] == 4000 else 'Петербург'}
            return response

        self.lookup.side_effect = resolve
        group = self.prepare(mode='batch_separate')
        self.assertEqual([l.recipient_names[self.primary] for l in group.letters.order_by('items__position')],
                         ['Регион', 'Петербург'])

    def test_optional_names_do_not_block_legacy_previews(self):
        for malformed in (None, ['invalid'], {self.primary: 123}):
            self.names = malformed
            page = self.client.get(self.path('editor'))
            self.assertEqual(self.variant(page)['recipient_names'], {})
            self.assertContains(page, self.primary)
        group = self.prepare()
        self.assertNotIn('recipient_names', group.letters.get().content)
        self.assertContains(self.client.get(self.path('detail', group.pk)), self.primary)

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
