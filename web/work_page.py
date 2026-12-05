from dispatch.arrival import ArrivalResult
from dispatch.issuance import IssueDecision
from dispatch.register import IssuedMove
from web.preview_page import hidden, link, text


_OUTCOMES = {'pending': '已领待结清', 'arrived': '已到位', 'released': '已放弃'}


def render_issue_result(decision: IssueDecision, batch: int, side: str, car: str) -> str:
    if decision.ticket is not None:
        return render_ticket(decision.ticket, side)
    retry = link('/preview', '回到试走选择', batch=batch, side=side, car=car)
    return (f'<h1>未发正式原单</h1><p role="status" data-code="{text(decision.code)}">'
            f'{text(decision.message)}</p><p>{retry}</p>')


def render_ticket(ticket: IssuedMove, side: str) -> str:
    step = ticket.step
    executable = ticket.outcome == 'pending'
    label = _OUTCOMES[ticket.outcome]
    parts = [f'<h1>正式原单 {text(ticket.number)}</h1>',
             f'<article data-ticket="{text(ticket.number)}" '
             f'data-outcome="{text(ticket.outcome)}" data-executable="{str(executable).lower()}">',
             f'<p role="status">{label}</p>',
             f'<p>{text(step.car)} 从 {text(step.source)} 经 {text(step.lane)} '
             f'到 {text(step.destination)}。</p>']
    if executable:
        parts.append('<p>现场可按此原单执行。若交回，须先确认此后不会执行。</p>')
        for outcome, button in (('arrived', '报告已到位'), ('released', '确认放弃并交回')):
            fields = hidden(ticket=ticket.number, batch=ticket.batch, side=side, outcome=outcome)
            parts.append(f'<form method="post" action="/arrive">{fields}'
                         f'<button>{button}</button></form>')
    else:
        parts.append(f'<p>本次结清位置 {text(ticket.settled_bay)}。</p>')
        if ticket.arrival_seq is not None:
            parts.append(f'<p>实走序号 {ticket.arrival_seq}。</p>')
    parts.append('</article><p>' + link('/lookup', '刷新此原单', batch=ticket.batch,
                                         ticket=ticket.number, side=side) + ' · '
                 + link('/preview', '试走下一步', batch=ticket.batch, side=side, car=step.car)
                 + ' · ' + link('/open', '返回批次', batch=ticket.batch) + '</p>')
    return ''.join(parts)


def render_arrival_result(result: ArrivalResult, side: str, batch: int | None) -> str:
    status = f'<p role="status" data-code="{text(result.code)}">{text(result.message)}</p>'
    if result.ticket is not None:
        return status + render_ticket(result.ticket, side)
    back = link('/open', '返回批次', batch=batch) if batch is not None else link('/', '返回首页')
    return f'<h1>报到未受理</h1>{status}<p>{back}</p>'
