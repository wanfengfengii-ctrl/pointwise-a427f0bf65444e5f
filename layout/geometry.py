from dataclasses import dataclass

from layout.catalog import FloorPlan, Lane


@dataclass(frozen=True)
class Footprint:
    bays: frozenset[str]
    areas: frozenset[str]


class FloorGeometry:
    def __init__(self, floor: FloorPlan):
        self.bays = frozenset(bay.id for bay in floor.bays)
        self._lanes = {}
        self._footprints = {}
        outgoing = {}
        for lane in sorted(floor.lanes, key=lambda item: item.id):
            self._lanes[lane.id] = lane
            outgoing.setdefault(lane.source, []).append(lane)
            self._footprints[lane.id] = Footprint(
                frozenset((lane.source, lane.destination, *lane.bays)),
                frozenset(lane.areas),
            )
        self._outgoing = {bay: tuple(lanes) for bay, lanes in outgoing.items()}

    def outgoing(self, bay: str) -> tuple[Lane, ...]:
        return self._outgoing.get(bay, ())

    def get_lane(self, lane_id: str) -> Lane | None:
        return self._lanes.get(lane_id)

    def footprint(self, lane_id: str) -> Footprint:
        return self._footprints[lane_id]
