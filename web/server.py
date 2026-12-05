import argparse
import json
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urlsplit
from urllib.request import Request, urlopen

from closeout.ledger import init_sheet_schema
from dispatch.positions import init_position_schema
from dispatch.register import init_register_schema
from layout.storage import init_floor_schema
from planning.batches import init_batch_schema
from web.requests import WebInputError, WebRequest, WorkshopRequests, error_response


def _connect(database) -> sqlite3.Connection:
    db = sqlite3.connect(database, timeout=5, isolation_level=None)
    db.execute('PRAGMA foreign_keys = ON')
    return db


def init_workspace(database) -> None:
    with closing(_connect(database)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        init_floor_schema(db)
        init_batch_schema(db)
        init_position_schema(db)
        init_register_schema(db)
        init_sheet_schema(db)


def _form_fields(encoded: str) -> dict:
    fields = {}
    for key, value in parse_qsl(encoded, keep_blank_values=True, errors='strict', max_num_fields=32):
        if key in fields:
            raise WebInputError(f'字段 {key} 重复。')
        fields[key] = value
    return fields


class WorkbenchHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def do_GET(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def _dispatch(self):
        wants_json = any(item.split(';', 1)[0].strip() == 'application/json'
                         for item in self.headers.get('Accept', '').split(','))
        request = WebRequest(self.command, '/', wants_json=wants_json)
        try:
            parsed = urlsplit(self.path)
            request = WebRequest(self.command, parsed.path, _form_fields(parsed.query),
                                 wants_json=wants_json)
            if self.command == 'POST':
                content_type = self.headers.get_content_type()
                if content_type not in ('application/json', 'application/x-www-form-urlencoded'):
                    response = error_response(request, 415, 'unsupported_content', '请提交 JSON 或普通表单。')
                    self._write(response)
                    return
                body = self._read_body(content_type)
                request = WebRequest(self.command, parsed.path, request.query, body, wants_json)
            with closing(_connect(self.server.database)) as db:
                response = WorkshopRequests(db).handle(request)
        except (ValueError, UnicodeError) as error:
            message = str(error) if isinstance(error, WebInputError) else '请求格式无效。'
            response = error_response(request, 400, 'bad_request', message)
        except sqlite3.OperationalError as error:
            lock_codes = (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
            if getattr(error, 'sqlite_errorcode', None) not in lock_codes:
                raise
            response = error_response(request, 503, 'workspace_busy', '工作台正在处理其他提交，请用原号重试。')
        self._write(response)

    def _read_body(self, content_type: str) -> dict:
        length = int(self.headers.get('Content-Length', '-1'))
        if not 0 <= length <= 1024 * 1024:
            raise WebInputError('请求正文长度无效或超出 1 MiB。')
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise WebInputError('请求正文不完整。')
        body = raw.decode('utf-8')
        if content_type == 'application/x-www-form-urlencoded':
            return _form_fields(body)
        fields = json.loads(body)
        if not isinstance(fields, dict):
            raise WebInputError('JSON 正文须为对象。')
        return fields

    def _write(self, response):
        body = response.body.encode('utf-8')
        self.send_response(response.status)
        self.send_header('Content-Type', response.content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        for name, value in response.headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


class WorkbenchServer(ThreadingHTTPServer):
    def __init__(self, database, port: int):
        self.database = database
        super().__init__(('127.0.0.1', port), WorkbenchHandler)


def serve(database, port: int = 8000) -> WorkbenchServer:
    init_workspace(database)
    return WorkbenchServer(database, port)


def _demo_request(base, path, *, data=None, query=None, expected_status=200, html=False):
    if query:
        path += '?' + urlencode(query)
    headers = {'Accept': 'text/html' if html else 'application/json'}
    body = None
    if data is not None:
        headers['Content-Type'] = 'application/json'
        body = json.dumps(data).encode('utf-8')
    request = Request(base + path, data=body, headers=headers)
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    with response:
        content = response.read().decode('utf-8')
        if response.status != expected_status:
            raise RuntimeError(f'{path} 应返回 {expected_status}，实际为 {response.status}：{content}')
        return content if html else json.loads(content)


def _demo_flow(base: str, sample: dict) -> None:
    revision = _demo_request(base, '/publish', data={'floor': sample['floor']}, expected_status=201)['revision']
    batch = _demo_request(base, '/open', data={'revision': revision, 'cars': sample['cars']},
                          expected_status=201)['batch']
    western = {'batch': batch, 'car': 'B', 'lane': 'B-P'}
    preview = _demo_request(base, '/preview', query={**western, 'side': 'west'})
    _demo_request(base, '/issue', data={'batch': batch, 'car': 'A', 'lane': 'A-P', 'ticket': 'demo-A'},
                  expected_status=201)
    refusal = _demo_request(base, '/issue', data={**western, 'ticket': 'demo-B-P'}, expected_status=409)
    original = _demo_request(base, '/lookup', query={'batch': batch, 'ticket': 'demo-A'}, html=True)
    _demo_request(base, '/issue', data={**western, 'lane': 'B-Q', 'ticket': 'demo-B-Q'}, expected_status=201)
    for number in ('demo-B-Q', 'demo-A'):
        _demo_request(base, '/arrive', data={'ticket': number, 'outcome': 'arrived'})
    _demo_request(base, '/issue', data={**western, 'lane': 'B-r-y', 'ticket': 'demo-B-y'}, expected_status=201)
    _demo_request(base, '/arrive', data={'ticket': 'demo-B-y', 'outcome': 'arrived'})
    sheet = _demo_request(base, '/close', data={'batch': batch}, expected_status=201)['sheet']
    fetched = _demo_request(base, '/handover', query={'number': sheet['number']})['sheet']
    expected = {'preview': 'ready', 'refusal': 'resource_conflict', 'ticket': None, 'original_executable': True}
    actual = {'preview': preview['code'], 'refusal': refusal['code'], 'ticket': refusal['ticket'],
              'original_executable': 'data-executable="true"' in original and 'name="ticket" value="demo-A"' in original}
    expected_finish = {'positions': {'A': 'x', 'B': 'y'}, 'order': ['demo-B-Q', 'demo-A', 'demo-B-y'], 'fixed': True}
    actual_finish = {'positions': fetched['positions'], 'order': [entry['ticket'] for entry in fetched['arrivals']],
                     'fixed': fetched == sheet}
    if actual != expected or actual_finish != expected_finish:
        raise RuntimeError(f'现场流程与样例不符：{actual!r}，{actual_finish!r}')
    event = {
        'case_id': 'v4', 'input': {'east': 'A-P', 'west_attempt': 'B-P', 'west_detour': ['B-Q', 'B-r-y']},
        'expected': expected, 'actual': actual, 'downstream_expected': expected_finish,
        'downstream_actual': actual_finish,
        'code_paths': ['dispatch/commitments.py', 'web/work_page.py', 'closeout/handover.py'],
        'oracle': '两条 P 通道共占区域。B 经 Q 到 r 再到 y，且首报顺序由请求序列给出。',
    }
    print('POINTWISE_SCENARIO ' + json.dumps(event, ensure_ascii=False, sort_keys=True))


def _demo() -> None:
    path = Path(__file__).resolve().parents[1] / 'samples' / 'workshop.json'
    sample = json.loads(path.read_text(encoding='utf-8'))['crossing']
    with TemporaryDirectory(prefix='y q-workbench-'.replace(' ', '')) as directory:
        with serve(Path(directory) / 'demo.sqlite3', 0) as server:
            worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05})
            worker.start()
            try:
                _demo_flow(f'http://127.0.0.1:{server.server_port}', sample)
            finally:
                server.shutdown()
                worker.join()


def main() -> None:
    parser = argparse.ArgumentParser(description='榆桥社区巡展布景台')
    parser.add_argument('--db', type=Path, default=Path('workshop.sqlite3'))
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--demo', action='store_true')
    args = parser.parse_args()
    if args.demo:
        _demo()
        return
    with serve(args.db, args.port) as server:
        print(f'布景台 http://127.0.0.1:{server.server_port}/', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return


if __name__ == '__main__':
    main()
