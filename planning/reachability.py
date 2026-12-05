from collections import deque
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from layout.geometry import FloorGeometry
from planning.moves import MoveStep, StepError, check_step


@dataclass(frozen=True)
class CompletionResult:
    reachable: bool
    steps: tuple[MoveStep, ...] = ()


def legal_steps(
    geometry: FloorGeometry, positions: Mapping[str, str], car: str,
) -> Iterator[MoveStep]:
    for lane in geometry.outgoing(positions[car]):
        try:
            yield check_step(geometry, positions, car, lane.id)
        except StepError:
            continue


def find_completion(
    geometry: FloorGeometry, positions: Mapping[str, str], goals: Mapping[str, str],
) -> CompletionResult:
    if positions.keys() != goals.keys():
        raise ValueError('确认布局与目标布局的车辆不一致。')
    cars = tuple(sorted(goals))
    start = tuple(positions[car] for car in cars)
    target = tuple(goals[car] for car in cars)
    parents = {start: None}
    queue = deque([start])
    while queue:
        state = queue.popleft()
        if state == target:
            path = []
            while parents[state] is not None:
                state, step = parents[state]
                path.append(step)
            return CompletionResult(True, tuple(reversed(path)))
        layout = dict(zip(cars, state))
        for index, car in enumerate(cars):
            for step in legal_steps(geometry, layout, car):
                successor = state[:index] + (step.destination,) + state[index + 1:]
                if successor not in parents:
                    parents[successor] = (state, step)
                    queue.append(successor)
    return CompletionResult(False)
