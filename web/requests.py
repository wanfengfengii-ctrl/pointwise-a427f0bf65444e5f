import json
import sqlite3
from dataclasses import asdict, dataclass, field
from urllib.parse import urlencode

from clearance.peer import HttpClearancePeer
from clearance.store import ClearanceStore
from clearance.trial import ClearanceError, parse_clearance, validate_trial
from closeout.eligibility import check_close_eligibility
from closeout.handover import close
from closeout.ledger import SheetLedger, sheet_payload
from closeout.lookup import SheetNotFound, handover
from dispatch.arrival import arrive
from dispatch.issuance import issue
from dispatch.positions import PositionStore
from dispatch.register import IssueRegister
from layout.catalog import floor_from_payload, floor_payload
from layout.geometry import FloorGeometry
from layout.publication import get_published_floor, publish
from layout.validation import LayoutError, valid_name
from planning.batches import BatchError, BatchStore, open_batch
from planning.preview import preview_step
from web.clearance_page import (render_clearance_case, render_clearance_entry,
                               render_clearance_receipt, render_field_home,
                               render_passage_entry, render_passage_granted,
                               render_passage_pending)
from web.close_page import render_close_request, render_close_result, render_handover
from web.preview_page import hidden, link, position_table, render_preview, text
from web.work_page import render_arrival_result, render_issue_result, render_ticket


@dataclass(frozen=True)
class WebRequest:
    method: str
    path: str
    query: dict = field(default_factory=dict)
    data: dict = field(default_factory=dict)
    wants_json: bool = False


@dataclass(frozen=True)
class WebResponse:
    status: int
    content_type: str
    body: str
    headers: tuple[tuple[str, str], ...] = ()


class WebInputError(ValueError):
    pass


_STYLE = '''
:root{font-family:system-ui,sans-serif;color:#202824;background:#f2f4ed;line-height:1.55}
body{max-width:52rem;margin:0 auto;padding:1.5rem}
nav{display:flex;gap:1rem;flex-wrap:wrap;border-bottom:1px solid #bdc9bc;padding-bottom:1rem}
a{color:#245944}h1{font-size:1.75rem}h2{font-size:1.15rem}
section,article,details{padding:.8rem 1rem;background:#fff;border:1px solid #bdc9bc;border-radius:.4rem;margin:1rem 0}
form{display:flex;align-items:end;gap:.6rem;flex-wrap:wrap;margin:.8rem 0}
label{display:grid;gap:.25rem}textarea{width:min(28rem,75vw);min-height:8rem}
input,textarea,select,button{font:inherit;padding:.35rem .5rem}
button{background:#245944;color:#fff;border:1px solid #245944;border-radius:.3rem;cursor:pointer}
table{border-collapse:collapse;width:100%;background:#fff;margin:1rem 0}
th,td{text-align:left;border-bottom:1px solid #bdc9bc;padding:.35rem .55rem;overflow-wrap:anywhere}
[role=status]{font-weight:600}pre{white-space:pre-wrap;overflow-wrap:anywhere}
'''


def respond(request: WebRequest, status: int, payload: dict, fragment: str) -> WebResponse:
    if request.wants_json:
        return WebResponse(status, 'application/json; charset=utf-8',
                           json.dumps(payload, ensure_ascii=False))
    page = ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>榆桥社区巡展布景台</title><style>{_STYLE}</style></head><body>'
            '<nav><a href="/">布景台</a><a href="/publish">发布图版</a>'
            '<a href="/open">开批与查批</a><a href="/clearance">现场清口</a>'
            '<a href="/passage">过口查回</a><a href="/handover">查领清单</a></nav>'
            f'<main>{fragment}</main></body></html>')
    return WebResponse(status, 'text/html; charset=utf-8', page)


def error_response(request: WebRequest, status: int, code: str, message: str) -> WebResponse:
    fragment = f'<h1>请求未受理</h1><p role="status" data-code="{text(code)}">{text(message)}</p>'
    return respond(request, status, {'code': code, 'message': message}, fragment)


