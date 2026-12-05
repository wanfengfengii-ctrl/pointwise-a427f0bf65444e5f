from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from tests import WorkshopCase, observed


class DispatchTests(WorkshopCase):
    def test_independent_moves(self):
        for order in (('east', 'west'), ('west', 'east')):
            with self.subTest(order=order):
                self.fresh()
                _, batch = self.setup_batch('independent')
                east = self.submit(self.preview(batch, 'A', 'A-go', html=True), '/issue', ticket='east')
                west = self.submit(self.preview(batch, 'B', 'B-go', side='west', html=True),
                                   '/issue', ticket='west')
                pages = {'east': east, 'west': west}
                for number, page in pages.items():
                    self.assertEqual(page.status, 200)
                    self.assertIn(f'data-ticket="{number}"', page.body)
                    self.assertIn('data-executable="true"', page.body)
                before = self.workspace(batch)
                self.assertEqual(before['positions'], {'A': 'a', 'B': 'b'})
                self.assertEqual(before['pending'], ['east', 'west'])
                for sequence, number in enumerate(order, start=1):
                    settled = self.submit(pages[number], '/arrive', outcome='arrived')
                    self.assertEqual(settled.status, 200)
                    self.assertIn('data-executable="false"', settled.body)
                    self.assertEqual(self.lookup(batch, number)['ticket']['arrival_seq'], sequence)
                self.assertEqual(self.workspace(batch)['positions'], {'A': 'x', 'B': 'y'})
                sheet = self.close_batch(batch)['sheet']
                self.assertEqual([entry['ticket'] for entry in sheet['arrivals']], list(order))

    def test_pending_crossing(self):
        _, batch = self.setup_batch()
        first = self.issue(batch, 'A', 'A-P', 'east')
        rejected = self.issue(batch, 'B', 'B-P', 'west-crossing', 409)
        self.assertEqual(rejected['code'], 'resource_conflict')
        self.assertIsNone(rejected['ticket'])
        self.assertIn('区域 P', rejected['message'])
        self.lookup(batch, 'west-crossing', 404)
        self.assertEqual(self.lookup(batch, 'east')['ticket'], first['ticket'])
        retry_same_car = self.issue(batch, 'A', 'A-strand', 'east-again', 409)
        self.assertEqual(retry_same_car['code'], 'car_pending')
        west = self.issue(batch, 'B', 'B-Q', 'west-quiet')
        self.assertEqual(west['ticket']['step']['destination'], 'r')
        workspace = self.workspace(batch)
        self.assertEqual(workspace['pending'], ['east', 'west-quiet'])
        self.assertEqual(workspace['positions'], {'A': 'a', 'B': 'b'})
        self.assertEqual(workspace['arrival_count'], 0)

    def test_release_then_issue(self):
        for outcome, a_bay, arrivals in (('released', 'a', 0), ('arrived', 'x', 1)):
            with self.subTest(outcome=outcome):
                self.fresh()
                _, batch = self.setup_batch()
                self.issue(batch, 'A', 'A-P', 'east')
                self.assertEqual(self.issue(batch, 'B', 'B-P', 'west', 409)['code'], 'resource_conflict')
                self.arrive('east', outcome)
                west = self.issue(batch, 'B', 'B-P', 'west')
                self.assertEqual(west['ticket']['outcome'], 'pending')
                workspace = self.workspace(batch)
                self.assertEqual(workspace['positions'], {'A': a_bay, 'B': 'b'})
                self.assertEqual(workspace['arrival_count'], arrivals)
                self.assertEqual(workspace['pending'], ['west'])

    def test_remaining_exit(self):
        _, batch = self.setup_batch('detour')
        expected = {'east_preview': 'ready', 'west_preview': 'ready', 'coissue': 'no_completion', 'ticket': None}
        east = self.preview(batch, 'A', 'A-in').json()
        west = self.preview(batch, 'B', 'B-in').json()
        self.assertEqual(east['step']['destination'], 'X')
        self.assertEqual(west['step']['destination'], 'Y')
        self.issue(batch, 'A', 'A-in', 'east')
        refusal = self.issue(batch, 'B', 'B-in', 'west-dead-end', 409)
        actual = {'east_preview': east['code'], 'west_preview': west['code'],
                  'coissue': refusal['code'], 'ticket': refusal['ticket']}
        self.assertEqual(actual, expected)
        self.lookup(batch, 'west-dead-end', 404)
        self.assertEqual(self.workspace(batch)['positions'], {'A': 'a', 'B': 'b'})
        around = self.issue(batch, 'B', 'B-around', 'west-around')
        west_step = around['ticket']['step']
        downstream_expected = {'west_waypoint': 'W', 'pending': ['east', 'west-around']}
        downstream_actual = {'west_waypoint': west_step['destination'], 'pending': self.workspace(batch)['pending']}
        self.assertEqual(downstream_actual, downstream_expected)
        observed('v5', {'east': east['step'], 'west': west['step'], 'detour': west_step}, expected, actual,
                 downstream_expected, downstream_actual,
                 ['dispatch/commitments.py', 'planning/reachability.py', 'dispatch/issuance.py'],
                 'A 在 X 须先经 Y，B 在 Y 须先经 X。B 去 W 会留下两个出口供 A 先行。')

    def test_detour_completes(self):
        for order in (('east', 'west'), ('west', 'east')):
            with self.subTest(order=order):
                self.fresh()
                _, batch = self.setup_batch('detour')
                self.issue(batch, 'A', 'A-in', 'east')
                self.issue(batch, 'B', 'B-around', 'west')
                for number in order:
                    self.arrive(number)
                self.assertEqual(self.workspace(batch)['positions'], {'A': 'X', 'B': 'W'})
                steps = [('A', 'A-out', 'a-out'), ('A', 'A-finish', 'a-finish'),
                         ('B', 'B-join', 'b-join'), ('B', 'B-out', 'b-out'), ('B', 'B-finish', 'b-finish')]
                for car, lane, number in steps:
                    self.perform(batch, car, lane, number)
                sheet = self.close_batch(batch)['sheet']
                self.assertEqual(sheet['positions'], {'A': 'TA', 'B': 'TB'})
                self.assertEqual([entry['ticket'] for entry in sheet['arrivals']],
                                 [*order, 'a-out', 'a-finish', 'b-join', 'b-out', 'b-finish'])

    def test_simultaneous_requests_preserve_crossing(self):
        _, batch = self.setup_batch()
        barrier = Barrier(2, timeout=5)

        def post(car, lane, number):
            barrier.wait()
            return self.request('/issue', data={'batch': batch, 'car': car, 'lane': lane, 'ticket': number})

        with ThreadPoolExecutor(max_workers=2) as pool:
            east = pool.submit(post, 'A', 'A-P', 'east')
            west = pool.submit(post, 'B', 'B-P', 'west')
            replies = [east.result(), west.result()]
        self.assertEqual(sorted(reply.status for reply in replies), [201, 409])
        issued = next(reply.json()['ticket'] for reply in replies if reply.status == 201)
        denied = next(reply.json() for reply in replies if reply.status == 409)
        self.assertEqual(denied['code'], 'resource_conflict')
        self.assertEqual(self.workspace(batch)['pending'], [issued['number']])
        self.assertEqual(self.workspace(batch)['positions'], {'A': 'a', 'B': 'b'})
