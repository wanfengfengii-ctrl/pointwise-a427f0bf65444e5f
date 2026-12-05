from layout.catalog import FloorPlan


class LayoutError(ValueError):
    def __init__(self, message: str, code: str = 'invalid_floor'):
        super().__init__(message)
        self.code = code


def valid_name(value) -> bool:
    return (isinstance(value, str) and bool(value) and value == value.strip()
            and value.isprintable())


def _unique(names, label: str) -> set[str]:
    seen = set()
    for name in names:
        if not valid_name(name):
            raise LayoutError(f'{label}存在无效标识。')
        if name in seen:
            raise LayoutError(f'{label}重复使用标识 {name}。')
        seen.add(name)
    return seen


def _references(names, known: set[str], label: str) -> None:
    for name in names:
        if name not in known:
            raise LayoutError(f'{label}引用不存在的标识 {name}。')


def validate_floor(floor: FloorPlan) -> None:
    bays = _unique((bay.id for bay in floor.bays), '展位')
    areas = _unique((area.id for area in floor.areas), '共用区域')
    _unique((lane.id for lane in floor.lanes), '通道')
    for lane in floor.lanes:
        label = f'通道 {lane.id}'
        _references((lane.source,), bays, f'{label}的起点')
        _references((lane.destination,), bays, f'{label}的终点')
        if lane.source == lane.destination:
            raise LayoutError(f'{label}的起点与终点相同。')
        _references(_unique(lane.bays, f'{label}的经过展位'), bays, f'{label}的经过展位')
        _references(_unique(lane.areas, f'{label}的经过区域'), areas, f'{label}的经过区域')
        _unique(lane.cars, f'{label}的允许车辆')
