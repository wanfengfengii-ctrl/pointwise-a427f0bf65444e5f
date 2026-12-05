from dataclasses import dataclass
from itertools import combinations

from dispatch.register import IssuedMove
from layout.geometry import FloorGeometry
from planning.moves import MoveStep, StepError, apply_step, check_step
from planning.occupancy import shared_footprint
from planning.reachability import find_completion


@dataclass(frozen=True)
class CommitmentResult:
    allowed: bool
    code: str
    message: str


def _resource_conflict(geometry: FloorGeometry, steps: tuple[MoveStep, ...]) -> str | None:
    for left, right in combinations(steps, 2):
        overlap = shared_footprint(geometry.footprint(left.lane), geometry.footprint(right.lane))
        resources = [f'展位 {bay}' for bay in sorted(overlap.bays)]
        resources.extend(f'区域 {area}' for area in sorted(overlap.areas))
        if resources:
            return f'通道 {left.lane} 与 {right.lane} 共占' + '、'.join(resources) + '。'
    return None


def check_commitments(
    geometry: FloorGeometry, positions: dict[str, str], goals: dict[str, str],
    pending: tuple[IssuedMove, ...], candidate: MoveStep,
) -> CommitmentResult:
    for ticket in pending:
        if ticket.step.car == candidate.car:
            return CommitmentResult(False, 'car_pending', f'车辆 {candidate.car} 仍有原单 {ticket.number} 待结清。')
    steps = tuple(ticket.step for ticket in pending) + (candidate,)
    conflict = _resource_conflict(geometry, steps)
    if conflict is not None:
        return CommitmentResult(False, 'resource_conflict', conflict)

    # A stock layout can be reached through several settlement orders. The
    # unresolved original steps are part of its identity for this search.
    stack = [(positions, steps)]
    seen = set()
    cars = tuple(sorted(positions))
    while stack:
        layout, remaining = stack.pop()
        state = (tuple(layout[car] for car in cars), remaining)
        if state in seen:
            continue
        seen.add(state)
        if not remaining:
            if not find_completion(geometry, layout, goals).reachable:
                return CommitmentResult(False, 'no_completion', '这些指令可能使车辆无路完成布景。')
            continue
        for index, step in enumerate(remaining):
            rest = remaining[:index] + remaining[index + 1:]
            try:
                checked = check_step(geometry, layout, step.car, step.lane)
                if checked != step:
                    raise StepError('changed_step', '原工步与可能的现场布局不一致。')
                after_move = apply_step(layout, step)
            except StepError as error:
                return CommitmentResult(False, 'order_conflict', str(error))
            stack.append((layout, rest))
            stack.append((after_move, rest))
    return CommitmentResult(True, 'compatible', '指令可共同兑现且仍可完工。')
