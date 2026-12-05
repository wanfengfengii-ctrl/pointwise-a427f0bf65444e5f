"""清口试办声明的解析与校验。

试办在普通开批请求上增加可选 ``clearance`` 对象：
``{"a_lane": "A-P", "b_lane": "B-P"}``。
试办只含车辆 A、B；两条所选通道分别连接各自登记的起位与目标；
四个端点互异；两条通道的完整占用（源、目的、声明经过的展位/区域）
只交于恰好一个共用区域，且不共用任何展位。
"""
from dataclasses import dataclass

from layout.geometry import FloorGeometry
from layout.validation import valid_name
from planning.occupancy import shared_footprint


class ClearanceError(ValueError):
    """试办声明或试办操作不满足约定。"""

    def __init__(self, message: str, code: str = 'clearance_invalid'):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ClearancePlan:
    a_lane: str
    b_lane: str


def parse_clearance(payload) -> ClearancePlan | None:
    if payload is None:
        return None
    if isinstance(payload, str):
        import json
        try:
            payload = json.loads(payload)
        except ValueError as error:
            raise ClearanceError('clearance 须为有效的 JSON 对象。') from error
    if not isinstance(payload, dict) or set(payload) != {'a_lane', 'b_lane'}:
        raise ClearanceError('clearance 须为只含 a_lane、b_lane 的对象。')
    a_lane = payload['a_lane']
    b_lane = payload['b_lane']
    if not valid_name(a_lane) or not valid_name(b_lane):
        raise ClearanceError('clearance 的通道标识须为有效的非空标识。')
    if a_lane == b_lane:
        raise ClearanceError('A、B 须各选一条不同的通道。')
    return ClearancePlan(a_lane, b_lane)


def validate_trial(plan: ClearancePlan, floor, cars) -> ClearancePlan:
    """对照定版图版与本批登记车辆核对试办声明，不符抛 ClearanceError(400)。"""
    assignments = {item.car: item for item in cars}
    if len(cars) != 2 or set(assignments) != {'A', 'B'}:
        raise ClearanceError('清口试办只含车辆 A、B 两台。')
    geometry = FloorGeometry(floor)
    a_lane = geometry.get_lane(plan.a_lane)
    b_lane = geometry.get_lane(plan.b_lane)
    if a_lane is None:
        raise ClearanceError(f'clearance 的 A 通道 {plan.a_lane} 不在定版图版中。')
    if b_lane is None:
        raise ClearanceError(f'clearance 的 B 通道 {plan.b_lane} 不在定版图版中。')

    a_car = assignments['A']
    b_car = assignments['B']
    if a_lane.source != a_car.start or a_lane.destination != a_car.goal:
        raise ClearanceError(
            f'A 试办通道 {a_lane.id} 须连接 A 登记起位 {a_car.start} 与目标 {a_car.goal}。',
        )
    if b_lane.source != b_car.start or b_lane.destination != b_car.goal:
        raise ClearanceError(
            f'B 试办通道 {b_lane.id} 须连接 B 登记起位 {b_car.start} 与目标 {b_car.goal}。',
        )
    if a_lane.cars and 'A' not in a_lane.cars:
        raise ClearanceError(f'A 试办通道 {a_lane.id} 不允许车辆 A 通行。')
    if b_lane.cars and 'B' not in b_lane.cars:
        raise ClearanceError(f'B 试办通道 {b_lane.id} 不允许车辆 B 通行。')

    endpoints = (a_lane.source, a_lane.destination, b_lane.source, b_lane.destination)
    if len(set(endpoints)) != 4:
        raise ClearanceError('试办两条通道的四个端点须两两互异。')

    overlap = shared_footprint(geometry.footprint(a_lane.id), geometry.footprint(b_lane.id))
    if overlap.bays:
        raise ClearanceError(
            '试办两通道的完整占用不得共用展位：' + '、'.join(sorted(overlap.bays)) + '。',
        )
    if len(overlap.areas) != 1:
        areas = '、'.join(sorted(overlap.areas)) or '无'
        raise ClearanceError(f'试办两通道须只交于一个共用区域，当前共用区域为 {areas}。')
    return plan
