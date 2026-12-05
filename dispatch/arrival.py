import sqlite3
from dataclasses import dataclass

from dispatch.positions import PositionError, PositionStore
from dispatch.register import IssueRegister, IssuedMove


@dataclass(frozen=True)
class ArrivalResult:
    code: str
    message: str
    ticket: IssuedMove | None = None


def _settled_result(ticket: IssuedMove) -> ArrivalResult:
    if ticket.outcome == 'arrived':
        return ArrivalResult('arrived', '原单已到位。', ticket)
    return ArrivalResult('released', '原单已交回。', ticket)


def arrive(
    db: sqlite3.Connection, number: str, outcome: str, batch_id: int | None = None,
    clearance_guard: dict | None = None,
) -> ArrivalResult:
    if outcome not in ('arrived', 'released'):
        return ArrivalResult('invalid_outcome', '请选择已到位或放弃。')
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            register = IssueRegister(db)
            ticket = register.find(number)
            if ticket is None or (batch_id is not None and ticket.batch != batch_id):
                return ArrivalResult('unknown_ticket', '查无该正式原单。')
            if ticket.outcome != 'pending':
                if ticket.outcome != outcome:
                    return ArrivalResult('outcome_conflict', '报到与原结清结果矛盾。')
                return _settled_result(ticket)

            positions = PositionStore(db)
            if outcome == 'arrived':
                if clearance_guard and clearance_guard.get('turn_event'):
                    return ArrivalResult(
                        'turn_return_required',
                        f'A 试办首单 {ticket.number} 已受理折返决定'
                        f'（现场事件 {clearance_guard["turn_event"]}）：'
                        '只能在车辆实返起位后报 released 结清，不能用 arrived 提前结清。',
                    )
                positions.apply_arrival(ticket.batch, ticket.step)
                bay = ticket.step.destination
            else:
                bay = positions.read_positions(ticket.batch)[ticket.step.car]
            return _settled_result(register.record_outcome(ticket, outcome, bay))
    except PositionError as error:
        return ArrivalResult('position_conflict', str(error))
