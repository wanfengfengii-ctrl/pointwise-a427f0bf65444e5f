import json
import sqlite3
from dataclasses import asdict, dataclass

from clearance.trial import ClearancePlan
from layout.publication import get_published_floor
from layout.validation import valid_name


class BatchError(ValueError):
    def __init__(self, message: str, code: str = 'invalid_batch'):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class CarAssignment:
    car: str
    start: str
    goal: str


@dataclass(frozen=True)
class Batch:
    number: int
    revision: int
    cars: tuple[CarAssignment, ...]
    closed: bool = False
    clearance: ClearancePlan | None = None

    @property
    def starts(self) -> dict[str, str]:
        return {item.car: item.start for item in self.cars}

    @property
    def goals(self) -> dict[str, str]:
        return {item.car: item.goal for item in self.cars}


def init_batch_schema(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS batches (
            number INTEGER PRIMARY KEY,
            revision INTEGER NOT NULL REFERENCES floor_revisions(revision),
            cars TEXT NOT NULL,
            closed INTEGER NOT NULL DEFAULT 0 CHECK (closed IN (0, 1)),
            clearance TEXT
        )
    ''')
    columns = {row[1] for row in db.execute('PRAGMA table_info(batches)')}
    if 'clearance' not in columns:
        db.execute('ALTER TABLE batches ADD COLUMN clearance TEXT')


class BatchStore:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def insert(self, revision: int, cars: tuple[CarAssignment, ...],
               clearance: ClearancePlan | None = None) -> Batch:
        snapshot = json.dumps([asdict(item) for item in cars], ensure_ascii=False)
        clearance_text = (json.dumps(asdict(clearance), ensure_ascii=False)
                          if clearance is not None else None)
        cursor = self.db.execute(
            'INSERT INTO batches(revision, cars, clearance) VALUES (?, ?, ?)',
            (revision, snapshot, clearance_text),
        )
        return Batch(cursor.lastrowid, revision, cars, False, clearance)

    def get_batch(self, number: int) -> Batch:
        row = self.db.execute(
            'SELECT number, revision, cars, closed, clearance FROM batches WHERE number = ?',
            (number,),
        ).fetchone()
        if row is None:
            raise BatchError(f'查无批次 {number}。', 'unknown_batch')
        batch_id, revision, snapshot, closed, clearance_text = row
        cars = tuple(CarAssignment(**item) for item in json.loads(snapshot))
        clearance = None
        if clearance_text:
            clearance = ClearancePlan(**json.loads(clearance_text))
        return Batch(batch_id, revision, cars, bool(closed), clearance)

    def mark_closed(self, number: int) -> None:
        self.db.execute('UPDATE batches SET closed = 1 WHERE number = ?', (number,))


def open_batch(db: sqlite3.Connection, revision: int, registrations,
               clearance: ClearancePlan | None = None) -> Batch:
    """Register the batch in the caller's transaction that initializes positions."""
    if not db.in_transaction:
        raise RuntimeError('Opening a batch requires a transaction for initial positions.')
    floor = get_published_floor(db, revision)
    if not isinstance(registrations, list):
        raise BatchError('车辆登记须为数组。')
    if not registrations:
        raise BatchError('本批缺少车辆登记。', 'no_cars')
    bays = {bay.id for bay in floor.bays}
    names = set()
    starts = set()
    goals = set()
    cars = []
    for row in registrations:
        if (not isinstance(row, dict) or set(row) != {'car', 'start', 'goal'}
                or not all(valid_name(value) for value in row.values())):
            raise BatchError('每辆车须登记有效的车名、起位和目标位。')
        car = CarAssignment(**row)
        if car.car in names:
            raise BatchError(f'车辆 {car.car} 重复登记。')
        if car.start not in bays or car.goal not in bays:
            raise BatchError(f'车辆 {car.car} 的起位或目标不在指定图版。')
        if car.start in starts or car.goal in goals:
            raise BatchError(f'车辆 {car.car} 的起位或目标与同组车辆重复。')
        names.add(car.car)
        starts.add(car.start)
        goals.add(car.goal)
        cars.append(car)
    return BatchStore(db).insert(revision, tuple(sorted(cars, key=lambda car: car.car)),
                                 clearance)
