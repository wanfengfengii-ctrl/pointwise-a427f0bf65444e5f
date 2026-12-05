import json
import sqlite3
from dataclasses import asdict, dataclass

from dispatch.register import IssuedMove
from planning.batches import Batch


@dataclass(frozen=True)
class ArrivalEntry:
    sequence: int
    ticket: str
    car: str
    lane: str
    source: str
    destination: str


@dataclass(frozen=True)
class ClearanceBasis:
    a_ticket: str
    b_ticket: str
    clear_event: str
    waive_event: str


@dataclass(frozen=True)
class HandoverSheet:
    number: str
    batch: int
    revision: int
    goals: tuple[tuple[str, str], ...]
    positions: tuple[tuple[str, str], ...]
    arrivals: tuple[ArrivalEntry, ...]
    clearance: tuple[ClearanceBasis, ...] = ()


def sheet_payload(sheet: HandoverSheet) -> dict:
    return {
        'number': sheet.number,
        'batch': sheet.batch,
        'revision': sheet.revision,
        'goals': dict(sheet.goals),
        'positions': dict(sheet.positions),
        'arrivals': [asdict(entry) for entry in sheet.arrivals],
        'clearance': [asdict(entry) for entry in sheet.clearance],
    }


def _from_snapshot(snapshot: str) -> HandoverSheet:
    body = json.loads(snapshot)
    return HandoverSheet(
        body['number'], body['batch'], body['revision'], tuple(body['goals'].items()),
        tuple(body['positions'].items()), tuple(ArrivalEntry(**entry) for entry in body['arrivals']),
        tuple(ClearanceBasis(**entry) for entry in body.get('clearance', ())),
    )


def build_sheet(
    batch: Batch, positions: dict[str, str], arrivals: tuple[IssuedMove, ...],
    clearance: tuple[ClearanceBasis, ...] = (),
) -> HandoverSheet:
    entries = tuple(
        ArrivalEntry(move.arrival_seq, move.number, move.step.car, move.step.lane,
                     move.step.source, move.step.destination)
        for move in arrivals
    )
    return HandoverSheet(f'S-{batch.number}', batch.number, batch.revision,
                         tuple(batch.goals.items()), tuple(sorted(positions.items())), entries,
                         tuple(clearance))


def init_sheet_schema(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS handover_sheets (
            number TEXT PRIMARY KEY NOT NULL,
            batch INTEGER NOT NULL UNIQUE REFERENCES batches(number),
            snapshot TEXT NOT NULL
        )
    ''')


class SheetLedger:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def insert_sheet(self, sheet: HandoverSheet) -> None:
        self.db.execute(
            'INSERT INTO handover_sheets(number, batch, snapshot) VALUES (?, ?, ?)',
            (sheet.number, sheet.batch, json.dumps(sheet_payload(sheet), ensure_ascii=False)),
        )

    def find_by_batch(self, batch: int) -> HandoverSheet | None:
        row = self.db.execute(
            'SELECT snapshot FROM handover_sheets WHERE batch = ?', (batch,),
        ).fetchone()
        return _from_snapshot(row[0]) if row is not None else None

    def find_by_number(self, number: str) -> HandoverSheet | None:
        row = self.db.execute(
            'SELECT snapshot FROM handover_sheets WHERE number = ?', (number,),
        ).fetchone()
        return _from_snapshot(row[0]) if row is not None else None
