"""现场工作台网页：A 途中办理回执/案件页与 B 过口查回页。"""
from web.preview_page import hidden, link, text


def render_field_home() -> str:
    a_form = (
        '<form method="get" action="/clearance">'
        '<label>批号 <input name="batch" type="number" min="1" required></label>'
        '<label>A 原号 <input name="ticket" required placeholder="如 a1"></label>'
        '<button>进入 A 办理</button></form>'
    )
    b_form = (
        '<form method="get" action="/passage">'
        '<label>批号 <input name="batch" type="number" min="1" required></label>'
        '<label>B 申请原号 <input name="ticket" required placeholder="如 b1"></label>'
        '<button>查回 B 过口</button></form>'
    )
    return (
        '<h1>现场清口工作台</h1>'
        '<p>两端各自持久保存；馆台停机时，仍可按 A 原号记途中事实、按 B 原号查回提前放行指令。</p>'
        f'<section><h2>A  途中清口与折返决定</h2>{a_form}'
        '<p>用批号与 A 的正式原号进入后，可报送车尾实清口、办理折返或放弃折返；'
        '折返与放弃折返互斥，原决定按事件原号可查回。</p></section>'
        f'<section><h2>B  过口原单查回</h2>{b_form}'
        '<p>等待与待核都不给出执行指示；只有查到已放行原单才显示原号与原工步。</p></section>'
    )


def render_clearance_entry() -> str:
    form = (
        '<form method="get" action="/clearance">'
        '<label>批号 <input name="batch" type="number" min="1" required></label>'
        '<label>A 原号 <input name="ticket" required></label>'
        '<label>事件原号（可选） <input name="event" placeholder="按号读回执"></label>'
        '<button>查看现场事实</button></form>'
    )
    return f'<h1>A 途中办理</h1>{form}<p>{link("/", "返回现场首页")}</p>'


def render_passage_entry() -> str:
    form = (
        '<form method="get" action="/passage">'
        '<label>批号 <input name="batch" type="number" min="1" required></label>'
        '<label>B 申请原号 <input name="ticket" required></label>'
        '<button>查回过口结果</button></form>'
    )
    return f'<h1>B 过口查回</h1>{form}<p>{link("/", "返回现场首页")}</p>'


_STATE_LABELS = {
    'waiting': '等待现场条件',
    'turn': '折返已先办理',
    'waived': '已放弃折返（待实清口核对）',
    'ready': '同单实清口且已放弃折返',
}

_ACTION_LABELS = {'clear': '车尾实清口', 'turn': '办理折返', 'waive': '放弃折返'}


def render_clearance_case(view: dict) -> str:
    batch = view['batch']
    ticket = view['a_ticket']
    state = view['state']
    parts = [
        f'<h1>现场清口 · 批次 {text(batch)} · A 原单 {text(ticket)}</h1>',
        f'<p role="status" data-state="{text(state)}">{text(_STATE_LABELS.get(state, state))}'
        f'（A 单馆台结局：{text(view["a_outcome"])}）</p>',
    ]

    fact_rows = ''.join(
        f'<tr><th scope="row">{text(_ACTION_LABELS[action])}</th>'
        f'<td>{text(view["facts"][action]["event"]) if view["facts"][action] else "—"}</td></tr>'
        for action in ('clear', 'turn', 'waive')
    )
    parts.append(f'<table><thead><tr><th>现场事实/决定</th><th>事件原号</th></tr></thead>'
                 f'<tbody>{fact_rows}</tbody></table>')

    if view['events']:
        rows = ''.join(
            f'<tr><td>{text(item.get("event", ""))}</td><td>{text(item.get("action", ""))}</td>'
            f'<td>{text(item.get("ticket", ""))}</td></tr>'
            for item in view['events']
        )
        parts.append('<h2>已受理事件回执</h2>'
                     '<table><thead><tr><th>事件原号</th><th>动作</th><th>A 原号</th></tr></thead>'
                     f'<tbody>{rows}</tbody></table>')

    if view['actions']:
        options = ''.join(
            f'<option value="{text(action)}">{text(_ACTION_LABELS[action])}（{text(action)}）</option>'
            for action in view['actions']
        )
        fields = hidden(batch=batch, ticket=ticket)
        parts.append(
            '<section><h2>报送新的现场动作</h2>'
            '<p>事件原号由现场指定并与动作绑定；同一原号同参重投只返回原回执。'
            '折返与放弃折返两项互斥。</p>'
            f'<form method="post" action="/clearance">{fields}'
            '<label>现场事件原号 <input name="event" required placeholder="如 c2 / t1 / w1"></label>'
            f'<label>动作 <select name="action">{options}</select></label>'
            '<button>受理报送</button></form></section>'
        )
    else:
        parts.append('<p>该 A 首单已结清或全部决定已作出，不再受理新的途中操作；'
                     '历史回执仍可按事件原号查回。</p>')

    parts.append('<p>' + link('/clearance', '刷新本页', batch=batch, ticket=ticket)
                 + ' · ' + link('/', '返回现场首页') + '</p>')
    return ''.join(parts)


