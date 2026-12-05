from tests import WorkshopCase, forms, observed, sample


class PreparationTests(WorkshopCase):
    def test_prepare_two_sides(self):
        revision, batch = self.setup_batch()
        page = self.request('/open', query={'batch': batch}, html=True)
        self.assertEqual(page.status, 200)
        self.assertIn('side=east', page.body)
        self.assertIn('side=west', page.body)
        east = self.preview(batch, 'A', 'A-P').json()
        west = self.preview(batch, 'B', 'B-P', side='west').json()
        expected = {'revision': revision, 'goals': {'A': 'x', 'B': 'y'}, 'codes': ['ready', 'ready'],
                    'first': ['A-P', 'B-P']}
        actual = {'revision': east['revision'], 'goals': east['goals'], 'codes': [east['code'], west['code']],
                  'first': [east['step']['lane'], west['step']['lane']]}
        self.assertEqual(actual, expected)
        self.assertEqual(west['revision'], revision)
        self.assertEqual(west['goals'], east['goals'])
        self.assertEqual(east['plan'], [{'car': 'B', 'lane': 'B-P', 'source': 'b', 'destination': 'y'}])
        self.assertEqual(west['plan'], [{'car': 'A', 'lane': 'A-P', 'source': 'a', 'destination': 'x'}])
        html = self.preview(batch, 'B', 'B-P', side='west', html=True)
        self.assertEqual(len(forms(html.body, '/issue')), 1)
        self.assertEqual(forms(html.body, '/arrive'), [])
        expected_state = {'positions': {'A': 'a', 'B': 'b'}, 'pending': [], 'arrival_count': 0}
        workspace = self.workspace(batch)
        state = {key: workspace[key] for key in expected_state}
        self.assertEqual(state, expected_state)
        observed('v1', {'cars': sample()['cars'], 'lanes': ['A-P', 'B-P']}, expected, actual,
                 expected_state, state, ['planning/preview.py', 'planning/reachability.py', 'web/requests.py'],
                 '单独实走任一首步后，另一辆车可经 P 走一步到目标。两个试走不登记实走。')

    def test_bad_endpoint(self):
        revision, batch = self.setup_batch()
        original = self.json_request('/publish', query={'revision': revision})
        fixture = sample()
        fixture['floor']['lanes'][0]['destination'] = 'missing'
        rejected = self.json_request('/publish', 400, data={'floor': fixture['floor']})
        self.assertEqual(rejected['code'], 'invalid_floor')
        self.assertIn('终点', rejected['message'])
        self.assertIn('missing', rejected['message'])
        self.assertEqual(self.json_request('/publish', 404, query={'revision': revision + 1})['code'],
                         'unknown_revision')
        self.assertEqual(self.json_request('/publish', query={'revision': revision}), original)
        opened = self.json_request('/open', 201, data={'revision': revision, 'cars': fixture['cars']})
        self.assertEqual(opened['revision'], revision)
        self.assertNotEqual(opened['batch'], batch)
        repaired = self.json_request('/publish', 201, data={'floor': sample()['floor']})
        self.assertEqual(repaired['revision'], revision + 1)

    def test_unknown_area(self):
        revision, _ = self.setup_batch()
        floor = sample()['floor']
        floor['lanes'][0]['areas'] = ['unmarked-corner']
        response = self.json_request('/publish', 400, data={'floor': floor})
        self.assertIn('unmarked-corner', response['message'])
        self.json_request('/publish', 404, query={'revision': revision + 1})
        floor['lanes'][0]['areas'] = ['P']
        floor['lanes'][0]['bays'] = ['unmarked-bay']
        response = self.json_request('/publish', 400, data={'floor': floor})
        self.assertIn('unmarked-bay', response['message'])
        self.json_request('/publish', 404, query={'revision': revision + 1})

    def test_revision_binding(self):
        earlier, original = self.setup_batch()
        fixture = sample()
        fixture['floor']['lanes'][0]['cars'] = ['B']
        revised = self.json_request('/publish', 201, data={'floor': fixture['floor']})['revision']
        self.assertGreater(revised, earlier)
        new = self.json_request('/open', 201, data={'revision': revised, 'cars': fixture['cars']})['batch']
        for side in ('east', 'west'):
            with self.subTest(side=side):
                old_preview = self.preview(original, 'A', 'A-P', side=side).json()
                new_preview = self.preview(new, 'A', 'A-P', side=side).json()
                self.assertEqual((old_preview['revision'], old_preview['code']), (earlier, 'ready'))
                self.assertEqual((new_preview['revision'], new_preview['code']), (revised, 'forbidden_car'))
        self.issue(original, 'A', 'A-P', 'old-map')
        self.assertEqual(self.issue(new, 'A', 'A-P', 'new-map', 409)['code'], 'forbidden_car')

    def test_reopen_workspace(self):
        revision, batch = self.setup_batch()
        floor = self.json_request('/publish', query={'revision': revision})
        before = self.workspace(batch)
        self.restart()
        self.restart()
        self.assertEqual(self.workspace(batch), before)
        self.assertEqual(self.json_request('/publish', query={'revision': revision}), floor)
        self.json_request('/publish', 404, query={'revision': revision + 1})
        self.json_request('/open', 404, query={'batch': batch + 1})
        new_revision, new_batch = self.setup_batch('independent')
        self.assertEqual((new_revision, new_batch), (revision + 1, batch + 1))
        self.assertEqual(self.workspace(batch), before)
        self.assertEqual(self.workspace(new_batch)['revision'], new_revision)

    def test_invalid_batch(self):
        fixture = sample()
        revision = self.json_request('/publish', 201, data={'floor': fixture['floor']})['revision']
        empty = self.json_request('/open', 400, data={'revision': revision, 'cars': []})
        self.assertEqual(empty['code'], 'no_cars')
        for changes in ({'start': 'a'}, {'goal': 'x'}, {'car': 'A'}, {'start': 'missing'}, {'goal': 'missing'}):
            with self.subTest(changes=changes):
                cars = [fixture['cars'][0], {**fixture['cars'][1], **changes}]
                response = self.json_request('/open', 400, data={'revision': revision, 'cars': cars})
                self.assertEqual(response['code'], 'invalid_batch')
        self.json_request('/open', 404, data={'revision': revision + 1, 'cars': fixture['cars']})
        self.json_request('/open', 404, query={'batch': 1})
        opened = self.json_request('/open', 201, data={'revision': revision, 'cars': fixture['cars']})
        self.assertEqual(opened['batch'], 1)
        self.assertEqual(opened['positions'], {'A': 'a', 'B': 'b'})

    def test_single_car(self):
        fixture = sample()
        revision = self.json_request('/publish', 201, data={'floor': fixture['floor']})['revision']
        opened = self.json_request('/open', 201, data={'revision': revision, 'cars': fixture['cars'][:1]})
        batch = opened['batch']
        self.assertEqual(opened['positions'], {'A': 'a'})
        response = self.preview(batch, 'A', 'A-via-b').json()
        self.assertEqual(response['code'], 'ready')
        self.assertEqual(response['plan'], [])
        self.perform(batch, 'A', 'A-via-b', 'solo')
        self.assertEqual(self.close_batch(batch)['sheet']['positions'], {'A': 'x'})

    def test_no_exit(self):
        fixture = sample()
        revision = self.json_request('/publish', 201, data={'floor': fixture['floor']})['revision']
        batch = self.json_request('/open', 201, data={
            'revision': revision, 'cars': [{'car': 'A', 'start': 'z', 'goal': 'x'}],
        })['batch']
        self.assertEqual(self.preview(batch, 'A').json()['code'], 'no_exit')
        self.assertEqual(self.preview(batch, 'A', 'A-P').json()['code'], 'wrong_source')
        page = self.preview(batch, 'A', html=True)
        self.assertIn('没有可走出口', page.body)
        self.assertFalse(forms(page.body, '/issue'))
        self.assertFalse(forms(page.body, '/arrive'))

    def test_unreachable_preview(self):
        _, batch = self.setup_batch()
        preview = self.preview(batch, 'A', 'A-strand').json()
        self.assertEqual(preview['code'], 'unreachable')
        self.assertEqual(preview['step']['destination'], 'z')
        self.assertEqual(preview['plan'], [])
        page = self.preview(batch, 'A', 'A-strand', html=True)
        self.assertFalse(forms(page.body, '/issue'))
        self.assertFalse(forms(page.body, '/arrive'))
        self.assertEqual(self.issue(batch, 'A', 'A-strand', 'strand', 409)['code'], 'no_completion')
        transit = self.preview(batch, 'A', 'A-via-b').json()
        self.assertEqual(transit['code'], 'blocked_bay')
        self.assertIn('展位 b', transit['message'])
        self.assertEqual(self.workspace(batch)['pending'], [])
