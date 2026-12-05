import sqlite3

from closeout.ledger import HandoverSheet, SheetLedger


class SheetNotFound(LookupError):
    pass


def handover(db: sqlite3.Connection, number: str) -> HandoverSheet:
    sheet = SheetLedger(db).find_by_number(number)
    if sheet is None:
        raise SheetNotFound(f'查无固定清单 {number}。')
    return sheet