def render_clearance_receipt(record) -> str:
    receipt = record.receipt or {}
    created = getattr(record, 'created', False)
    status_text = '首次受理（201）' if created else '同参重投，返回已受理回执（200）'
    rows = ''.join(
        f'<tr><th scope="row">{text(key)}</th><td>{text(value)}</td></tr>'
        for key, value in (
            ('batch', receipt.get('batch', '')),
            ('ticket', receipt.get('ticket', '')),
            ('event', receipt.get('event', '')),
            ('action', receipt.get('action', '')),
        )
    )
    return (
        '<h1>现场事件受理回执</h1>'
        f'<p role="status" data-code="{text(record.code)}" data-event="{text(receipt.get("event", ""))}" '
        f'data-action="{text(receipt.get("action", ""))}">{text(record.message)}'
        f' {text(status_text)}</p>'
        f'<table><tbody>{rows}</tbody></table>'
        '<p>' + link('/clearance', '查回该 A 办理页',
                     batch=receipt.get('batch', ''), ticket=receipt.get('ticket', ''))
        + ' · ' + link('/', '返回现场首页') + '</p>'
    )


def render_passage_pending() -> str:
    return (
        '<h1>B 过口查回 · 待核</h1>'
        '<section data-passage="pending_check">'
        '<p role="status" data-state="pending_check">尚未核明该 B 申请原号的提前放行结果。'
        '待核没有执行资格，本页不提供原工步或执行指示。</p></section>'
        '<p>' + link('/', '返回现场首页重新查询') + '</p>'
    )


def render_passage_granted(grant: dict) -> str:
    ticket = grant['ticket']
    step = ticket['step']
    outcome = ticket.get('outcome', 'pending')
    basis = grant.get('clearance') or ticket.get('clearance') or {}
    if outcome != 'pending':
        label = {'arrived': '已到位', 'released': '已交回'}.get(outcome, outcome)
        bay = ticket.get('settled_bay') or ''
        seq = ticket.get('arrival_seq')
        detail = f'结清车位 {text(bay)}。' if bay else ''
        if seq is not None:
            detail += f' 实走序号 {text(seq)}。'
        # 已结清的提前原单可原样查回，网页只显示其结局。
        return (
            f'<h1>提前放行原单 {text(ticket["number"])} · 已结清</h1>'
            f'<section data-passage="granted" data-ticket="{text(ticket["number"])}" '
            f'data-outcome="{text(outcome)}">'
            f'<p role="status" data-state="granted">{text(label)}。{detail}</p></section>'
            '<p>' + link('/', '返回现场首页') + '</p>'
        )
    rows = ''.join(
        f'<tr><th scope="row">{text(key)}</th><td>{text(value)}</td></tr>'
        for key, value in (
            ('A 原单', basis.get('a_ticket', '')),
            ('B 原单', basis.get('b_ticket', ticket['number'])),
            ('实清口事件', basis.get('clear_event', '')),
            ('放弃折返事件', basis.get('waive_event', '')),
        )
    )
    return (
        f'<h1>提前放行原单 {text(ticket["number"])}</h1>'
        f'<section data-passage="granted" data-ticket="{text(ticket["number"])}" '
        'data-executable="true">'
        '<p role="status" data-state="granted">已放行：现场可按以下原工步执行 B 车。</p>'
        f'<p>{text(step["car"])} 从 {text(step["source"])} 经 {text(step["lane"])} '
        f'到 {text(step["destination"])}。</p>'
        f'<table><thead><tr><th>实际采用的提前放行依据</th><th>原号/事件</th></tr></thead>'
        f'<tbody>{rows}</tbody></table>'
        '<p>提前放行不结清 A 单，也不改变馆台确认车位与实走序号；B 实际到位后仍由馆台报到。</p>'
        '</section><p>' + link('/', '返回现场首页') + '</p>'
    )
