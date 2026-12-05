from collections.abc import Mapping

from layout.geometry import Footprint


def occupied_bays(positions: Mapping[str, str], excluding: str | None = None) -> frozenset[str]:
    return frozenset(bay for car, bay in positions.items() if car != excluding)


def blocked_bays(footprint: Footprint, positions: Mapping[str, str], car: str) -> frozenset[str]:
    return footprint.bays & occupied_bays(positions, excluding=car)


def shared_footprint(left: Footprint, right: Footprint) -> Footprint:
    return Footprint(left.bays & right.bays, left.areas & right.areas)
