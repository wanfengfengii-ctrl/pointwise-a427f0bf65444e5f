import sqlite3
from dataclasses import dataclass, replace

from planning.moves import MoveStep


@dataclass(frozen=True)
class IssuedMove:
    number: str
    batch: int
    step: MoveStep
    outcome: str = 'pending'
    settled_bay: str | None = None
    arrival_seq: int | None = None


def init_register_schema(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS issued_moves (
            number TEXT PRIMARY KEY NOT NULL,
            batch INTEGER NOT NULL REFERENCES batches(number),
            car TEXT NOT NULL,
            lane TEXT NOT NULL,
            source TEXT NOT NULL,
            destination TEXT NOT NULL,
            outcome TEXT NOT NULL DEFAULT 'pending',
            settled_bay TEXT,
            arrival_seq INTEGER,
            UNIQUE (batch, arrival_seq),
            CHECK (
                (outcome = 'pending' AND settled_bay IS NULL AND arrival_seq IS NULL)
                OR (outcome = 'released' AND settled_bay IS NOT NULL AND arrival_seq IS NULL)
                OR (outcome = 'arrived' AND settled_bay IS NOT NULL AND arrival_seq IS NOT NULL)
            )
        )
    ''')
    db.execute('''
        CREATE UNIQUE INDEX IF NOT EXISTS one_pending_move_per_car
        ON issued_moves(batch, car) WHERE outcome = 'pending'
    ''')


_COLUMNS = 'number, batch, car, lane, source, destination, outcome, settled_bay, arrival_seq'


def _ticket(row) -> IssuedMove:
    number, batch, car, lane, source, destination, outcome, bay, sequence = row
    return IssuedMove(number, batch, MoveStep(car, lane, source, destination), outcome, bay, sequence)


class IssueRegister:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def find(self, number: str) -> IssuedMove | None:
        row = self.db.execute(
            f'SELECT {_COLUMNS} FROM issued_moves WHERE number = ?', (number,),
        ).fetchone()
        return _ticket(row) if row is not None else None

    def list_pending(self, batch: int) -> tuple[IssuedMove, ...]:
        rows = self.db.execute(f'''
            SELECT {_COLUMNS} FROM issued_moves
            WHERE batch = ? AND outcome = 'pending' ORDER BY number
        ''', (batch,))
        return tuple(_ticket(row) for row in rows)

    def record_issue(self, number: str, batch: int, step: MoveStep) -> IssuedMove:
        self.db.execute('''
            INSERT INTO issued_moves(number, batch, car, lane, source, destination)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (number, batch, step.car, step.lane, step.source, step.destination))
        return IssuedMove(number, batch, step)

    def record_outcome(self, ticket: IssuedMove, outcome: str, bay: str) -> IssuedMove:
        sequence = None
        if outcome == 'arrived':
            sequence = self.db.execute('''
                SELECT COALESCE(MAX(arrival_seq), 0) + 1 FROM issued_moves WHERE batch = ?
            ''', (ticket.batch,)).fetchone()[0]
        cursor = self.db.execute('''
            UPDATE issued_moves SET outcome = ?, settled_bay = ?, arrival_seq = ?
            WHERE number = ? AND outcome = 'pending'
        ''', (outcome, bay, sequence, ticket.number))
        if cursor.rowcount != 1:
            raise RuntimeError('Only an outstanding ticket may be settled.')
        return replace(ticket, outcome=outcome, settled_bay=bay, arrival_seq=sequence)

    def list_arrivals(self, batch: int) -> tuple[IssuedMove, ...]:
        rows = self.db.execute(f'''
            SELECT {_COLUMNS} FROM issued_moves
            WHERE batch = ? AND outcome = 'arrived' ORDER BY arrival_seq
        ''', (batch,))
        return tuple(_ticket(row) for row in rows)

    def first_ticket_number(self, batch: int, car: str) -> str | None:
        """Return the first issued original number for a car in this batch.

        Insertion order follows the rowid of the rowid-backed primary key table;
        the trial clearance case is bound to A's first ticket only.
        """
        row = self.db.execute(
            'SELECT number FROM issued_moves WHERE batch = ? AND car = ? ORDER BY rowid LIMIT 1',
            (batch, car),
        ).fetchone()
        return row[0] if row is not None else None
