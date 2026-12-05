"""途中清口试办的端到端回归。

覆盖 CLEARANCE.md 与题面的全部关键口径：
- 试办声明校验（400）与普通批照常；
- 现场事件幂等、互斥、同号绑定、重开可查；
- 等待 409/state=waiting、待核 202/state=pending_check、已放行 201/state=granted；
- 两进程独立持久、答复丢弃、现场重启查回、馆台重开同参重投；
- 折返先成路径的 arrived 拒绝与 released 后普通领单；
- B 先报到、交场实走顺序与 clearance 依据分列；
- 提供的 clearance_lab observe/baseline/transport 入口。
"""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests import WorkshopCase

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from clearance_lab import CARS, FLOOR, TRIAL, Site, issue_fields, open_scene  # noqa: E402


def trial_scene(self):
    revision = self.json_request('/publish', 201, data={'floor': FLOOR})['revision']
    opened = self.json_request('/open', 201,
                                data={'revision': revision, 'cars': CARS, 'clearance': TRIAL})
    return revision, opened['batch']


class TrialDeclarationTests(WorkshopCase):
    def test_valid_trial_and_plain_batch(self):
        revision, batch = trial_scene(self)
        opened = self.json_request('/open', query={'batch': batch})
        self.assertEqual(opened['clearance'], TRIAL)
        plain = self.json_request('/open', 201, data={
            'revision': revision, 'cars': CARS})
        self.assertIsNone(plain['clearance'])
        # 表单提交的 clearance 为 JSON 文本同样受理。
        form_reply = self.request('/open', form=True, data={
            'revision': str(revision), 'cars': json.dumps(CARS),
            'clearance': json.dumps(TRIAL)})
        self.assertEqual(form_reply.status, 201, form_reply.body)
        self.assertEqual(form_reply.json()['clearance'], TRIAL)

    def test_bad_declarations(self):
        revision = self.json_request('/publish', 201, data={'floor': FLOOR})['revision']

        def open_with(clearance, cars=CARS, floor=None):
            rev = revision
            if floor is not None:
                rev = self.json_request('/publish', 201, data={'floor': floor})['revision']
            return self.json_request('/open', 400,
                                     data={'revision': rev, 'cars': cars, 'clearance': clearance})

        # 省略或显式 null 的 clearance 都按普通批处理；其余畸形声明 400。
        plain_null = self.json_request('/open', 201,
                                        data={'revision': revision, 'cars': CARS, 'clearance': None})
        self.assertIsNone(plain_null['clearance'])
        for bad in ({}, {'a_lane': 'A-P'}, {'a_lane': 'A-P', 'b_lane': 'B-P', 'x': 1},
                    {'a_lane': 'nope', 'b_lane': 'B-P'},
                    {'a_lane': 'A-P', 'b_lane': 'A-P'},
                    {'a_lane': '', 'b_lane': 'B-P'}):
            with self.subTest(bad=bad):
                self.assertEqual(open_with(bad)['code'], 'clearance_invalid')

        self.assertEqual(open_with(TRIAL, cars=CARS[:1])['code'], 'clearance_invalid')
        only_b = [c for c in CARS if c['car'] == 'B']
        self.assertEqual(open_with(TRIAL, cars=only_b)['code'], 'clearance_invalid')

        wrong_endpoint = json.loads(json.dumps(FLOOR))
        wrong_endpoint['lanes'][0]['destination'] = 'h'
        self.assertEqual(open_with(TRIAL, floor=wrong_endpoint)['code'], 'clearance_invalid')

        shared_bay = json.loads(json.dumps(FLOOR))
        shared_bay['lanes'][0]['bays'] = ['b']
        self.assertEqual(open_with(TRIAL, floor=shared_bay)['code'], 'clearance_invalid')

        two_areas = json.loads(json.dumps(FLOOR))
        two_areas['areas'] = ['P', 'Q']
        two_areas['lanes'][0]['areas'] = ['P', 'Q']
        two_areas['lanes'][1]['areas'] = ['P', 'Q']
        self.assertEqual(open_with(TRIAL, floor=two_areas)['code'], 'clearance_invalid')

        no_area = json.loads(json.dumps(FLOOR))
        no_area['lanes'][0]['areas'] = []
        self.assertEqual(open_with(TRIAL, floor=no_area)['code'], 'clearance_invalid')

        colliding_endpoints = {
            'bays': ['a', 'b', 'g', 'h'], 'areas': ['P'],
            'lanes': [
                {'id': 'A-P', 'source': 'a', 'destination': 'b', 'areas': ['P'], 'cars': ['A']},
                {'id': 'B-P', 'source': 'b', 'destination': 'h', 'areas': ['P'], 'cars': ['B']},
            ],
        }
        colliding_cars = [{'car': 'A', 'start': 'a', 'goal': 'b'},
                         {'car': 'B', 'start': 'b', 'goal': 'h'}]
        self.assertEqual(open_with(TRIAL, cars=colliding_cars,
                                    floor=colliding_endpoints)['code'], 'clearance_invalid')


