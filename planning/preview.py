from dataclasses import dataclass

from layout.geometry import FloorGeometry
from planning.batches import Batch
from planning.moves import MoveStep, StepError, apply_step, check_step
from planning.reachability import find_completion, legal_steps


@dataclass(frozen=True)
class PreviewResult:
    code: str
    message: str
    step: MoveStep | None = None
    plan: tuple[MoveStep, ...] = ()


def preview_step(
    geometry: FloorGeometry, batch: Batch, positions: dict[str, str],
    car: str, lane_id: str | None,
) -> PreviewResult:
    if batch.closed:
        return PreviewResult('batch_closed', '本批已交场，现场指令已结清。')
    if car not in positions:
        return PreviewResult('unknown_car', f'本批没有车辆 {car}。')
    if lane_id is None:
        if next(legal_steps(geometry, positions, car), None) is None:
            return PreviewResult('no_exit', f'车辆 {car} 在 {positions[car]} 没有可走出口。')
        return PreviewResult('choose_lane', '请选择通道进行试走。')
    try:
        step = check_step(geometry, positions, car, lane_id)
    except StepError as error:
        return PreviewResult(error.code, str(error))
    result = find_completion(geometry, apply_step(positions, step), batch.goals)
    if not result.reachable:
        return PreviewResult('unreachable', '这一步可走，但走完后无法完成布景。', step)
    return PreviewResult('ready', '按确认车位推演，这一步可走且仍可完工。', step, result.steps)
