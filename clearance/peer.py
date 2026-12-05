"""馆台到现场工作台的服务连接。

现场工作台不可达时，``check_case`` 返回 ``None``，馆台据此给出
202 ``pending_check``（待核无执行资格），且不登记 B 原单。
其余交接推送均为尽力而为：原单以馆台库为准，同号同参重投会再次补推。
"""
import json
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlsplit


class HttpClearancePeer:
    def __init__(self, base_url: str, timeout: float = 5.0):
        parts = urlsplit(base_url)
        self.host = parts.hostname or '127.0.0.1'
        self.port = parts.port or 80
        self.base = base_url.rstrip('/')
        self.timeout = timeout

    def _post(self, path: str, payload: dict):
        try:
            connection = HTTPConnection(self.host, self.port, timeout=self.timeout)
            body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            connection.request(
                'POST', path, body=body,
                headers={'Content-Type': 'application/json', 'Accept': 'application/json'},
            )
            with connection.getresponse() as response:
                raw = response.read().decode('utf-8')
                status = response.status
            connection.close()
            if status >= 500:
                return None
            return json.loads(raw)
        except (OSError, ValueError, HTTPException):
            return None

    def check_case(self, batch: int, a_ticket: str) -> dict | None:
        return self._post('/internal/check', {'batch': batch, 'a_ticket': a_ticket})

    def register_trial(self, batch: int, a_lane: str, b_lane: str) -> None:
        self._post('/internal/register-trial',
                   {'batch': batch, 'a_lane': a_lane, 'b_lane': b_lane})

    def register_a_case(self, batch: int, a_ticket: str,
                        a_lane: str, b_lane: str | None) -> None:
        self._post('/internal/register-a', {
            'batch': batch, 'a_ticket': a_ticket, 'a_lane': a_lane, 'b_lane': b_lane,
        })

    def push_passage(self, grant: dict) -> dict | None:
        return self._post('/internal/passage', grant)

    def sync_a_outcome(self, batch: int, a_ticket: str, outcome: str,
                       settled_bay: str | None) -> None:
        self._post('/internal/a-outcome', {
            'batch': batch, 'a_ticket': a_ticket,
            'outcome': outcome, 'settled_bay': settled_bay,
        })

    def sync_passage_outcome(self, batch: int, b_ticket: str, outcome: str,
                             settled_bay: str | None, arrival_seq: int | None) -> None:
        self._post('/internal/passage-outcome', {
            'batch': batch, 'b_ticket': b_ticket, 'outcome': outcome,
            'settled_bay': settled_bay, 'arrival_seq': arrival_seq,
        })


class LocalClearancePeer:
    """单库直连模式：试办事件与馆台原单在同一数据库，供进程内回归使用。"""

    def __init__(self, store):
        self.store = store

    def check_case(self, batch: int, a_ticket: str) -> dict | None:
        return self.store.case_view(batch, a_ticket)

    def register_trial(self, batch: int, a_lane: str, b_lane: str) -> None:
        self.store.register_trial(batch, a_lane, b_lane)

    def register_a_case(self, batch: int, a_ticket: str,
                        a_lane: str, b_lane: str | None) -> None:
        self.store.register_a_case(batch, a_ticket, a_lane, b_lane)

    def push_passage(self, grant: dict) -> dict | None:
        return self.store.upsert_passage(grant)

    def sync_a_outcome(self, batch: int, a_ticket: str, outcome: str,
                       settled_bay: str | None) -> None:
        self.store.set_a_outcome(batch, a_ticket, outcome)

    def sync_passage_outcome(self, batch: int, b_ticket: str, outcome: str,
                             settled_bay: str | None, arrival_seq: int | None) -> None:
        self.store.update_passage_outcome(b_ticket, outcome, settled_bay, arrival_seq)
