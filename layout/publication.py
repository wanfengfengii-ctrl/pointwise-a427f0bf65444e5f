import sqlite3

from layout.catalog import FloorPlan
from layout.storage import FloorStore
from layout.validation import LayoutError, validate_floor


def publish(db: sqlite3.Connection, floor: FloorPlan) -> int:
    validate_floor(floor)
    with db:
        db.execute('BEGIN IMMEDIATE')
        return FloorStore(db).insert_revision(floor)


def get_published_floor(db: sqlite3.Connection, revision: int) -> FloorPlan:
    floor = FloorStore(db).load_revision(revision)
    if floor is None:
        raise LayoutError(f'查无定版 {revision}。', 'unknown_revision')
    return floor
