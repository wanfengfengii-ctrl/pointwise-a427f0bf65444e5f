from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Bay:
    id: str


@dataclass(frozen=True)
class SharedArea:
    id: str


@dataclass(frozen=True)
class Lane:
    id: str
    source: str
    destination: str
    bays: tuple[str, ...] = ()
    areas: tuple[str, ...] = ()
    cars: tuple[str, ...] = ()


@dataclass(frozen=True)
class FloorPlan:
    bays: tuple[Bay, ...]
    areas: tuple[SharedArea, ...]
    lanes: tuple[Lane, ...]


def _array(value, label: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f'{label}须为数组。')
    return value


def _names(value, label: str) -> tuple[str, ...]:
    names = _array(value, label)
    if any(not isinstance(name, str) for name in names):
        raise ValueError(f'{label}须包含字符串标识。')
    return tuple(names)


def floor_from_payload(payload) -> FloorPlan:
    if not isinstance(payload, dict) or set(payload) != {'bays', 'areas', 'lanes'}:
        raise ValueError('场地图须提供 bays、areas 和 lanes。')
    bays = tuple(Bay(name) for name in _names(payload['bays'], '展位'))
    areas = tuple(SharedArea(name) for name in _names(payload['areas'], '共用区域'))
    lanes = []
    required = {'id', 'source', 'destination'}
    allowed = required | {'bays', 'areas', 'cars'}
    for index, row in enumerate(_array(payload['lanes'], '通道'), start=1):
        label = f'第 {index} 条通道'
        if not isinstance(row, dict) or not required <= row.keys() <= allowed:
            raise ValueError(f'{label}的字段不完整或无法识别。')
        if any(not isinstance(row[key], str) for key in required):
            raise ValueError(f'{label}的标识和端点须为字符串。')
        lanes.append(Lane(
            row['id'], row['source'], row['destination'],
            _names(row.get('bays', []), f'{label}的经过展位'),
            _names(row.get('areas', []), f'{label}的经过区域'),
            _names(row.get('cars', []), f'{label}的允许车辆'),
        ))
    return FloorPlan(bays, areas, tuple(lanes))


def floor_payload(floor: FloorPlan) -> dict:
    return {
        'bays': [bay.id for bay in floor.bays],
        'areas': [area.id for area in floor.areas],
        'lanes': [asdict(lane) for lane in floor.lanes],
    }
