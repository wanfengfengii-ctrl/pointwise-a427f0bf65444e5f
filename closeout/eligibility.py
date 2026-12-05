import sqlite3
from dataclasses import dataclass

from dispatch.positions import PositionStore
from dispatch.register import IssueRegister
from planning.batches import Batch


@dataclass(frozen=True)
class BayDifference:
    car: str
    actual: str
    goal: str


@dataclass(frozen=True)
class Eligibility:
    positions: dict[str, str]
    differences: tuple[BayDifference, ...]
    pending: tuple[str, ...]

    @property
    def ready(self) -> bool:
        return not self.pending and not self.differences


def check_close_eligibility(db: sqlite3.Connection, batch: Batch) -> Eligibility:
    positions = PositionStore(db).read_positions(batch.number)
    differences = tuple(
        BayDifference(car, positions[car], goal)
        for car, goal in batch.goals.items() if positions[car] != goal
    )
    pending = tuple(ticket.number for ticket in IssueRegister(db).list_pending(batch.number))
    return Eligibility(positions, differences, pending)
