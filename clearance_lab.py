import argparse
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import ExitStack, closing
from dataclasses import dataclass
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode, urlsplit


FLOOR = {
    "bays": ["a", "b", "g", "h"],
    "areas": ["P"],
    "lanes": [
        {"id": "A-P", "source": "a", "destination": "g", "areas": ["P"], "cars": ["A"]},
        {"id": "B-P", "source": "b", "destination": "h", "areas": ["P"], "cars": ["B"]},
    ],
}
CARS = [{"car": "A", "start": "a", "goal": "g"}, {"car": "B", "start": "b", "goal": "h"}]
TRIAL = {"a_lane": "A-P", "b_lane": "B-P"}
HOST = "127.0.0.1"


@dataclass(frozen=True)
class Reply:
    status: int
    body: str

    def json(self):
        return json.loads(self.body)


def request(base, path, *, query=None, data=None, html=False, form=False, drop=False, timeout=8):
    if query:
        path += "?" + urlencode(query)
    headers = {"Accept": "text/html" if html else "application/json"}
    body = None
    if data is not None:
        if form:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            body = urlencode(data).encode("utf-8")
        else:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data).encode("utf-8")
    address = urlsplit(base)
    with closing(HTTPConnection(address.hostname, address.port, timeout=timeout)) as conn:
        conn.request("GET" if data is None else "POST", path, body, headers)
        with conn.getresponse() as response:
            content = response.read()
            if drop:
                # Consume the transport response without delivering it to the caller.
                return None
            return Reply(response.status, content.decode("utf-8"))


def require(reply, status):
    if reply.status != status:
        raise RuntimeError(f"expected HTTP {status}, got {reply.status}: {reply.body}")
    return reply.json()


def open_scene(send, trial=False):
    revision = require(send("/publish", data={"floor": FLOOR}), 201)["revision"]
    fields = {"revision": revision, "cars": CARS}
    if trial:
        fields["clearance"] = TRIAL
    return require(send("/open", data=fields), 201)["batch"]


def launch_args(path, port):
    return [sys.executable, "-B", "-m", "web.server", "--db", str(path), "--port", str(port)]


class Site:
    def __init__(self, path, *options):
        with socket.socket() as sock:
            sock.bind((HOST, 0))
            self.port = sock.getsockname()[1]
        self.base = f"http://{HOST}:{self.port}"
        self.argv = [*launch_args(path, self.port), *options]
        self.child = None

    def send(self, path, **fields):
        return request(self.base, path, **fields)

    def start(self):
        if self.child is not None:
            raise RuntimeError("site already started")
        self.child = subprocess.Popen(self.argv, stdout=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                if self.child.poll() is not None:
                    raise RuntimeError(f"site exited during startup: {self.child.returncode}")
                try:
                    if self.send("/", timeout=0.3).status == 200:
                        return self
                except OSError:
                    pass
                time.sleep(0.04)
            raise RuntimeError(f"site did not become ready: {self.base}")
        except BaseException:
            self.stop()
            raise

    def stop(self):
        if self.child is None:
            return
        child, self.child = self.child, None
        if child.poll() is None:
            child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)

    def __enter__(self):
        return self.start()

    def __exit__(self, *_):
        self.stop()


def issue_fields(batch, car, ticket):
    return {"batch": batch, "car": car, "lane": f"{car}-P", "ticket": ticket}


