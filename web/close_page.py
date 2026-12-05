from closeout.eligibility import Eligibility
from closeout.handover import CloseResult
from closeout.ledger import HandoverSheet
from web.preview_page import hidden, link, position_table, text


def _conditions(eligibility: Eligibility) -> str:
    parts = []
    if eligibility.pending:
        tickets = '、'.join(eligibility.pending)
        parts.append(f'<p>待结清原单：{text(tickets)}</p>')
    if eligibility.differences:
        rows = ''.join(f'<li>{text(item.car)} 在 {text(item.actual)}，目标是 {text(item.goal)}</li>'
                       for item in eligibility.differences)
        parts.append(f'<ul>{rows}</ul>')
    if eligibility.ready:
        parts.append('<p>目标全部实到，原单全部结清。</p>')
    return ''.join(parts)


def render_close_request(batch: int, eligibility: Eligibility) -> str:
    fields = hidden(batch=batch)
    return (f'<h1>批次 {batch} 交场</h1>{_conditions(eligibility)}'
            f'<form method="post" action="/close">{fields}<button>申请交场</button></form>'
            f'<p>{link("/open", "返回批次", batch=batch)}</p>')


def render_close_result(batch: int, result: CloseResult) -> str:
    status = f'<p role="status" data-code="{text(result.code)}">{text(result.message)}</p>'
    if result.sheet is not None:
        return status + render_handover(result.sheet)
    return status + render_close_request(batch, result.eligibility)


def render_handover(sheet: HandoverSheet) -> str:
    rows = ''.join(
        f'<tr><td>{entry.sequence}</td><td>{text(entry.ticket)}</td><td>{text(entry.car)}</td>'
        f'<td>{text(entry.lane)}</td><td>{text(entry.source)} → {text(entry.destination)}</td></tr>'
        for entry in sheet.arrivals
    )
    evidence = '<p>本批没有实走记录。</p>'
    if rows:
        evidence = ('<table><thead><tr><th>报到序号</th><th>原号</th><th>车辆</th>'
                    f'<th>通道</th><th>实走</th></tr></thead><tbody>{rows}</tbody></table>')
    clearance_html = ''
    if sheet.clearance:
        basis_rows = ''.join(
            f'<tr><td>{text(item.a_ticket)}</td><td>{text(item.b_ticket)}</td>'
            f'<td>{text(item.clear_event)}</td><td>{text(item.waive_event)}</td></tr>'
            for item in sheet.clearance
        )
        clearance_html = (
            '<h2>实际采用的提前放行依据</h2>'
            '<table data-clearance-basis><thead><tr><th>A 原单</th><th>B 原单</th>'
            '<th>实清口事件</th><th>放弃折返事件</th></tr></thead>'
            f'<tbody>{basis_rows}</tbody></table>'
            '<p>仅列条件成立并实际用于正式提前放行的依据；未用于放行的事实不入此表。</p>'
        )
    original = link('/handover', '按原号重领', number=sheet.number)
    floor = link('/publish', f'定版 {sheet.revision}', revision=sheet.revision)
    return (f'<h1>固定清单 {text(sheet.number)}</h1><p>批次 {sheet.batch} · {floor}</p>'
            f'{position_table(dict(sheet.positions), dict(sheet.goals))}'
            f'<h2>实走出处</h2>{evidence}{clearance_html}<p>{original}</p>')
