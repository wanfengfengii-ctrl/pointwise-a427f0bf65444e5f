from tests import WorkshopCase, forms, observed, sample


class CloseoutTests(WorkshopCase):
    def get_sheet(self, number, status=200):
        return self.json_request('/handover', status, query={'number': number})

    def test_pending_then_handover(self):
        revision, batch = self.setup_batch('independent')
        self.perform(batch, 'A', 'A-go', 'east')
        self.issue(batch, 'B', 'B-go', 'west')
        request_page = self.request('/close', query={'batch': batch}, html=True)
        self.assertEqual(len(forms(request_page.body, '/close')), 1)
        early_page = self.submit(request_page, '/close')
        self.assertEqual(early_page.status, 409)
        self.assertIn('pending_tickets', early_page.body)
        self.assertIn('待结清原单：west', early_page.body)
        early = self.close_batch(batch, 409)
        self.assertIsNone(early['sheet'])
        self.assertEqual(early['eligibility']['pending'], ['west'])
        self.get_sheet(f'S-{batch}', 404)
        self.assertFalse(self.workspace(batch)['closed'])
        self.arrive('west')
        finish = self.close_batch(batch)['sheet']
        fetched = self.get_sheet(finish['number'])['sheet']
        self.assertEqual(fetched, finish)
        self.assertEqual(fetched['revision'], revision)
        expected = {'positions': {'A': 'x', 'B': 'y'}, 'arrivals': [
            {'sequence': 1, 'ticket': 'east', 'car': 'A', 'lane': 'A-go', 'source': 'a', 'destination': 'x'},
            {'sequence': 2, 'ticket': 'west', 'car': 'B', 'lane': 'B-go', 'source': 'b', 'destination': 'y'},
        ]}
        actual = {key: fetched[key] for key in expected}
        self.assertEqual(actual, expected)
        self.assertTrue(self.workspace(batch)['closed'])
        observed('v8', {'issue': ['east', 'west'], 'first_close_before': 'west'},
                 {'code': 'pending_tickets', 'sheet': None}, {'code': early['code'], 'sheet': early['sheet']},
                 expected, actual, ['closeout/eligibility.py', 'closeout/handover.py', 'closeout/ledger.py'],
                 '先报 east 后报 west，两步抵达各自目标，固定清单保留首次报到顺序。')

    def test_at_target_pending(self):
        fixture = sample('independent')
        revision = self.json_request('/publish', 201, data={'floor': fixture['floor']})['revision']
        opened = self.json_request('/open', 201, data={
            'revision': revision, 'cars': [{'car': 'A', 'start': 'x', 'goal': 'x'}],
        })
        batch = opened['batch']
        self.assertTrue(self.json_request('/close', query={'batch': batch})['ready'])
        self.issue(batch, 'A', 'A-return', 'out-and-back')
        rejected = self.close_batch(batch, 409)
        self.assertEqual(rejected['code'], 'pending_tickets')
        self.assertEqual(rejected['eligibility']['differences'], [])
        self.assertEqual(rejected['eligibility']['pending'], ['out-and-back'])
        self.assertIsNone(rejected['sheet'])
        self.get_sheet(f'S-{batch}', 404)
        self.arrive('out-and-back', 'released')
        self.assertTrue(self.json_request('/close', query={'batch': batch})['ready'])
        sheet = self.close_batch(batch)['sheet']
        self.assertEqual(sheet['positions'], {'A': 'x'})
        self.assertEqual(sheet['arrivals'], [])

    def test_off_target_no_pending(self):
        _, batch = self.setup_batch('independent')
        rejected = self.close_batch(batch, 409)
        self.assertEqual(rejected['code'], 'off_target')
        self.assertEqual(rejected['eligibility']['pending'], [])
        self.assertEqual(rejected['eligibility']['differences'], [
            {'car': 'A', 'actual': 'a', 'goal': 'x'}, {'car': 'B', 'actual': 'b', 'goal': 'y'},
        ])
        self.assertIsNone(rejected['sheet'])
        self.get_sheet(f'S-{batch}', 404)
        self.perform(batch, 'A', 'A-go', 'a')
        self.perform(batch, 'B', 'B-go', 'b')
        self.assertEqual(self.close_batch(batch)['sheet']['positions'], {'A': 'x', 'B': 'y'})

    def test_reverse_arrival_order(self):
        _, batch = self.setup_batch('independent')
        self.issue(batch, 'A', 'A-go', 'first-issued')
        self.issue(batch, 'B', 'B-go', 'second-issued')
        first_arrival = self.arrive('second-issued')
        self.arrive('first-issued')
        self.assertEqual(self.arrive('second-issued'), first_arrival)
        sheet = self.close_batch(batch)['sheet']
        self.assertEqual(sheet['arrivals'], [
            {'sequence': 1, 'ticket': 'second-issued', 'car': 'B', 'lane': 'B-go', 'source': 'b', 'destination': 'y'},
            {'sequence': 2, 'ticket': 'first-issued', 'car': 'A', 'lane': 'A-go', 'source': 'a', 'destination': 'x'},
        ])
        self.assertEqual(self.get_sheet(sheet['number'])['sheet'], sheet)

    def test_fixed_sheet_replay(self):
        revision, batch = self.setup_batch('independent')
        self.perform(batch, 'A', 'A-go', 'east')
        self.perform(batch, 'B', 'B-go', 'west')
        original = self.close_batch(batch)['sheet']
        self.setup_batch('crossing')
        replay = self.close_batch(batch, 200)
        self.assertEqual(replay['code'], 'close_replay')
        self.assertEqual(replay['sheet'], original)
        self.assertEqual(original['revision'], revision)
        self.assertEqual(self.issue(batch, 'A', 'A-return', 'new', 409)['code'], 'batch_closed')
        self.assertEqual(self.issue(batch, 'A', 'A-go', 'east', 200)['ticket']['outcome'], 'arrived')
        self.assertEqual(self.arrive('east')['ticket']['arrival_seq'], 1)
        self.assertEqual(self.get_sheet(original['number'])['sheet'], original)
        self.assertEqual(self.get_sheet(original['number'] + '-missing', 404)['code'], 'unknown_sheet')

    def test_restart_handover(self):
        _, batch = self.setup_batch('independent')
        self.perform(batch, 'A', 'A-go', 'east')
        self.perform(batch, 'B', 'B-go', 'west')
        sheet = self.close_batch(batch)['sheet']
        self.restart()
        self.assertEqual(self.get_sheet(sheet['number'])['sheet'], sheet)
        self.assertEqual(self.close_batch(batch, 200)['sheet'], sheet)
        page = self.request('/handover', query={'number': sheet['number']}, html=True)
        self.assertEqual(page.status, 200)
        self.assertIn('east', page.body)
        self.assertIn('west', page.body)
        self.assertLess(page.body.index('east'), page.body.index('west'))