def baseline():
    from closeout.ledger import init_sheet_schema
    from dispatch.positions import init_position_schema
    from dispatch.register import init_register_schema
    from layout.storage import init_floor_schema
    from planning.batches import init_batch_schema
    from web.requests import WebRequest, WorkshopRequests

    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        for initialize in (init_floor_schema, init_batch_schema, init_position_schema,
                           init_register_schema, init_sheet_schema):
            initialize(db)
        app = WorkshopRequests(db)

        def send(path, *, data=None, query=None):
            response = app.handle(WebRequest("GET" if data is None else "POST", path,
                                             query or {}, data or {}, wants_json=True))
            return Reply(response.status, response.body)

        batch = open_scene(send)
        require(send("/issue", data=issue_fields(batch, "A", "a1")), 201)
        blocked = require(send("/issue", data=issue_fields(batch, "B", "b1")), 409)
        pending = require(send("/open", query={"batch": batch}), 200)
        if (blocked["code"], pending["positions"]["A"], pending["pending"], pending["arrival_count"]) != (
            "resource_conflict", "a", ["a1"], 0,
        ):
            raise RuntimeError(f"unexpected ordinary dispatch: {blocked}, {pending}")
        require(send("/arrive", data={"ticket": "a1", "outcome": "arrived"}), 200)
        require(send("/issue", data=issue_fields(batch, "B", "b1")), 201)
        after = require(send("/open", query={"batch": batch}), 200)
        if (after["positions"]["A"], after["pending"], after["arrival_count"]) != ("g", ["b1"], 1):
            raise RuntimeError(f"unexpected ordinary arrival: {after}")
        print(json.dumps({"blocked": blocked, "before": pending, "after": after}, ensure_ascii=False))


def transport():
    with TemporaryDirectory(prefix="clearance-wire-") as directory, ExitStack() as stack:
        root = Path(directory)
        hall = stack.enter_context(Site(root / "hall.sqlite3"))
        field = stack.enter_context(Site(root / "field.sqlite3"))
        query = {"revision": 1}
        if hall.send("/publish", data={"floor": FLOOR}, drop=True) is not None:
            raise RuntimeError("reply leaked to caller")
        hall.stop()
        if field.send("/publish", query=query).status != 404:
            raise RuntimeError("sites unexpectedly share a workspace")
        hall.start()
        recovered = require(hall.send("/publish", query=query), 200)
        if recovered["revision"] != 1 or recovered["floor"]["bays"] != FLOOR["bays"]:
            raise RuntimeError(f"wrong recovered revision: {recovered}")
        print(json.dumps({"isolated": True, "recovered": recovered}, ensure_ascii=False))


def observe(cut):
    with TemporaryDirectory(prefix="clearance-trial-") as directory, ExitStack() as stack:
        root = Path(directory)
        field = stack.enter_context(Site(root / "field.sqlite3", "--role", "field"))
        hall = stack.enter_context(Site(root / "hall.sqlite3", "--field-url", field.base))
        batch = open_scene(hall.send, trial=True)
        a = {"batch": batch, "ticket": "a1"}
        b = {"batch": batch, "ticket": "b1"}
        require(hall.send("/issue", data=issue_fields(batch, "A", "a1")), 201)
        hall.stop()
        events = []
        for action, event in (("clear", "c1"), ("waive", "w1")):
            reply = field.send("/clearance", data={**a, "event": event, "action": action})
            events.append((reply.status, reply.body))
        hall.start()
        if cut == "before":
            field.stop()
        try:
            hall.send("/issue", data=issue_fields(batch, "B", "b1"), drop=True)
        finally:
            hall.stop()
        field.stop()
        field.start()
        lookup = field.send("/passage", query=b)
        page = field.send("/passage", query=b, html=True)
        print(json.dumps({"cut": cut, "events": events, "lookup": [lookup.status, lookup.body],
                          "page": [page.status, page.body]}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description="巡展布景台请求夹具")
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("baseline")
    modes.add_parser("transport")
    observation = modes.add_parser("observe")
    observation.add_argument("cut", choices=("before", "after"))
    start = modes.add_parser("start")
    start.add_argument("--host", required=True, choices=(HOST,))
    start.add_argument("--port", required=True, type=int)
    start.add_argument("--db", default="workshop.sqlite3")
    args = parser.parse_args()
    if args.mode == "baseline":
        baseline()
    elif args.mode == "transport":
        transport()
    elif args.mode == "observe":
        observe(args.cut)
    else:
        os.execv(sys.executable, launch_args(args.db, args.port))


if __name__ == "__main__":
    main()
