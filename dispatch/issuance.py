import sqlite3
from dataclasses import dataclass

from clearance.store import ClearanceStore
from dispatch.commitments import check_commitments
from dispatch.positions import PositionStore
from dispatch.register import IssueRegister, IssuedMove
from layout.geometry import FloorGeometry
from layout.publication import get_published_floor
from layout.validation import valid_name
from planning.batches import Batch, BatchStore
from planning.moves import StepError, check_step


@dataclass(frozen=True)
class IssueDecision:
    code: str
    message: str
    ticket: IssuedMove | None = None
    created: bool = False
    # 试办 B 申请的三态：waiting（409）、pending_check（202）、granted（成功）。
    state: str | None = None


def _trial_lane_for(car: str, plan) -> str | None:
    if car == 'A':
        return plan.a_lane
    if car == 'B':
        return plan.b_lane
    return None


def issue(db: sqlite3.Connection, batch_id: int, car: str, lane: str, number: str,
          peer=None) -> IssueDecision:
    if not valid_name(number):
        return IssueDecision('invalid_ticket', '原号须为有效的非空标识。')
    with db:
        db.execute('BEGIN IMMEDIATE')
        register = IssueRegister(db)
        original = register.find(number)
        if original is not None:
            if (batch_id, car, lane) != (original.batch, original.step.car, original.step.lane):
                return IssueDecision('ticket_mismatch', '该原号已登记给另一批次或工步。')
            batch = BatchStore(db).get_batch(batch_id)
            state = 'granted' if batch.clearance is not None and car == 'B' else None
            return IssueDecision('issue_replay', '已取回原单。', original, state=state)
        batch = BatchStore(db).get_batch(batch_id)
        if batch.closed:
            return IssueDecision('batch_closed', '本批已交场，发单已结束。')
        geometry = FloorGeometry(get_published_floor(db, batch.revision))
        positions = PositionStore(db).read_positions(batch_id)

        if batch.clearance is not None:
            return _issue_trial(db, batch, geometry, positions, register,
                                car, lane, number, peer)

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


def _issue_trial(db, batch: Batch, geometry, positions, register: IssueRegister,
                 car: str, lane: str, number: str, peer) -> IssueDecision:
    plan = batch.clearance
    expected_lane = _trial_lane_for(car, plan)
    if expected_lane is None:
        return IssueDecision('clearance_trial_car', '清口试办只含车辆 A、B 两台。')
    if lane != expected_lane:
        return IssueDecision(
            'clearance_lane_only',
            f'清口试办只按所选通道 {expected_lane} 为车辆 {car} 领单，普通通道不能绕过。',
        )
    try:
        candidate = check_step(geometry, positions, car, lane)
    except StepError as error:
        return IssueDecision(error.code, str(error))

    for pending in register.list_pending(batch.number):
        if pending.step.car == car:
            return IssueDecision(
                'car_pending',
                f'车辆 {car} 仍有原单 {pending.number} 待结清，另一原号不能取得本车过口资格。',
            )

    if car == 'A':
        # A 首单沿用既有正式领单裁决；它是现场途中事件绑定的原号。
        decision = check_commitments(geometry, positions, batch.goals,
                                     register.list_pending(batch.number), candidate)
        if not decision.allowed:
            return IssueDecision(decision.code, decision.message)
        ticket = register.record_issue(number, batch.number, candidate)
        return IssueDecision('issued', '正式原单已领出。', ticket, created=True)

    # 车辆 B 的试办申请：先核现场 A 首张原单的清口/折返事实。
    a_ticket = register.first_ticket_number(batch.number, 'A')
    if a_ticket is None:
        return IssueDecision(
            'clearance_waiting', 'A 首单尚未领出，清口试办的现场条件尚未开始。',
            state='waiting',
        )
    a_move = register.find(a_ticket)

    if peer is not None:
        view = peer.check_case(batch.number, a_ticket)
        if view is None:
            # 连不上现场工作台：无法核明是否已经放行，只能待核，绝不登记 B 原单。
            return IssueDecision(
                'pending_check',
                '无法连到现场工作台核明清口状态，B 申请待核；待核没有执行资格。',
                state='pending_check',
            )
    else:
        view = ClearanceStore(db).case_view(batch.number, a_ticket)

    early_ready = bool(
        view is not None and view.get('eligible')
        and a_move is not None and a_move.outcome == 'pending'
    )
    if early_ready:
        grant = {
            'number': number,
            'batch': batch.number,
            'step': {
                'car': candidate.car, 'lane': candidate.lane,
                'source': candidate.source, 'destination': candidate.destination,
            },
            'clearance': {
                'a_ticket': a_ticket,
                'b_ticket': number,
                'clear_event': view['clear_event'],
                'waive_event': view['waive_event'],
            },
        }
        ticket = register.record_issue(number, batch.number, candidate)
        ClearanceStore(db).insert_grant(grant)
        return IssueDecision(
            'issued',
            f'现场已确认 A 原单 {a_ticket} 同单车尾实清口（事件 {view["clear_event"]}）'
            f'且已放弃折返（事件 {view["waive_event"]}），B 原单 {number} 提前放行；'
            'A 单不结清、确认车位与实走记录不变。',
            ticket, created=True, state='granted',
        )

    # 提前放行条件不成立时，回到普通领单裁决：A 若已实返起位报 released
    # 或正常到位 arrived，冲突原单结清后 B 可照常领单。
    decision = check_commitments(geometry, positions, batch.goals,
                                 register.list_pending(batch.number), candidate)
    if decision.allowed:
        ticket = register.record_issue(number, batch.number, candidate)
        return IssueDecision('issued', '正式原单已领出。', ticket,
                             created=True, state='granted')

    if view is not None and view.get('turn_event'):
        message = (
            f'A 首单 {a_ticket} 已先受理折返决定（事件 {view["turn_event"]}）：'
            '须等 A 实返起位并以 released 结清该单后，B 才可照常领单。'
        )
    elif view is not None and (view.get('clear_event') or view.get('waive_event')):
        missing = []
        if not view.get('clear_event'):
            missing.append('同单车尾实清口')
        if not view.get('waive_event'):
            missing.append('放弃折返')
        message = f'现场条件未满足：尚缺 A 原单 {a_ticket} 的' + '、'.join(missing) + '。'
    else:
        message = (
            f'现场尚未确认 A 原单 {a_ticket} 同单实清口且已放弃折返，'
            'B 过口条件仍在等待。'
        )
    return IssueDecision('clearance_waiting', message, state='waiting')
