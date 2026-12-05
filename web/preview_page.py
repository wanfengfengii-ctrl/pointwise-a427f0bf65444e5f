from html import escape
from urllib.parse import urlencode

from layout.catalog import Lane
from planning.batches import Batch
from planning.preview import PreviewResult


def text(value) -> str:
    return escape(str(value), quote=True)


def link(path: str, label: str, **query) -> str:
    url = path
    if query:
        url += '?' + urlencode(query)
    return f'<a href="{text(url)}">{text(label)}</a>'


def hidden(**values) -> str:
    return ''.join(f'<input type="hidden" name="{text(key)}" value="{text(value)}">'
                   for key, value in values.items())


def position_table(positions: dict[str, str], goals: dict[str, str]) -> str:
    rows = ''.join(f'<tr><th scope="row">{text(car)}</th><td>{text(bay)}</td>'
                   f'<td>{text(goals[car])}</td></tr>' for car, bay in positions.items())
    return ('<table><thead><tr><th>车辆</th><th>确认车位</th><th>目标</th></tr></thead>'
            f'<tbody>{rows}</tbody></table>')


def render_preview(
    batch: Batch, side: str, car: str, lanes: tuple[Lane, ...],
    positions: dict[str, str], result: PreviewResult,
) -> str:
    side_label = '东侧' if side == 'east' else '西侧'
    parts = [f'<h1>{side_label}试走 · 批次 {batch.number}</h1>',
             f'<p>定版 {batch.revision}</p>', position_table(positions, batch.goals),
             '<p>选车：' + ' · '.join(link('/preview', item.car, batch=batch.number,
                                          side=side, car=item.car) for item in batch.cars) + '</p>']
    if lanes and not batch.closed:
        options = ''.join(f'<option value="{text(lane.id)}">{text(lane.id)} '
                          f'→ {text(lane.destination)}</option>' for lane in lanes)
        fields = hidden(batch=batch.number, side=side, car=car)
        parts.append(f'<form method="get" action="/preview">{fields}'
                     f'<label>{text(car)} 的通道 <select name="lane">{options}</select></label>'
                     '<button>试走</button></form>')
    parts.append(f'<section data-preview="{text(result.code)}"><h2>试走结果</h2>'
                 f'<p>{text(result.message)}</p>')
    if result.step is not None:
        step = result.step
        parts.append(f'<p>{text(step.car)}：{text(step.source)} → {text(step.destination)}'
                     f'，经 {text(step.lane)}。</p>')
    if result.code == 'ready' and result.step is not None:
        if result.plan:
            rows = ''.join(f'<li>{text(step.car)} 经 {text(step.lane)} 到 {text(step.destination)}</li>'
                           for step in result.plan)
            parts.append(f'<details><summary>可行余程</summary><ol>{rows}</ol></details>')
        else:
            parts.append('<p>按此次推演，走完即达目标。</p>')
        fields = hidden(batch=batch.number, side=side, car=car, lane=result.step.lane)
        parts.append('<p>这是试走，现场须等正式原单。</p>'
                     f'<form method="post" action="/issue">{fields}'
                     '<label>自定原号 <input name="ticket" required></label>'
                     '<button>正式申请</button></form>')
    parts.append('</section>')
    parts.append('<p>' + link('/open', '返回批次', batch=batch.number) + '</p>')
    return ''.join(parts)
