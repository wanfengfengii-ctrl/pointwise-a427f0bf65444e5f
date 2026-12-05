import sqlite3
from dataclasses import dataclass

from clearance.store import ClearanceStore
from closeout.eligibility import Eligibility, check_close_eligibility
from closeout.ledger import ClearanceBasis, HandoverSheet, SheetLedger, build_sheet
from dispatch.register import IssueRegister
from planning.batches import BatchStore


@dataclass(frozen=True)
class CloseResult:
    code: str
    message: str
    eligibility: Eligibility | None = None
    sheet: HandoverSheet | None = None


def close(db: sqlite3.Connection, batch_id: int) -> CloseResult:
    with db:
        db.execute('BEGIN IMMEDIATE')
        batches = BatchStore(db)
        batch = batches.get_batch(batch_id)
        ledger = SheetLedger(db)
        existing = ledger.find_by_batch(batch_id)
        if existing is not None:
            return CloseResult('close_replay', '已取回本批固定清单。', sheet=existing)
        eligibility = check_close_eligibility(db, batch)
        if eligibility.pending:
            return CloseResult('pending_tickets', '仍有正式原单待结清。', eligibility)
        if eligibility.differences:
            return CloseResult('off_target', '仍有车辆未确认到达目标。', eligibility)
        arrivals = IssueRegister(db).list_arrivals(batch_id)
        basis_rows = ClearanceStore(db).list_grants_for_batch(batch_id)
        clearance = tuple(ClearanceBasis(**row) for row in basis_rows)
        sheet = build_sheet(batch, eligibility.positions, arrivals, clearance)
        ledger.insert_sheet(sheet)
        batches.mark_closed(batch_id)
        return CloseResult('closed', '本批已交场并固定清单。', sheet=sheet)
