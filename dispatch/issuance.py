import sqlite3
from dataclasses import dataclass

from dispatch.commitments import check_commitments
from dispatch.positions import PositionStore
from dispatch.register import IssueRegister, IssuedMove
from layout.geometry import FloorGeometry
from layout.publication import get_published_floor
from layout.validation import valid_name
from planning.batches import BatchStore
from planning.moves import StepError, check_step


@dataclass(frozen=True)
class IssueDecision:
    code: str
    message: str
    ticket: IssuedMove | None = None
    created: bool = False


def issue(db: sqlite3.Connection, batch_id: int, car: str, lane: str, number: str) -> IssueDecision:
    if not valid_name(number):
        return IssueDecision('invalid_ticket', '原号须为有效的非空标识。')
    with db:
        db.execute('BEGIN IMMEDIATE')
        register = IssueRegister(db)
        original = register.find(number)
        if original is not None:
            if (batch_id, car, lane) != (original.batch, original.step.car, original.step.lane):
                return IssueDecision('ticket_mismatch', '该原号已登记给另一批次或工步。')
            return IssueDecision('issue_replay', '已取回原单。', original)
        batch = BatchStore(db).get_batch(batch_id)
        if batch.closed:
            return IssueDecision('batch_closed', '本批已交场，发单已结束。')
        geometry = FloorGeometry(get_published_floor(db, batch.revision))
        positions = PositionStore(db).read_positions(batch_id)
        try:
            candidate = check_step(geometry, positions, car, lane)
        except StepError as error:
            return IssueDecision(error.code, str(error))
        decision = check_commitments(geometry, positions, batch.goals,
                                     register.list_pending(batch_id), candidate)
        if not decision.allowed:
            return IssueDecision(decision.code, decision.message)
        ticket = register.record_issue(number, batch_id, candidate)
        return IssueDecision('issued', '正式原单已领出。', ticket, created=True)