class LocalClearanceFlowTests(WorkshopCase):
    """单服务（无 --field-url）下 /clearance 与 /issue 共用本库的进程内口径。"""

    def test_local_happy_path_and_sheet_basis(self):
        _, batch = trial_scene(self)
        self.issue(batch, 'A', 'A-P', 'a1')
        waiting = self.json_request('/issue', 409,
                                    data={'batch': batch, 'car': 'B', 'lane': 'B-P', 'ticket': 'b0'})
        self.assertEqual(waiting['state'], 'waiting')
        self.assertEqual(waiting['ticket'], None)
        c1 = self.request('/clearance', data={'batch': batch, 'ticket': 'a1',
                                              'event': 'c1', 'action': 'clear'})
        self.assertEqual(c1.status, 201, c1.body)
        self.assertEqual(c1.json()['receipt'],
                         {'batch': batch, 'ticket': 'a1', 'event': 'c1', 'action': 'clear'})
        replay = self.request('/clearance', data={'batch': batch, 'ticket': 'a1',
                                                  'event': 'c1', 'action': 'clear'})
        self.assertEqual((replay.status, replay.json()['code']), (200, 'clearance_replay'))
        w1 = self.request('/clearance', data={'batch': batch, 'ticket': 'a1',
                                               'event': 'w1', 'action': 'waive'})
        self.assertEqual(w1.status, 201, w1.body)
        granted = self.json_request('/issue', 201,
                                   data={'batch': batch, 'car': 'B', 'lane': 'B-P', 'ticket': 'b1'})
        self.assertEqual(granted['state'], 'granted')
        self.assertEqual(granted['ticket']['number'], 'b1')
        workspace = self.workspace(batch)
        self.assertEqual(workspace['positions'], {'A': 'a', 'B': 'b'})
        self.assertEqual(workspace['pending'], ['a1', 'b1'])
        self.assertEqual(workspace['arrival_count'], 0)
        passage = self.json_request('/passage', query={'batch': batch, 'ticket': 'b1'})
        self.assertEqual(passage['state'], 'granted')
        self.assertEqual(passage['ticket']['step']['lane'], 'B-P')
        self.arrive('b1')
        self.arrive('a1')
        sheet = self.close_batch(batch)['sheet']
        self.assertEqual([e['ticket'] for e in sheet['arrivals']], ['b1', 'a1'])
        self.assertEqual(sheet['clearance'], [
            {'a_ticket': 'a1', 'b_ticket': 'b1', 'clear_event': 'c1', 'waive_event': 'w1'}])
        fetched = self.json_request('/handover', query={'number': sheet['number']})['sheet']
        self.assertEqual(fetched, sheet)

    def test_bad_clearance_requests(self):
        _, batch = trial_scene(self)
        self.issue(batch, 'A', 'A-P', 'a1')
        self.assertEqual(self.request('/clearance', data={'batch': batch, 'ticket': 'a1',
                                                          'event': 'c1', 'action': 'nope'}).status, 400)
        self.assertEqual(self.request('/clearance', data={'batch': 'x', 'ticket': 'a1',
                                                          'event': 'c1', 'action': 'clear'}).status, 400)
        self.assertEqual(self.json_request('/clearance', 404,
                                           query={'batch': batch, 'ticket': 'a1', 'event': 'missing'})['code'],
                         'unknown_event')
        self.assertEqual(self.json_request('/clearance', 404,
                                           query={'batch': batch + 99, 'ticket': 'a1'})['code'],
                         'unknown_clearance_case')


