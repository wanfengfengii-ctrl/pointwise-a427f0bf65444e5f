from tests import WorkshopCase, forms, observed


class WorkPageTests(WorkshopCase):
    def test_preview_and_receipt(self):
        _, batch = self.setup_batch()
        preview = self.preview(batch, 'A', 'A-P', html=True)
        refreshed = self.preview(batch, 'A', 'A-P', html=True)
        self.assertEqual(preview.body, refreshed.body)
        self.assertIn('data-preview="ready"', refreshed.body)
        self.assertNotIn('data-executable="true"', refreshed.body)
        self.assertEqual(forms(refreshed.body, '/arrive'), [])
        self.lookup(batch, 'east-1', 404)
        self.assertEqual(self.arrive('east-1', status=404)['code'], 'unknown_ticket')
        original = self.submit(refreshed, '/issue', ticket='east-1')
        self.assertEqual(original.status, 200)
        self.assertIn('/lookup?', original.url)
        self.assertIn('data-ticket="east-1"', original.body)
        self.assertIn('data-executable="true"', original.body)
        self.assertIn('A 从 a 经 A-P 到 x', original.body)
        lookup = self.request('/lookup', query={'batch': batch, 'ticket': 'east-1'}, html=True)
        self.assertEqual(original.body, lookup.body)
        report = self.submit(lookup, '/arrive', outcome='released')
        self.assertEqual(report.status, 200)
        self.assertIn('data-outcome="released"', report.body)
        self.assertFalse(forms(report.body, '/arrive'))
        self.assertEqual(self.workspace(batch)['positions'], {'A': 'a', 'B': 'b'})
        self.assertEqual(self.workspace(batch)['arrival_count'], 0)

    def test_rejected_preview(self):
        _, batch = self.setup_batch()
        west = self.preview(batch, 'B', 'B-P', side='west', html=True)
        self.assertEqual(len(forms(west.body, '/issue')), 1)
        east = self.submit(self.preview(batch, 'A', 'A-P', html=True), '/issue', ticket='east')
        self.assertEqual(east.status, 200)
        self.assertIn('data-executable="true"', east.body)
        refusal = self.submit(west, '/issue', ticket='west')
        actual = {'status': refusal.status, 'reason': 'data-code="resource_conflict"' in refusal.body,
                  'can_execute': 'data-executable="true"' in refusal.body,
                  'arrival_form_count': len(forms(refusal.body, '/arrive'))}
        expected = {'status': 409, 'reason': True, 'can_execute': False, 'arrival_form_count': 0}
        self.assertEqual(actual, expected)
        self.assertIn('区域 P', refusal.body)
        self.assertNotIn('data-ticket="west"', refusal.body)
        self.assertEqual(self.arrive('west', status=404)['code'], 'unknown_ticket')
        denied = self.lookup(batch, 'west', 404)
        original = self.lookup(batch, 'east')['ticket']
        workspace = self.workspace(batch)
        downstream_actual = {'denied': denied['code'], 'east': original['outcome'],
                             'pending': workspace['pending'], 'positions': workspace['positions']}
        downstream_expected = {'denied': 'unknown_ticket', 'east': 'pending', 'pending': ['east'],
                               'positions': {'A': 'a', 'B': 'b'}}
        self.assertEqual(downstream_actual, downstream_expected)
        observed('v4.rejected_preview', {'saved_form': forms(west.body, '/issue')[0], 'east': original['step']},
                 expected, actual, downstream_expected, downstream_actual,
                 ['web/preview_page.py', 'web/work_page.py', 'dispatch/issuance.py', 'dispatch/commitments.py'],
                 '保留的西侧表单仍是候选。两步都经过 P 时，已经领出的东单保有现场资格。')

    def test_issue_replay(self):
        _, batch = self.setup_batch()
        preview = self.preview(batch, 'A', 'A-P', html=True)
        initial = self.issue(batch, 'A', 'A-P', 'same')['ticket']
        repeated = self.submit(preview, '/issue', ticket='same')
        self.assertEqual(repeated.status, 200)
        self.assertIn('data-ticket="same"', repeated.body)
        replay = self.issue(batch, 'A', 'A-P', 'same', 200)
        self.assertEqual(replay['code'], 'issue_replay')
        self.assertEqual(replay['ticket'], initial)
        for car, lane in (('A', 'A-strand'), ('B', 'B-P')):
            self.assertEqual(self.issue(batch, car, lane, 'same', 409)['code'], 'ticket_mismatch')
        other_revision, other_batch = self.setup_batch()
        self.assertGreater(other_revision, 1)
        self.assertEqual(self.issue(other_batch, 'A', 'A-P', 'same', 409)['code'], 'ticket_mismatch')
        self.lookup(other_batch, 'same', 404)
        self.assertEqual(self.workspace(batch)['pending'], ['same'])
        self.arrive('same', 'released')
        settled = self.issue(batch, 'A', 'A-P', 'same', 200)['ticket']
        self.assertEqual(settled['outcome'], 'released')
        self.assertEqual(settled['step'], initial['step'])

    def test_restart_lookup(self):
        _, batch = self.setup_batch()
        original = self.issue(batch, 'A', 'A-P', 'east')['ticket']
        self.restart()
        self.assertEqual(self.lookup(batch, 'east')['ticket'], original)
        page = self.request('/lookup', query={'batch': batch, 'ticket': 'east'}, html=True)
        self.assertEqual(len(forms(page.body, '/arrive')), 2)
        self.assertEqual(self.submit(page, '/arrive', outcome='arrived').status, 200)
        settled = self.lookup(batch, 'east')['ticket']
        self.assertEqual(settled['settled_bay'], 'x')
        self.restart()
        self.assertEqual(self.lookup(batch, 'east')['ticket'], settled)
        self.assertEqual(self.workspace(batch)['positions']['A'], 'x')

    def test_release_no_movement(self):
        _, batch = self.setup_batch()
        self.perform(batch, 'B', 'B-P', 'b-first')
        self.issue(batch, 'A', 'A-P', 'a-cancelled')
        first = self.arrive('a-cancelled', 'released')
        self.assertEqual(first['ticket']['settled_bay'], 'a')
        self.assertIsNone(first['ticket']['arrival_seq'])
        self.assertEqual(self.arrive('a-cancelled', 'released'), first)
        self.assertEqual(self.arrive('a-cancelled', 'arrived', 409)['code'], 'outcome_conflict')
        self.assertEqual(self.workspace(batch)['positions'], {'A': 'a', 'B': 'y'})
        self.assertEqual(self.workspace(batch)['arrival_count'], 1)
        self.perform(batch, 'A', 'A-P', 'a-next')
        sheet = self.close_batch(batch)['sheet']
        self.assertEqual([entry['ticket'] for entry in sheet['arrivals']], ['b-first', 'a-next'])

    def test_duplicate_and_conflicting_arrival(self):
        _, batch = self.setup_batch()
        page = self.submit(self.preview(batch, 'A', 'A-P', html=True), '/issue', ticket='east')
        first = self.submit(page, '/arrive', outcome='arrived')
        again = self.submit(page, '/arrive', outcome='arrived')
        self.assertEqual(first.status, 200)
        self.assertEqual(first.body, again.body)
        rejected = self.submit(page, '/arrive', outcome='released')
        self.assertEqual(rejected.status, 409)
        self.assertIn('outcome_conflict', rejected.body)
        ticket = self.lookup(batch, 'east')['ticket']
        self.assertEqual(ticket['outcome'], 'arrived')
        self.assertEqual(ticket['arrival_seq'], 1)
        self.assertEqual(ticket['settled_bay'], 'x')
        workspace = self.workspace(batch)
        self.assertEqual(workspace['positions'], {'A': 'x', 'B': 'b'})
        self.assertEqual(workspace['arrival_count'], 1)

    def test_replay_after_later_move(self):
        _, batch = self.setup_batch()
        first = self.perform(batch, 'A', 'A-P', 'first')
        second = self.perform(batch, 'A', 'A-back', 'second')
        self.assertEqual(second['ticket']['arrival_seq'], 2)
        self.assertEqual(self.arrive('first'), first)
        self.assertEqual(self.arrive('first', 'released', 409)['code'], 'outcome_conflict')
        self.assertEqual(self.lookup(batch, 'first')['ticket']['settled_bay'], 'x')
        self.assertEqual(self.workspace(batch)['positions'], {'A': 'a', 'B': 'b'})
        self.assertEqual(self.workspace(batch)['arrival_count'], 2)