def _name(fields: dict, key: str) -> str:
    value = fields.get(key)
    if not valid_name(value):
        raise WebInputError(f'{key} 须为有效的非空标识。')
    return value


def _number(fields: dict, key: str) -> int:
    value = fields.get(key)
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 19:
        value = int(value)
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise WebInputError(f'{key} 须为正整数编号。')
    return value


def _side(fields: dict) -> str:
    side = fields.get('side', 'east')
    if side not in ('east', 'west'):
        raise WebInputError('side 须为 east 或 west。')
    return side


def _json_field(fields: dict, key: str):
    if key not in fields:
        raise WebInputError(f'缺少 {key}。')
    value = fields[key]
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError as error:
            raise WebInputError(f'{key} 须为有效的 JSON。') from error
    return value


def _read_form(path: str, field_name: str, label: str, button: str, *, numeric=False) -> str:
    input_type = ' type="number" min="1"' if numeric else ''
    return (f'<form method="get" action="{path}"><label>{label} '
            f'<input name="{field_name}"{input_type} required></label>'
            f'<button>{button}</button></form>')


class WorkshopRequests:
    def __init__(self, db: sqlite3.Connection, role: str = 'hall',
                 field_url: str | None = None):
        self.db = db
        self.role = role
        self.field_url = field_url
        self.batches = BatchStore(db)
        self.positions = PositionStore(db)
        self.register = IssueRegister(db)
        self.sheets = SheetLedger(db)
        self.clearance = ClearanceStore(db)
        self.peer = HttpClearancePeer(field_url) if field_url else None

    def handle(self, request: WebRequest) -> WebResponse:
        routes = {
            ('GET', '/'): self._home,
            ('GET', '/publish'): self._read_floor,
            ('POST', '/publish'): self._publish,
            ('GET', '/open'): self._read_batch,
            ('POST', '/open'): self._open,
            ('GET', '/preview'): self._preview,
            ('POST', '/issue'): self._issue,
            ('GET', '/lookup'): self._lookup,
            ('POST', '/arrive'): self._arrive,
            ('GET', '/close'): self._close_request,
            ('POST', '/close'): self._close,
            ('GET', '/handover'): self._handover,
            ('GET', '/clearance'): self._clearance_get,
            ('POST', '/clearance'): self._clearance_post,
            ('GET', '/passage'): self._passage_get,
            ('POST', '/internal/register-trial'): self._internal_register_trial,
            ('POST', '/internal/register-a'): self._internal_register_a,
            ('POST', '/internal/check'): self._internal_check,
            ('POST', '/internal/passage'): self._internal_passage,
            ('POST', '/internal/a-outcome'): self._internal_a_outcome,
            ('POST', '/internal/passage-outcome'): self._internal_passage_outcome,
        }
        handler = routes.get((request.method, request.path))
        if handler is None:
            if any(path == request.path for _, path in routes):
                return error_response(request, 405, 'method_not_allowed', '该页面不接受此请求方法。')
            return error_response(request, 404, 'unknown_route', '查无页面。')
        try:
            return handler(request)
        except WebInputError as error:
            return error_response(request, 400, 'bad_request', str(error))
        except ClearanceError as error:
            return error_response(request, 400, error.code, str(error))
        except (LayoutError, BatchError) as error:
            status = 404 if error.code in ('unknown_revision', 'unknown_batch') else 400
            return error_response(request, status, error.code, str(error))
        except SheetNotFound as error:
            return error_response(request, 404, 'unknown_sheet', str(error))

    def _home(self, request: WebRequest) -> WebResponse:
        if self.role == 'field':
            return respond(request, 200,
                          {'role': 'field', 'routes': ['clearance', 'passage']},
                          render_field_home())
        form = _read_form('/open', 'batch', '批次号', '打开批次', numeric=True)
        field_entry = ('<p>现场清口试办：<a href="/clearance">A 途中办理</a> · '
                       '<a href="/passage">B 过口查回</a></p>')
        return respond(request, 200, {'routes': ['publish', 'open', 'preview', 'issue',
                                                  'lookup', 'arrive', 'close', 'handover',
                                                  'clearance', 'passage']},
                       '<h1>榆桥社区巡展布景台</h1>' + form + field_entry)

    def _floor_view(self, request, status, revision, floor) -> WebResponse:
        payload = {'revision': revision, 'floor': floor_payload(floor)}
        snapshot = json.dumps(payload['floor'], ensure_ascii=False, indent=2)
        open_link = link('/open', '按此图开批', revision=revision)
        fragment = f'<h1>定版 {revision}</h1><p>{open_link}</p><pre>{text(snapshot)}</pre>'
        return respond(request, status, payload, fragment)

    def _read_floor(self, request: WebRequest) -> WebResponse:
        if 'revision' not in request.query:
            form = ('<form method="post" action="/publish"><label>场地图 JSON '
                    '<textarea name="floor" required></textarea></label><button>发布</button></form>')
            lookup = _read_form('/publish', 'revision', '版号', '读取定版', numeric=True)
            return respond(request, 200, {'fields': ['floor']}, '<h1>发布定版</h1>' + form + lookup)
        revision = _number(request.query, 'revision')
        return self._floor_view(request, 200, revision, get_published_floor(self.db, revision))

    def _publish(self, request: WebRequest) -> WebResponse:
        payload = _json_field(request.data, 'floor')
        try:
            floor = floor_from_payload(payload)
        except ValueError as error:
            raise LayoutError(str(error)) from error
        return self._floor_view(request, 201, publish(self.db, floor), floor)

    def _batch_view(self, request: WebRequest, status: int, batch) -> WebResponse:
        positions = self.positions.read_positions(batch.number)
        pending = [ticket.number for ticket in self.register.list_pending(batch.number)]
        clearance_payload = asdict(batch.clearance) if batch.clearance is not None else None
        payload = {
            'batch': batch.number, 'revision': batch.revision, 'closed': batch.closed,
            'cars': [asdict(item) for item in batch.cars], 'positions': positions,
            'goals': batch.goals, 'pending': pending,
            'arrival_count': len(self.register.list_arrivals(batch.number)),
            'clearance': clearance_payload,
        }
        floor = link('/publish', f'定版 {batch.revision}', revision=batch.revision)
        actions = [link('/close', '交场', batch=batch.number)]
        if not batch.closed:
            actions[:0] = [link('/preview', label, batch=batch.number, side=side)
                           for side, label in (('east', '东侧试走'), ('west', '西侧试走'))]
        action_links = ' · '.join(actions)
        state = '已交场' if batch.closed else '在场'
        form = (f'<form method="get" action="/lookup">{hidden(batch=batch.number)}'
                '<label>正式原号 <input name="ticket" required></label><button>查原单</button></form>')
        counts = f'待结清 {len(pending)} 单，已登记实走 {payload["arrival_count"]} 步。'
        trial_html = ''
        if batch.clearance is not None:
            trial_html = (
                '<section data-clearance-trial="true"><h2>途中清口试办</h2>'
                f'<p>所选通道：A 经 {text(batch.clearance.a_lane)}，'
                f'B 经 {text(batch.clearance.b_lane)}，两通道只共用窄口区域 P。</p>'
                '<p>现场办理：<a href="/clearance">A 清口/折返办理</a> · '
                '<a href="/passage">B 过口查回</a></p></section>'
            )
        fragment = (f'<h1>批次 {batch.number}</h1><p>{floor} · {state}</p>'
                    f'{position_table(positions, batch.goals)}<p>{text(counts)}</p>'
                    f'{trial_html}<p>{action_links}</p>{form}')
        return respond(request, status, payload, fragment)

    def _read_batch(self, request: WebRequest) -> WebResponse:
        if 'batch' in request.query:
            number = _number(request.query, 'batch')
            with self.db:
                self.db.execute('BEGIN')
                return self._batch_view(request, 200, self.batches.get_batch(number))
        revision = _number(request.query, 'revision') if 'revision' in request.query else ''
        trial_prefill = request.query.get('trial') == '1'
        cars_value = json.dumps([{'car': 'A', 'start': 'a', 'goal': 'g'},
                                 {'car': 'B', 'start': 'b', 'goal': 'h'}],
                                ensure_ascii=False) if trial_prefill else ''
        clearance_value = json.dumps({'a_lane': 'A-P', 'b_lane': 'B-P'},
                                     ensure_ascii=False) if trial_prefill else ''
        trial_link = (link('/open', '载入榆桥清口试办登记（A-P/B-P）', trial=1)
                      if not trial_prefill else
                      '<p>已载入试办车辆与 clearance；请填入试办图版发布后记下的版号。</p>')
        form = (f'<form method="post" action="/open"><label>版号 <input name="revision" '
                f'type="number" min="1" value="{revision}" required></label>'
                f'<label>车辆登记 JSON <textarea name="cars" required>{text(cars_value)}</textarea></label>'
                '<label>清口试办 clearance JSON（普通批留空）'
                f'<textarea name="clearance" placeholder=\'{{"a_lane":"A-P","b_lane":"B-P"}}\'>'
                f'{text(clearance_value)}</textarea></label>'
                '<button>开批</button></form>')
        lookup = _read_form('/open', 'batch', '批次号', '打开批次', numeric=True)
        return respond(request, 200, {'fields': ['revision', 'cars', 'clearance?']},
                        '<h1>开批与查批</h1>' + trial_link + form + lookup)

    def _open(self, request: WebRequest) -> WebResponse:
        revision = _number(request.data, 'revision')
        cars = _json_field(request.data, 'cars')
        clearance_raw = request.data.get('clearance')
        if isinstance(clearance_raw, str) and not clearance_raw.strip():
            clearance_raw = None
        plan = parse_clearance(clearance_raw)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            batch = open_batch(self.db, revision, cars, clearance=plan)
            if plan is not None:
                floor = get_published_floor(self.db, batch.revision)
                validate_trial(plan, floor, batch.cars)
                self.clearance.register_trial(batch.number, plan.a_lane, plan.b_lane)
            self.positions.initialize(batch)
            view = self._batch_view(request, 201, batch)
        if plan is not None and self.peer is not None:
            self.peer.register_trial(batch.number, plan.a_lane, plan.b_lane)
        return view

    def _preview(self, request: WebRequest) -> WebResponse:
        batch_id = _number(request.query, 'batch')
        side = _side(request.query)
        lane = _name(request.query, 'lane') if 'lane' in request.query else None
        with self.db:
            self.db.execute('BEGIN')
            batch = self.batches.get_batch(batch_id)
            geometry = FloorGeometry(get_published_floor(self.db, batch.revision))
            positions = self.positions.read_positions(batch_id)
        default_index = min(1, len(batch.cars) - 1) if side == 'west' else 0
        car = _name(request.query, 'car') if 'car' in request.query else batch.cars[default_index].car
        result = preview_step(geometry, batch, positions, car, lane)
        lanes = geometry.outgoing(positions.get(car, ''))
        payload = {**asdict(result), 'batch': batch_id, 'revision': batch.revision,
                   'side': side, 'positions': positions, 'goals': batch.goals,
                   'lanes': [item.id for item in lanes]}
        return respond(request, 200, payload, render_preview(batch, side, car, lanes, positions, result))

    def _issue(self, request: WebRequest) -> WebResponse:
        batch = _number(request.data, 'batch')
        car = _name(request.data, 'car')
        lane = _name(request.data, 'lane')
        number = _name(request.data, 'ticket')
        side = _side(request.data)
        decision = issue(self.db, batch, car, lane, number, peer=self.peer)
        ticket = decision.ticket
        self._sync_issue_to_field(decision, batch, car, number)
        if ticket is not None and not request.wants_json:
            location = '/lookup?' + urlencode({'batch': ticket.batch, 'ticket': ticket.number, 'side': side})
            return WebResponse(303, 'text/html; charset=utf-8', '', (('Location', location),))
        if ticket is not None:
            status = 201 if decision.created else 200
        elif decision.state == 'pending_check':
            status = 202
        else:
            status = 409
        payload = {'code': decision.code, 'message': decision.message,
                   'ticket': asdict(ticket) if ticket is not None else None}
        if decision.state is not None:
            payload['state'] = decision.state
        return respond(request, status, payload, render_issue_result(decision, batch, side, car))

    def _sync_issue_to_field(self, decision, batch_id: int, car: str, number: str) -> None:
        """把馆台已受理的试办交接补推到现场库；失败不影响馆台原单。"""
        if self.peer is None or decision.ticket is None:
            return
        try:
            batch = self.batches.get_batch(batch_id)
        except BatchError:
            return
        if batch.clearance is None:
            return
        if car == 'A' and decision.created:
            self.peer.register_a_case(batch_id, number,
                                       batch.clearance.a_lane, batch.clearance.b_lane)
        if car == 'B':
            grant = self.clearance.get_passage(number, batch_id)
            if grant is not None:
                self.peer.push_passage(grant)

    def _trial_turn_guard(self, batch_id: int, ticket_number: str) -> dict | None:
        """读取现场对 A 试办首单的折返决定（连不上时退回本库已知副本）。"""
        try:
            batch = self.batches.get_batch(batch_id)
        except BatchError:
            return None
        if batch.clearance is None:
            return None
        first_a = self.register.first_ticket_number(batch_id, 'A')
        if first_a != ticket_number:
            return None
        if self.peer is not None:
            view = self.peer.check_case(batch_id, first_a)
            if view is not None:
                return view
        return self.clearance.case_view(batch_id, first_a)

    def _sync_arrival_outcome(self, ticket) -> None:
        if self.peer is None:
            return
        try:
            batch = self.batches.get_batch(ticket.batch)
        except BatchError:
            return
        if batch.clearance is None:
            return
        if ticket.step.car == 'A' and self.register.first_ticket_number(
                ticket.batch, 'A') == ticket.number:
            self.peer.sync_a_outcome(ticket.batch, ticket.number, ticket.outcome,
                                     ticket.settled_bay)
        if ticket.step.car == 'B':
            grant = self.clearance.get_passage(ticket.number, ticket.batch)
            if grant is not None:
                self.peer.sync_passage_outcome(
                    ticket.batch, ticket.number, ticket.outcome,
                    ticket.settled_bay, ticket.arrival_seq)

    def _lookup(self, request: WebRequest) -> WebResponse:
        number = _name(request.query, 'ticket')
        batch = _number(request.query, 'batch')
        side = _side(request.query)
        ticket = self.register.find(number)
        if ticket is None or ticket.batch != batch:
            return error_response(request, 404, 'unknown_ticket', '查无该批的正式原单。')
        return respond(request, 200, {'ticket': asdict(ticket)}, render_ticket(ticket, side))

    def _arrive(self, request: WebRequest) -> WebResponse:
        number = _name(request.data, 'ticket')
        outcome = _name(request.data, 'outcome')
        side = _side(request.data)
        batch = _number(request.data, 'batch') if 'batch' in request.data else None
        guard = None
        if outcome == 'arrived':
            if batch is None:
                known = self.register.find(number)
                if known is not None:
                    batch = known.batch
            if batch is not None:
                guard = self._trial_turn_guard(batch, number)
        result = arrive(self.db, number, outcome, batch, clearance_guard=guard)
        if result.ticket is not None:
            status = 200
            self._sync_arrival_outcome(result.ticket)
        else:
            status = {'unknown_ticket': 404, 'invalid_outcome': 400}.get(result.code, 409)
        payload = {'code': result.code, 'message': result.message,
                   'ticket': asdict(result.ticket) if result.ticket is not None else None}
        return respond(request, status, payload, render_arrival_result(result, side, batch))

    def _close_request(self, request: WebRequest) -> WebResponse:
        batch_id = _number(request.query, 'batch')
        with self.db:
            self.db.execute('BEGIN')
            batch = self.batches.get_batch(batch_id)
            sheet = self.sheets.find_by_batch(batch_id)
            if sheet is not None:
                return respond(request, 200, {'sheet': sheet_payload(sheet)}, render_handover(sheet))
            eligibility = check_close_eligibility(self.db, batch)
        payload = {'ready': eligibility.ready, 'eligibility': asdict(eligibility), 'sheet': None}
        return respond(request, 200, payload, render_close_request(batch_id, eligibility))

    def _close(self, request: WebRequest) -> WebResponse:
        batch_id = _number(request.data, 'batch')
        result = close(self.db, batch_id)
        status = 409 if result.sheet is None else (201 if result.code == 'closed' else 200)
        payload = {'code': result.code, 'message': result.message,
                   'eligibility': asdict(result.eligibility) if result.eligibility else None,
                   'sheet': sheet_payload(result.sheet) if result.sheet else None}
        return respond(request, status, payload, render_close_result(batch_id, result))

    def _handover(self, request: WebRequest) -> WebResponse:
        if 'number' not in request.query:
            form = _read_form('/handover', 'number', '固定清单号', '查领')
            return respond(request, 200, {'fields': ['number']}, '<h1>查领固定清单</h1>' + form)
        sheet = handover(self.db, _name(request.query, 'number'))
        return respond(request, 200, {'sheet': sheet_payload(sheet)}, render_handover(sheet))

    # ---- 现场清口试办：现场办理与查回 ----

    def _clearance_get(self, request: WebRequest) -> WebResponse:
        if 'batch' not in request.query and 'ticket' not in request.query:
            return respond(request, 200, {'fields': ['batch', 'ticket', 'event?']},
                           render_clearance_entry())
        batch = _number(request.query, 'batch')
        ticket = _name(request.query, 'ticket')
        if 'event' in request.query:
            event = _name(request.query, 'event')
            found = self.clearance.get_event(event)
            if found is None or found['batch'] != batch or found['a_ticket'] != ticket:
                return error_response(request, 404, 'unknown_event',
                                      f'查无现场事件原号 {event}。')
            receipt = found['receipt']
            record = type('R', (), {'code': 'clearance_receipt', 'message': '现场事件回执。',
                                    'receipt': receipt, 'created': False})()
            return respond(request, 200, {'receipt': receipt},
                           render_clearance_receipt(record))
        view = self.clearance.case_view(batch, ticket)
        if view is None:
            return error_response(request, 404, 'unknown_clearance_case',
                                   f'查无批次 {batch} 的 A 原单 {ticket} 现场记录。')
        return respond(request, 200, {'case': view}, render_clearance_case(view))

    def _clearance_post(self, request: WebRequest) -> WebResponse:
        batch = _number(request.data, 'batch')
        ticket = _name(request.data, 'ticket')
        event = _name(request.data, 'event')
        action = _name(request.data, 'action')
        if action not in ('clear', 'turn', 'waive'):
            raise WebInputError('action 须为 clear（实清口）、turn（折返）或 waive（放弃折返）。')
        record = self.clearance.record_event(batch, ticket, event, action)
        payload = {'code': record.code, 'message': record.message,
                   'receipt': record.receipt}
        if record.status >= 400:
            return error_response(request, record.status, record.code, record.message)
        return respond(request, record.status, payload, render_clearance_receipt(record))

    def _passage_get(self, request: WebRequest) -> WebResponse:
        if 'batch' not in request.query or 'ticket' not in request.query:
            return respond(request, 200, {'fields': ['batch', 'ticket']},
                           render_passage_entry())
        batch = _number(request.query, 'batch')
        ticket = _name(request.query, 'ticket')
        grant = self.clearance.get_passage(ticket, batch)
        if grant is None:
            payload = {'code': 'pending_check', 'state': 'pending_check',
                       'batch': batch, 'ticket': ticket,
                       'message': '试办范围内尚无可核的提前放行结果，B 申请待核，无执行资格。'}
            return respond(request, 202, payload, render_passage_pending())
        payload = {'code': 'granted', 'state': 'granted', 'ticket': grant,
                   'clearance': grant['clearance']}
        return respond(request, 200, payload,
                       render_passage_granted({'ticket': grant,
                                               'clearance': grant['clearance']}))

    # ---- 馆台 ↔ 现场 服务连接的内部交接端点（仅环回） ----

    def _internal_register_trial(self, request: WebRequest) -> WebResponse:
        batch = _number(request.data, 'batch')
        a_lane = _name(request.data, 'a_lane')
        b_lane = _name(request.data, 'b_lane')
        self.clearance.register_trial(batch, a_lane, b_lane)
        return respond(request, 200, {'ok': True, 'batch': batch}, '<p>trial registered</p>')

    def _internal_register_a(self, request: WebRequest) -> WebResponse:
        batch = _number(request.data, 'batch')
        a_ticket = _name(request.data, 'a_ticket')
        a_lane = request.data.get('a_lane')
        b_lane = request.data.get('b_lane')
        self.clearance.register_a_case(batch, a_ticket, a_lane, b_lane)
        return respond(request, 200, {'ok': True, 'batch': batch, 'a_ticket': a_ticket},
                       '<p>a case registered</p>')

    def _internal_check(self, request: WebRequest) -> WebResponse:
        batch = _number(request.data, 'batch')
        a_ticket = _name(request.data, 'a_ticket')
        view = self.clearance.case_view(batch, a_ticket)
        if view is None:
            view = {'batch': batch, 'a_ticket': a_ticket, 'a_outcome': 'unknown',
                    'state': 'waiting', 'eligible': False, 'events': [],
                    'facts': {'clear': None, 'turn': None, 'waive': None},
                    'clear_event': None, 'turn_event': None, 'waive_event': None,
                    'actions': ['clear', 'turn', 'waive']}
        return respond(request, 200, view, '<p>check</p>')

    def _internal_passage(self, request: WebRequest) -> WebResponse:
        grant = request.data
        result = self.clearance.upsert_passage(grant)
        payload = {'code': result.code, 'message': result.message,
                   'receipt': result.receipt}
        if result.status >= 400:
            return error_response(request, result.status, result.code, result.message)
        return respond(request, result.status, payload, '<p>passage stored</p>')

    def _internal_a_outcome(self, request: WebRequest) -> WebResponse:
        batch = _number(request.data, 'batch')
        a_ticket = _name(request.data, 'a_ticket')
        outcome = _name(request.data, 'outcome')
        self.clearance.set_a_outcome(batch, a_ticket, outcome)
        return respond(request, 200, {'ok': True}, '<p>a outcome synced</p>')

    def _internal_passage_outcome(self, request: WebRequest) -> WebResponse:
        batch = _number(request.data, 'batch')
        b_ticket = _name(request.data, 'b_ticket')
        outcome = _name(request.data, 'outcome')
        settled_bay = request.data.get('settled_bay')
        arrival_seq = request.data.get('arrival_seq')
        if isinstance(arrival_seq, str) and arrival_seq.isdecimal():
            arrival_seq = int(arrival_seq)
        self.clearance.update_passage_outcome(b_ticket, outcome, settled_bay, arrival_seq)
        return respond(request, 200, {'ok': True, 'batch': batch}, '<p>outcome synced</p>')