class TrialPair(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory(prefix='clearance-test-')
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.field = Site(root / 'field.sqlite3', '--role', 'field')
        self.hall = Site(root / 'hall.sqlite3', '--field-url', self.field.base)
        self.field.start()
        self.hall.start()
        self.addCleanup(self._stop_all)
        self.batch = open_scene(self.hall.send, trial=True)

    def _stop_all(self):
        self.hall.stop()
        self.field.stop()

    def clearance(self, ticket, event, action):
        return self.field.send('/clearance', data={'batch': self.batch, 'ticket': ticket,
                                                    'event': event, 'action': action})

    def passage(self, ticket, html=False):
        return self.field.send('/passage', query={'batch': self.batch, 'ticket': ticket}, html=html)

    def issue(self, car, ticket, lane=None, status=201):
        fields = issue_fields(self.batch, car, ticket)
        if lane is not None:
            fields['lane'] = lane
        reply = self.hall.send('/issue', data=fields)
        self.assertEqual(reply.status, status, reply.body)
        return reply.json()

    def arrive(self, ticket, outcome='arrived', status=200):
        reply = self.hall.send('/arrive', data={'ticket': ticket, 'outcome': outcome})
        self.assertEqual(reply.status, status, reply.body)
        return reply.json()

    def reopen_field(self):
        self.field.stop()
        self.field.start()

    def reopen_hall(self):
        self.hall.stop()
        self.hall.start()


class HappyPairTests(TrialPair):
    def test_events_grant_replay_and_persistent_lookup(self):
        self.issue('A', 'a1')
        first = self.clearance('a1', 'c1', 'clear')
        self.assertEqual(first.status, 201)
        self.assertEqual(first.json()['receipt'],
                         {'batch': self.batch, 'ticket': 'a1', 'event': 'c1', 'action': 'clear'})
        again = self.clearance('a1', 'c1', 'clear')
        self.assertEqual((again.status, again.json()['code']), (200, 'clearance_replay'))
        changed = self.clearance('a1', 'c1', 'waive')
        self.assertEqual(changed.status, 409)
        self.assertEqual(changed.json()['code'], 'event_mismatch')

        case = self.field.send('/clearance', query={'batch': self.batch, 'ticket': 'a1'})
        self.assertEqual(case.status, 200)
        self.assertEqual(case.json()['case']['state'], 'waiting')

        self.assertEqual(self.clearance('a1', 'w1', 'waive').status, 201)
        ready = self.field.send('/clearance', query={'batch': self.batch, 'ticket': 'a1'})
        view = ready.json()['case']
        self.assertEqual(view['state'], 'ready')
        self.assertTrue(view['eligible'])
        self.assertEqual(view['actions'], [])

        granted = self.issue('B', 'b1')
        self.assertEqual(granted['state'], 'granted')
        self.assertEqual(granted['ticket']['step'],
                         {'car': 'B', 'lane': 'B-P', 'source': 'b', 'destination': 'h'})

        replay = self.issue('B', 'b1', status=200)
        self.assertEqual(replay['code'], 'issue_replay')
        self.assertEqual(replay['ticket']['number'], 'b1')
        self.assertEqual(replay['state'], 'granted')

        second_b = self.hall.send('/issue', data=issue_fields(self.batch, 'B', 'b2'))
        self.assertEqual(second_b.status, 409)
        self.assertEqual(second_b.json()['code'], 'car_pending')

        mismatched = self.hall.send('/issue',
                                    data={**issue_fields(self.batch, 'B', 'b1'), 'lane': 'B-Q'})
        self.assertEqual(mismatched.status, 409)
        self.assertEqual(mismatched.json()['code'], 'ticket_mismatch')

        workspace = self.hall.send('/open', query={'batch': self.batch}).json()
        self.assertEqual(workspace['positions'], {'A': 'a', 'B': 'b'})
        self.assertEqual(workspace['pending'], ['a1', 'b1'])
        self.assertEqual(workspace['arrival_count'], 0)

        lookup = self.passage('b1')
        self.assertEqual(lookup.status, 200)
        body = lookup.json()
        self.assertEqual(body['state'], 'granted')
        self.assertEqual(body['ticket']['number'], 'b1')
        self.assertEqual(body['ticket']['step']['lane'], 'B-P')
        page = self.passage('b1', html=True)
        self.assertEqual(page.status, 200)
        self.assertIn('data-passage="granted"', page.body)
        self.assertIn('B-P', page.body)
        self.assertIn('data-ticket="b1"', page.body)

        # 现场库重开后同号同参仍可核回。
        self.reopen_field()
        reopened = self.passage('b1')
        self.assertEqual(reopened.status, 200)
        self.assertEqual(reopened.json()['ticket']['step']['lane'], 'B-P')

        # 馆台重开后同参重投取得同号指令；新原号仍被本车待结资格拒绝。
        self.reopen_hall()
        replay_after = self.issue('B', 'b1', status=200)
        self.assertEqual(replay_after['ticket'], granted['ticket'])
        new_number = self.hall.send('/issue', data=issue_fields(self.batch, 'B', 'b2'))
        self.assertEqual(new_number.status, 409)
        self.assertEqual(new_number.json()['code'], 'car_pending')

        # 放弃生效后晚到的折返决定被互斥拒绝，且原决定可查回。
        late_turn = self.clearance('a1', 't9', 'turn')
        self.assertEqual(late_turn.status, 409)
        self.assertEqual(late_turn.json()['code'], 'decision_conflict')
        receipt = self.field.send('/clearance', query={
            'batch': self.batch, 'ticket': 'a1', 'event': 'w1'})
        self.assertEqual(receipt.status, 200)
        self.assertEqual(receipt.json()['receipt']['action'], 'waive')


class BeforeCutTests(TrialPair):
    def test_field_down_at_application_is_pending_check(self):
        self.issue('A', 'a1')
        self.hall.stop()
        self.assertEqual(self.clearance('a1', 'c1', 'clear').status, 201)
        self.assertEqual(self.clearance('a1', 'w1', 'waive').status, 201)
        self.hall.start()
        self.field.stop()  # 申请 B 时现场停机
        try:
            reply = self.hall.send('/issue', data=issue_fields(self.batch, 'B', 'b1'))
        finally:
            self.hall.stop()
        self.assertEqual(reply.status, 202, reply.body)
        body = reply.json()
        self.assertEqual(body['state'], 'pending_check')
        self.assertIsNone(body['ticket'])
        # 馆台未登记 b1：重开馆台后仍可用同号正式申请（现场恢复且事实齐备则放行）。
        self.field.start()
        pending = self.passage('b1')
        self.assertEqual(pending.status, 202)
        self.assertEqual(pending.json()['state'], 'pending_check')
        page = self.passage('b1', html=True)
        self.assertEqual(page.status, 202)
        self.assertIn('data-passage="pending_check"', page.body)
        self.assertNotIn('B-P', page.body)
        self.assertNotIn('data-ticket="b1"', page.body)


class TurnFirstTests(TrialPair):
    def test_turn_first_blocks_early_grant_and_arrival(self):
        self.issue('A', 'a1')
        self.assertEqual(self.clearance('a1', 't1', 'turn').status, 201)
        # 晚到的实清口事实仍受理，但不能产生提前放行资格。
        self.assertEqual(self.clearance('a1', 'c1', 'clear').status, 201)

        waiting = self.hall.send('/issue', data=issue_fields(self.batch, 'B', 'b1'))
        self.assertEqual(waiting.status, 409)
        wbody = waiting.json()
        self.assertEqual(wbody['state'], 'waiting')
        self.assertIn('折返', wbody['message'])
        self.assertIsNone(wbody['ticket'])

        waived = self.clearance('a1', 'w1', 'waive')
        self.assertEqual(waived.status, 409)
        self.assertEqual(waived.json()['code'], 'decision_conflict')

        refused_arrival = self.hall.send('/arrive',
                                         data={'ticket': 'a1', 'outcome': 'arrived'})
        self.assertEqual(refused_arrival.status, 409)
        self.assertEqual(refused_arrival.json()['code'], 'turn_return_required')

        released = self.arrive('a1', 'released')
        self.assertEqual(released['ticket']['outcome'], 'released')
        self.assertEqual(released['ticket']['settled_bay'], 'a')
        self.assertIsNone(released['ticket']['arrival_seq'])
        workspace = self.hall.send('/open', query={'batch': self.batch}).json()
        self.assertEqual(workspace['positions']['A'], 'a')
        self.assertEqual(workspace['arrival_count'], 0)

        # 馆台把 A 结清同步给现场后，新途中操作不再受理。
        later = self.clearance('a1', 'c2', 'clear')
        self.assertEqual(later.status, 409)
        self.assertEqual(later.json()['code'], 'a_settled')

        # A 实返起位结清后，B 照常走普通领单（不是提前放行，无依据列）。
        b1 = self.issue('B', 'b1')
        self.assertEqual(b1['state'], 'granted')
        passage = self.passage('b1')
        self.assertEqual(passage.status, 202)
        self.assertEqual(passage.json()['state'], 'pending_check')

        self.arrive('b1')
        # A 再领新原号走 A-P 到位；先前 a1 的现场事实不替新单放行。
        a2 = self.issue('A', 'a2')
        self.assertEqual(a2['ticket']['number'], 'a2')
        self.arrive('a2')
        sheet = self.hall.send('/close', data={'batch': self.batch})
        self.assertEqual(sheet.status, 201, sheet.body)
        body = sheet.json()['sheet']
        self.assertEqual([e['ticket'] for e in body['arrivals']], ['b1', 'a2'])
        self.assertEqual(body['clearance'], [])
        self.assertEqual(body['positions'], {'A': 'g', 'B': 'h'})


class BFirstCloseTests(TrialPair):
    def test_b_arrives_first_then_close_lists_order_and_basis(self):
        self.issue('A', 'a1')
        self.clearance('a1', 'c1', 'clear')
        self.clearance('a1', 'w1', 'waive')
        self.issue('B', 'b1')

        b_arrival = self.arrive('b1')
        self.assertEqual(b_arrival['ticket']['arrival_seq'], 1)
        settled = self.passage('b1')
        self.assertEqual(settled.status, 200)
        self.assertEqual(settled.json()['state'], 'granted')
        self.assertEqual(settled.json()['ticket']['outcome'], 'arrived')
        page = self.passage('b1', html=True)
        self.assertIn('data-outcome="arrived"', page.body)
        self.assertNotIn('B-P', page.body)  # 已结清查回页只显示结局

        early_close = self.hall.send('/close', data={'batch': self.batch})
        self.assertEqual(early_close.status, 409)
        self.assertEqual(early_close.json()['code'], 'pending_tickets')

        a_arrival = self.arrive('a1')
        self.assertEqual(a_arrival['ticket']['arrival_seq'], 2)
        close_reply = self.hall.send('/close', data={'batch': self.batch})
        self.assertEqual(close_reply.status, 201, close_reply.body)
        sheet = close_reply.json()['sheet']
        self.assertEqual([e['ticket'] for e in sheet['arrivals']], ['b1', 'a1'])
        self.assertEqual([(e['sequence'], e['ticket']) for e in sheet['arrivals']],
                         [(1, 'b1'), (2, 'a1')])
        self.assertEqual(sheet['clearance'], [
            {'a_ticket': 'a1', 'b_ticket': 'b1', 'clear_event': 'c1', 'waive_event': 'w1'}])
        handover = self.hall.send('/handover', query={'number': sheet['number']})
        self.assertEqual(handover.status, 200)
        self.assertEqual(handover.json()['sheet'], sheet)
        handover_page = self.hall.send('/handover',
                                        query={'number': sheet['number']}, html=True)
        self.assertIn('data-clearance-basis', handover_page.body)
        self.assertIn('c1', handover_page.body)
        self.assertIn('w1', handover_page.body)

        # 两端重开后清单与现场查回均保持。
        self.reopen_hall()
        refetched = self.hall.send('/handover', query={'number': sheet['number']})
        self.assertEqual(refetched.json()['sheet'], sheet)
        self.reopen_field()
        passage = self.passage('b1')
        self.assertEqual(passage.status, 200)
        self.assertEqual(passage.json()['ticket']['outcome'], 'arrived')
        event_receipt = self.field.send('/clearance', query={
            'batch': self.batch, 'ticket': 'a1', 'event': 'c1'})
        self.assertEqual(event_receipt.status, 200)
        self.assertEqual(event_receipt.json()['receipt']['event'], 'c1')


class DrillOneOrderTests(TrialPair):
    """CLEARANCE.md 本地演练第一条的精确顺序：停馆台报 c1，重开后先等待，再 w1 放行。"""

    def test_disconnect_clear_then_wait_then_waive_grant_late_turn(self):
        self.issue('A', 'a1')
        self.hall.stop()
        self.assertEqual(self.clearance('a1', 'c1', 'clear').status, 201)
        self.hall.start()

        waiting = self.hall.send('/issue', data=issue_fields(self.batch, 'B', 'b1'))
        self.assertEqual(waiting.status, 409)
        self.assertEqual(waiting.json()['state'], 'waiting')

        self.assertEqual(self.clearance('a1', 'w1', 'waive').status, 201)
        granted = self.issue('B', 'b1')
        self.assertEqual(granted['state'], 'granted')

        workspace = self.hall.send('/open', query={'batch': self.batch}).json()
        self.assertEqual(workspace['positions'], {'A': 'a', 'B': 'b'})
        self.assertEqual(workspace['pending'], ['a1', 'b1'])
        self.assertEqual(workspace['arrival_count'], 0)

        late_turn = self.clearance('a1', 't-late', 'turn')
        self.assertEqual(late_turn.status, 409)
        self.assertEqual(late_turn.json()['code'], 'decision_conflict')


class NormalArrivalBranchTests(TrialPair):
    """A 不办折返、正常到位后，B 可照常走普通领单；网页三态可区分。"""

    def test_wait_html_then_a_arrives_then_b_ordinary(self):
        self.issue('A', 'a1')
        html_wait = self.hall.send(
            '/issue', data=issue_fields(self.batch, 'B', 'b-wait'), html=True)
        self.assertEqual(html_wait.status, 409)
        self.assertIn('data-state="waiting"', html_wait.body)
        self.assertIn('等待', html_wait.body)
        self.assertNotIn('data-ticket="b-wait"', html_wait.body)

        self.arrive('a1')  # A 正常到位 g，实走序号 1
        b1 = self.issue('B', 'b1')
        self.assertEqual(b1['state'], 'granted')
        # 普通路径放行没有提前依据，现场 /passage 无可核放行结果。
        passage = self.passage('b1')
        self.assertEqual(passage.status, 202)

        self.arrive('b1')
        sheet = self.hall.send('/close', data={'batch': self.batch})
        self.assertEqual(sheet.status, 201, sheet.body)
        body = sheet.json()['sheet']
        self.assertEqual([e['ticket'] for e in body['arrivals']], ['a1', 'b1'])
        self.assertEqual(body['clearance'], [])
        self.assertEqual(body['positions'], {'A': 'g', 'B': 'h'})


class PendingCheckHtmlTests(BeforeCutTests):
    def test_hall_html_pending_check_has_no_instruction(self):
        self.issue('A', 'a1')
        self.hall.stop()
        self.clearance('a1', 'c1', 'clear')
        self.clearance('a1', 'w1', 'waive')
        self.hall.start()
        self.field.stop()
        try:
            reply = self.hall.send('/issue', data=issue_fields(self.batch, 'B', 'b1'))
            page = self.hall.send('/issue', data=issue_fields(self.batch, 'B', 'b1'), html=True)
        finally:
            self.hall.stop()
        self.assertEqual(reply.status, 202)
        self.assertEqual(page.status, 202)
        self.assertIn('data-state="pending_check"', page.body)
        self.assertIn('待核', page.body)
        self.assertNotIn('data-ticket="b1"', page.body)
        self.assertNotIn('B-P', page.body)
        self.field.start()


class LabCliTests(unittest.TestCase):
    def _run_lab(self, *args):
        return subprocess.run(
            [sys.executable, '-B', str(ROOT / 'clearance_lab.py'), *args],
            cwd=str(ROOT), capture_output=True, text=True, timeout=120)

    def test_baseline_and_transport(self):
        for mode in (['baseline'], ['transport']):
            result = self._run_lab(*mode)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertIn('{', result.stdout)

    def test_observe_cli_both_cuts(self):
        before = self._run_lab('observe', 'before')
        self.assertEqual(before.returncode, 0, before.stderr + before.stdout)
        before_line = [line for line in before.stdout.splitlines() if line.startswith('{')][-1]
        before_d = json.loads(before_line)
        self.assertEqual(before_d['lookup'][0], 202)
        self.assertEqual(json.loads(before_d['lookup'][1])['state'], 'pending_check')
        self.assertEqual(before_d['page'][0], 202)

        after = self._run_lab('observe', 'after')
        self.assertEqual(after.returncode, 0, after.stderr + after.stdout)
        after_line = [line for line in after.stdout.splitlines() if line.startswith('{')][-1]
        after_d = json.loads(after_line)
        self.assertEqual(after_d['lookup'][0], 200)
        lookup = json.loads(after_d['lookup'][1])
        self.assertEqual(lookup['state'], 'granted')
        self.assertEqual(lookup['ticket']['number'], 'b1')
        self.assertEqual(lookup['ticket']['step']['lane'], 'B-P')
        self.assertEqual(after_d['page'][0], 200)
        self.assertIn('B-P', after_d['page'][1])


if __name__ == '__main__':
    unittest.main()
