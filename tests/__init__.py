import json
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from web.server import serve


_SAMPLE_FILE = Path(__file__).resolve().parents[1] / 'samples' / 'workshop.json'


def sample(name='crossing'):
    return json.loads(_SAMPLE_FILE.read_text(encoding='utf-8'))[name]


@dataclass(frozen=True)
class Reply:
    status: int
    body: str
    url: str

    def json(self):
        return json.loads(self.body)


class _Forms(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == 'form':
            self.current = (attributes.get('method', 'get'), attributes.get('action', ''), {})
        elif tag == 'input' and self.current is not None and 'name' in attributes:
            self.current[2][attributes['name']] = attributes.get('value', '')

    def handle_endtag(self, tag):
        if tag == 'form' and self.current is not None:
            self.forms.append(self.current)
            self.current = None


def forms(body, action):
    parser = _Forms()
    parser.feed(body)
    return [fields for method, target, fields in parser.forms if method == 'post' and target == action]


def observed(case_id, inputs, expected, actual, downstream_expected, downstream_actual, paths, oracle):
    event = {
        'case_id': case_id, 'input': inputs, 'expected': expected, 'actual': actual,
        'downstream_expected': downstream_expected, 'downstream_actual': downstream_actual,
        'code_paths': paths, 'oracle': oracle,
    }
    print('POINTWISE_SCENARIO ' + json.dumps(event, ensure_ascii=False, sort_keys=True))


class WorkshopCase(TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix='workbench-test-')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.server = None
        self.generation = 0
        self.addCleanup(self._stop)
        self.fresh()

    def _stop(self):
        if self.server is not None:
            self.server.shutdown()
            self.worker.join()
            self.server.server_close()
            self.server = None

    def restart(self):
        self._stop()
        self.server = serve(self.database, 0)
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.worker = Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01})
        self.worker.start()

    def fresh(self):
        self.generation += 1
        self.database = self.root / f'workspace-{self.generation}.sqlite3'
        self.restart()

    def request(self, path, *, query=None, data=None, html=False, form=False):
        if query:
            path += '?' + urlencode(query)
        headers = {'Accept': 'text/html' if html else 'application/json'}
        body = None
        if data is not None:
            if form:
                headers['Content-Type'] = 'application/x-www-form-urlencoded'
                body = urlencode(data).encode('utf-8')
            else:
                headers['Content-Type'] = 'application/json'
                body = json.dumps(data).encode('utf-8')
        request = Request(self.base + path, data=body, headers=headers)
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return Reply(response.status, response.read().decode('utf-8'), response.geturl())

    def json_request(self, path, status=200, **fields):
        reply = self.request(path, **fields)
        self.assertEqual(reply.status, status, reply.body)
        return reply.json()

    def setup_batch(self, name='crossing'):
        fixture = sample(name)
        revision = self.json_request('/publish', 201, data={'floor': fixture['floor']})['revision']
        opened = self.json_request('/open', 201, data={'revision': revision, 'cars': fixture['cars']})
        return revision, opened['batch']

    def workspace(self, batch):
        return self.json_request('/open', query={'batch': batch})

    def preview(self, batch, car, lane=None, *, side='east', html=False):
        query = {'batch': batch, 'side': side, 'car': car}
        if lane is not None:
            query['lane'] = lane
        return self.request('/preview', query=query, html=html)

    def submit(self, page: Reply, action: str, *, outcome=None, **values) -> Reply:
        matches = forms(page.body, action)
        if outcome is not None:
            matches = [fields for fields in matches if fields.get('outcome') == outcome]
        self.assertEqual(len(matches), 1, page.body)
        return self.request(action, data={**matches[0], **values}, html=True, form=True)

    def issue(self, batch, car, lane, ticket, status=201):
        return self.json_request('/issue', status, data={'batch': batch, 'car': car,
                                                        'lane': lane, 'ticket': ticket})

    def arrive(self, ticket, outcome='arrived', status=200):
        return self.json_request('/arrive', status, data={'ticket': ticket, 'outcome': outcome})

    def lookup(self, batch, ticket, status=200):
        return self.json_request('/lookup', status, query={'batch': batch, 'ticket': ticket})

    def perform(self, batch, car, lane, ticket):
        self.issue(batch, car, lane, ticket)
        return self.arrive(ticket)

    def close_batch(self, batch, status=201):
        return self.json_request('/close', status, data={'batch': batch})
