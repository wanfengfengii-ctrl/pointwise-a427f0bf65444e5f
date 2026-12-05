import json
import sqlite3
from dataclasses import asdict, dataclass, field
from urllib.parse import urlencode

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
            '<a href="/open">开批与查批</a><a href="/handover">查领清单</a></nav>'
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
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.batches = BatchStore(db)
        self.positions = PositionStore(db)
        self.register = IssueRegister(db)
        self.sheets = SheetLedger(db)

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
        except (LayoutError, BatchError) as error:
            status = 404 if error.code in ('unknown_revision', 'unknown_batch') else 400
            return error_response(request, status, error.code, str(error))
        except SheetNotFound as error:
            return error_response(request, 404, 'unknown_sheet', str(error))

    def _home(self, request: WebRequest) -> WebResponse:
        form = _read_form('/open', 'batch', '批次号', '打开批次', numeric=True)
        return respond(request, 200, {'routes': ['publish', 'open', 'preview', 'issue',
                                                  'lookup', 'arrive', 'close', 'handover']},
                       '<h1>榆桥社区巡展布景台</h1>' + form)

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
        payload = {
            'batch': batch.number, 'revision': batch.revision, 'closed': batch.closed,
            'cars': [asdict(item) for item in batch.cars], 'positions': positions,
            'goals': batch.goals, 'pending': pending,
            'arrival_count': len(self.register.list_arrivals(batch.number)),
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
        fragment = (f'<h1>批次 {batch.number}</h1><p>{floor} · {state}</p>'
                    f'{position_table(positions, batch.goals)}<p>{text(counts)}</p>'
                    f'<p>{action_links}</p>{form}')
        return respond(request, status, payload, fragment)

    def _read_batch(self, request: WebRequest) -> WebResponse:
        if 'batch' in request.query:
            number = _number(request.query, 'batch')
            with self.db:
                self.db.execute('BEGIN')
                return self._batch_view(request, 200, self.batches.get_batch(number))
        revision = _number(request.query, 'revision') if 'revision' in request.query else ''
        form = (f'<form method="post" action="/open"><label>版号 <input name="revision" '
                f'type="number" min="1" value="{revision}" required></label>'
                '<label>车辆登记 JSON <textarea name="cars" required></textarea></label>'
                '<button>开批</button></form>')
        lookup = _read_form('/open', 'batch', '批次号', '打开批次', numeric=True)
        return respond(request, 200, {'fields': ['revision', 'cars']}, '<h1>开批与查批</h1>' + form + lookup)

    def _open(self, request: WebRequest) -> WebResponse:
        revision = _number(request.data, 'revision')
        cars = _json_field(request.data, 'cars')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            batch = open_batch(self.db, revision, cars)
            self.positions.initialize(batch)
            return self._batch_view(request, 201, batch)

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
        decision = issue(self.db, batch, car, lane, number)
        ticket = decision.ticket
        if ticket is not None and not request.wants_json:
            location = '/lookup?' + urlencode({'batch': ticket.batch, 'ticket': ticket.number, 'side': side})
            return WebResponse(303, 'text/html; charset=utf-8', '', (('Location', location),))
        status = (201 if decision.created else 200) if ticket is not None else 409
        payload = {'code': decision.code, 'message': decision.message,
                   'ticket': asdict(ticket) if ticket is not None else None}
        return respond(request, status, payload, render_issue_result(decision, batch, side, car))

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
        result = arrive(self.db, number, outcome, batch)
        if result.ticket is not None:
            status = 200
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
