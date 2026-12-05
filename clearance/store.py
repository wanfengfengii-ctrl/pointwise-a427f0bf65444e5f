"""现场清口事件、A 试办案件与 B 提前放行副本的持久存储。

同一份表结构会在馆台库与现场库各初始化一次：
- 现场库是事件与 ``/passage`` 查回的权威存储；
- 馆台库用 ``passage_grants`` 记录“实际用于正式放行”的依据，供交场清单固定。
"""
import json
import sqlite3
from dataclasses import dataclass

ACTIONS = ('clear', 'turn', 'waive')
ACTION_LABELS = {
    'clear': '车尾实清口',
    'turn': '办理折返',
    'waive': '放弃折返',
}


def init_clearance_schema(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS clearance_trials (
            batch INTEGER PRIMARY KEY,
            a_lane TEXT NOT NULL,
            b_lane TEXT NOT NULL
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS clearance_cases (
            batch INTEGER NOT NULL,
            a_ticket TEXT NOT NULL,
            a_lane TEXT,
            b_lane TEXT,
            a_outcome TEXT NOT NULL DEFAULT 'pending',
            PRIMARY KEY (batch, a_ticket)
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS clearance_events (
            event TEXT PRIMARY KEY NOT NULL,
            batch INTEGER NOT NULL,
            a_ticket TEXT NOT NULL,
            action TEXT NOT NULL CHECK (action IN ('clear', 'turn', 'waive')),
            receipt TEXT NOT NULL,
            seq INTEGER NOT NULL,
            UNIQUE (batch, a_ticket, action)
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS passage_grants (
            b_ticket TEXT PRIMARY KEY NOT NULL,
            batch INTEGER NOT NULL,
            car TEXT NOT NULL,
            lane TEXT NOT NULL,
            source TEXT NOT NULL,
            destination TEXT NOT NULL,
            a_ticket TEXT NOT NULL,
            clear_event TEXT NOT NULL,
            waive_event TEXT NOT NULL,
            outcome TEXT NOT NULL DEFAULT 'pending',
            settled_bay TEXT,
            arrival_seq INTEGER,
            basis_json TEXT NOT NULL
        )
    ''')


@dataclass(frozen=True)
class RecordResult:
    status: int
    code: str
    message: str
    receipt: dict | None = None
    created: bool = False


def _receipt(receipt_text) -> dict:
    return json.loads(receipt_text)


class ClearanceStore:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    # ---- 试办与 A 案件登记（馆台 → 现场的交接副本） ----

    def register_trial(self, batch: int, a_lane: str, b_lane: str) -> None:
        self.db.execute('''
            INSERT INTO clearance_trials(batch, a_lane, b_lane) VALUES (?, ?, ?)
            ON CONFLICT(batch) DO UPDATE SET a_lane = excluded.a_lane,
                                             b_lane = excluded.b_lane
        ''', (batch, a_lane, b_lane))

    def register_a_case(self, batch: int, a_ticket: str,
                        a_lane: str | None = None, b_lane: str | None = None) -> None:
        self.db.execute('''
            INSERT INTO clearance_cases(batch, a_ticket, a_lane, b_lane)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(batch, a_ticket) DO UPDATE SET
                a_lane = COALESCE(excluded.a_lane, clearance_cases.a_lane),
                b_lane = COALESCE(excluded.b_lane, clearance_cases.b_lane)
        ''', (batch, a_ticket, a_lane, b_lane))

    def set_a_outcome(self, batch: int, a_ticket: str, outcome: str) -> None:
        self.db.execute(
            'UPDATE clearance_cases SET a_outcome = ? WHERE batch = ? AND a_ticket = ?',
            (outcome, batch, a_ticket),
        )

    # ---- 现场事件 ----

    def get_event_row(self, event: str):
        return self.db.execute(
            'SELECT batch, a_ticket, action, receipt FROM clearance_events WHERE event = ?',
            (event,),
        ).fetchone()

    def get_event(self, event: str) -> dict | None:
        row = self.get_event_row(event)
        if row is None:
            return None
        return {'batch': row[0], 'a_ticket': row[1], 'action': row[2],
                'receipt': _receipt(row[3])}

    def record_event(self, batch: int, a_ticket: str, event: str, action: str) -> RecordResult:
        receipt = {'batch': batch, 'ticket': a_ticket, 'event': event, 'action': action}
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            existing = self.get_event_row(event)
            if existing is not None:
                if (existing[0], existing[1], existing[2]) == (batch, a_ticket, action):
                    return RecordResult(200, 'clearance_replay',
                                        '同一现场事件原号已受理，返回原回执。',
                                        _receipt(existing[3]), False)
                return RecordResult(409, 'event_mismatch',
                                    f'现场事件原号 {event} 已绑定其他批号、A 原单或动作，不能改参。')

            case = self.db.execute(
                'SELECT a_outcome FROM clearance_cases WHERE batch = ? AND a_ticket = ?',
                (batch, a_ticket),
            ).fetchone()
            if case is None:
                self.db.execute(
                    'INSERT INTO clearance_cases(batch, a_ticket) VALUES (?, ?)',
                    (batch, a_ticket),
                )
                a_outcome = 'pending'
            else:
                a_outcome = case[0]
            if a_outcome in ('arrived', 'released'):
                return RecordResult(
                    409, 'a_settled',
                    f'A 首单 {a_ticket} 已结清（{a_outcome}），不再受理新的途中操作。',
                )

            same_action = self.db.execute(
                'SELECT event FROM clearance_events WHERE batch = ? AND a_ticket = ? AND action = ?',
                (batch, a_ticket, action),
            ).fetchone()
            if same_action is not None:
                return RecordResult(
                    409, 'event_action_duplicate',
                    f'本 A 原单已有 {ACTION_LABELS[action]} 事件 {same_action[0]}；'
                    '同一事件原号同参重投才返回原回执。',
                )

            if action in ('turn', 'waive'):
                other = 'waive' if action == 'turn' else 'turn'
                prior = self.db.execute(
                    'SELECT event FROM clearance_events WHERE batch = ? AND a_ticket = ? AND action = ?',
                    (batch, a_ticket, other),
                ).fetchone()
                if prior is not None:
                    return RecordResult(
                        409, 'decision_conflict',
                        f'折返与放弃折返互斥：已受理{ACTION_LABELS[other]}事件 {prior[0]}，'
                        f'不能再报送{ACTION_LABELS[action]}。',
                    )

            sequence = self.db.execute(
                'SELECT COALESCE(MAX(seq), 0) + 1 FROM clearance_events',
            ).fetchone()[0]
            self.db.execute(
                'INSERT INTO clearance_events(event, batch, a_ticket, action, receipt, seq) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                (event, batch, a_ticket, action,
                 json.dumps(receipt, ensure_ascii=False), sequence),
            )
        return RecordResult(201, 'clearance_recorded', '现场途中事件已受理。', receipt, True)

    def case_view(self, batch: int, a_ticket: str) -> dict | None:
        case = self.db.execute(
            'SELECT a_outcome FROM clearance_cases WHERE batch = ? AND a_ticket = ?',
            (batch, a_ticket),
        ).fetchone()
        rows = self.db.execute(
            'SELECT event, action, receipt FROM clearance_events '
            'WHERE batch = ? AND a_ticket = ? ORDER BY seq',
            (batch, a_ticket),
        ).fetchall()
        if case is None and not rows:
            return None
        facts = {action: None for action in ACTIONS}
        events = []
        for event, action, receipt_text in rows:
            receipt = json.loads(receipt_text)
            events.append(receipt)
            facts[action] = {'event': event, 'receipt': receipt}
        a_outcome = case[0] if case is not None else 'pending'
        turn_event = facts['turn']['event'] if facts['turn'] else None
        waive_event = facts['waive']['event'] if facts['waive'] else None
        clear_event = facts['clear']['event'] if facts['clear'] else None
        eligible = (
            a_outcome == 'pending' and clear_event is not None
            and waive_event is not None and turn_event is None
        )
        if turn_event is not None:
            state = 'turn'
        elif waive_event is not None:
            state = 'waived'
        else:
            state = 'waiting'
        actions = []
        if a_outcome == 'pending':
            if clear_event is None:
                actions.append('clear')
            if turn_event is None and waive_event is None:
                actions.extend(('turn', 'waive'))
        return {
            'batch': batch,
            'a_ticket': a_ticket,
            'a_outcome': a_outcome,
            'state': 'ready' if eligible else state,
            'eligible': eligible,
            'events': events,
            'facts': facts,
            'clear_event': clear_event,
            'turn_event': turn_event,
            'waive_event': waive_event,
            'actions': actions,
        }

    # ---- B 提前放行副本 / 馆台依据 ----

    @staticmethod
    def grant_payload(row) -> dict:
        (b_ticket, batch, car, lane, source, destination, a_ticket,
         clear_event, waive_event, outcome, settled_bay, arrival_seq, _basis) = row
        return {
            'number': b_ticket,
            'batch': batch,
            'step': {'car': car, 'lane': lane, 'source': source, 'destination': destination},
            'outcome': outcome,
            'settled_bay': settled_bay,
            'arrival_seq': arrival_seq,
            'clearance': {
                'a_ticket': a_ticket,
                'b_ticket': b_ticket,
                'clear_event': clear_event,
                'waive_event': waive_event,
            },
        }

    def insert_grant(self, grant: dict) -> None:
        step = grant['step']
        basis = grant['clearance']
        self.db.execute('''
            INSERT INTO passage_grants(
                b_ticket, batch, car, lane, source, destination,
                a_ticket, clear_event, waive_event, outcome, basis_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
        ''', (
            grant['number'], grant['batch'], step['car'], step['lane'],
            step['source'], step['destination'], basis['a_ticket'],
            basis['clear_event'], basis['waive_event'],
            json.dumps(grant, ensure_ascii=False),
        ))

    def get_grant_row(self, b_ticket: str, batch: int | None = None):
        sql = 'SELECT * FROM passage_grants WHERE b_ticket = ?'
        params: list = [b_ticket]
        if batch is not None:
            sql += ' AND batch = ?'
            params.append(batch)
        return self.db.execute(sql, params).fetchone()

    def get_passage(self, b_ticket: str, batch: int | None = None) -> dict | None:
        row = self.get_grant_row(b_ticket, batch)
        return self.grant_payload(row) if row is not None else None

    def upsert_passage(self, grant: dict) -> RecordResult:
        """现场库接收馆台推送的提前放行原单；同参重投幂等，异参 409。"""
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.get_grant_row(grant['number'])
            if row is not None:
                existing = self.grant_payload(row)
                same = (
                    existing['batch'] == grant['batch']
                    and existing['step'] == grant['step']
                    and existing['clearance'] == grant['clearance']
                )
                if same:
                    return RecordResult(200, 'passage_replay', '同一提前放行原单已在现场持久查回。',
                                        existing, False)
                return RecordResult(409, 'passage_mismatch',
                                    f'B 原号 {grant["number"]} 已绑定其他工步或放行依据。')
            self.insert_grant(grant)
        return RecordResult(201, 'passage_granted', '提前放行原单已在现场持久登记。',
                            grant, True)

    def update_passage_outcome(self, b_ticket: str, outcome: str,
                               settled_bay: str | None, arrival_seq: int | None) -> None:
        self.db.execute('''
            UPDATE passage_grants SET outcome = ?, settled_bay = ?, arrival_seq = ?
            WHERE b_ticket = ?
        ''', (outcome, settled_bay, arrival_seq, b_ticket))

    def list_grants_for_batch(self, batch: int) -> tuple[dict, ...]:
        rows = self.db.execute(
            'SELECT * FROM passage_grants WHERE batch = ? ORDER BY rowid', (batch,),
        ).fetchall()
        return tuple(self.grant_payload(row)['clearance'] for row in rows)
