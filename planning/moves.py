from collections.abc import Mapping
from dataclasses import dataclass

from layout.geometry import FloorGeometry
from planning.occupancy import blocked_bays


@dataclass(frozen=True)
class MoveStep:
    car: str
    lane: str
    source: str
    destination: str


class StepError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def check_step(
    geometry: FloorGeometry, positions: Mapping[str, str], car: str, lane_id: str,
) -> MoveStep:
    if car not in positions:
        raise StepError('unknown_car', f'本批没有车辆 {car}。')
    lane = geometry.get_lane(lane_id)
    if lane is None:
        raise StepError('unknown_lane', f'图版没有通道 {lane_id}。')
    if lane.source != positions[car]:
        raise StepError('wrong_source', f'通道 {lane.id} 不从 {car} 的车位 {positions[car]} 出发。')
    if lane.cars and car not in lane.cars:
        raise StepError('forbidden_car', f'通道 {lane.id} 不允许车辆 {car} 通行。')
    blockers = blocked_bays(geometry.footprint(lane_id), positions, car)
    if blockers:
        names = '、'.join(sorted(blockers))
        raise StepError('blocked_bay', f'通道 {lane.id} 经过已占展位 {names}。')
    return MoveStep(car, lane.id, lane.source, lane.destination)


def apply_step(positions: Mapping[str, str], step: MoveStep) -> dict[str, str]:
    if positions.get(step.car) != step.source:
        raise StepError('wrong_source', f'车辆 {step.car} 不在该步原起位 {step.source}。')
    updated = dict(positions)
    updated[step.car] = step.destination
    return updated
