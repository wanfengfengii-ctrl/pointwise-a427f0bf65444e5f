import json
import sqlite3

from layout.catalog import FloorPlan, floor_from_payload, floor_payload


def init_floor_schema(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS floor_revisions (
            revision INTEGER PRIMARY KEY,
            snapshot TEXT NOT NULL
        )
    ''')


class FloorStore:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def insert_revision(self, floor: FloorPlan) -> int:
        cursor = self.db.execute(
            'INSERT INTO floor_revisions(snapshot) VALUES (?)',
            (json.dumps(floor_payload(floor), ensure_ascii=False),),
        )
        return cursor.lastrowid

    def load_revision(self, revision: int) -> FloorPlan | None:
        row = self.db.execute(
            'SELECT snapshot FROM floor_revisions WHERE revision = ?', (revision,),
        ).fetchone()
        if row is None:
            return None
        return floor_from_payload(json.loads(row[0]))
