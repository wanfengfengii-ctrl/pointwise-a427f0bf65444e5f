import sqlite3

from planning.batches import Batch
from planning.moves import MoveStep


class PositionError(ValueError):
    pass


def init_position_schema(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS positions (
            batch INTEGER NOT NULL REFERENCES batches(number),
            car TEXT NOT NULL,
            bay TEXT NOT NULL,
            PRIMARY KEY (batch, car),
            UNIQUE (batch, bay)
        )
    ''')


class PositionStore:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def initialize(self, batch: Batch) -> None:
        self.db.executemany(
            'INSERT INTO positions(batch, car, bay) VALUES (?, ?, ?)',
            ((batch.number, item.car, item.start) for item in batch.cars),
        )

    def read_positions(self, batch: int) -> dict[str, str]:
        cursor = self.db.execute(
            'SELECT car, bay FROM positions WHERE batch = ? ORDER BY car', (batch,),
        )
        return dict(cursor)

    def apply_arrival(self, batch: int, step: MoveStep) -> None:
        cursor = self.db.execute('''
            UPDATE positions SET bay = ?
            WHERE batch = ? AND car = ? AND bay = ?
              AND NOT EXISTS (SELECT 1 FROM positions WHERE batch = ? AND bay = ?)
        ''', (step.destination, batch, step.car, step.source, batch, step.destination))
        if cursor.rowcount != 1:
            raise PositionError('确认起位或目的位与原单不符，无法登记到位。')
