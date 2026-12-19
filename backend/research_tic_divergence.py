"""Quarterly TIC official vs all other investors. Geography overlaps these groups."""
from calendar import monthrange
from datetime import timedelta

from .research_public import PublicFact
from .research_tic import TIC_URL, valid_history


SUBJECT = "境外官方机构与其余投资者的美国股票及中长期国债净交易"
QUESTION = ("解释权益交易方向分歧，比较相邻两季。只看交易净额，不能把估值变化或持仓规模当成交易。"
            "其余为境外合计减官方，不能称为特定投资者。不得推断同一批资金转仓。"
            "主观察仅引用 E1、E2、E3、E7、E8、E9，分别为本季和上季美国股票的合计、官方与其余。")
ASSETS = ("美国股票", "美国中长期国债")
GROUPS = ("境外合计", "境外官方机构", "其余境外投资者（差额）")


def _numbers(row):
    official = next((s for s in row.segments if s.code == "99990"), None)
    if not official:
        return
    result = []
    for i in (4, 1):
        whole = row.categories[i]
        part = official.categories[i]
        if (part.holdings > whole.holdings or any(abs(v) >= 10**12 for v in (
                whole.netPurchases, part.netPurchases))):
            return
        result.extend([whole.netPurchases, part.netPurchases])
    return result


def _facts(start, end, values, *, residual=True):
    basis = "完整自然季度 · 三个月净买入合计" if start else "月度净买入 · 日期为月初"
    output = []
    for i, asset in enumerate(ASSETS):
        total, official = values[2*i:2*i+2]
        numbers = (total, official, total - official) if residual else (total, official)
        for group, value in zip(GROUPS, numbers):
            output.append(PublicFact(label=asset + " · " + group, value=value, unit="百万美元", date=end,
                                     start=start, url=TIC_URL, source="treasury_tic", basis=basis))
    return output


def _matrix(first, monthly):
    output, raw = [], []
    month = first
    for offset in (0, 3):
        start = month
        for values in monthly[offset:offset+3]:
            raw.extend(_facts(None, month, values, residual=False))
            month = (month + timedelta(days=32)).replace(day=1)
        sums = [sum(v) for v in zip(*monthly[offset:offset+3], strict=True)]
        output = _facts(start, month - timedelta(days=1), sums) + output
    return output + raw


def valid(facts):
    if len(facts) != 36:
        return False
    first = facts[12].date
    if (first.day != 1 or first.month not in (1, 4, 7, 10) or not 2023 <= first.year <= 9998
            or any(not float(f.value).is_integer() or abs(f.value) >= 10**12 for f in facts[12:])):
        return False
    return _matrix(first, [[f.value for f in facts[i:i+4]] for i in range(12, 36, 4)]) == facts


def _rows(batch, now):
    view = batch.get(batch.store, "tic", now)[1]
    data = view.batch
    if (view.state == "ok" and data and not data.historicalImport and not data.historicalExtract
            and view.fetchedAt and view.fetchedAt <= now and data.flows
            and valid_history(data.flows, view.fetchedAt.date())
            and (now.date() - data.flows[0].month).days <= 120):
        return data.flows
    return []


def snapshot(batch, now):
    from .research_claude import Packet
    facts = []
    for row in _rows(batch, now):
        if not (values := _numbers(row)):
            break
        facts.extend(_facts(None, row.month, values))
    if facts:
        return Packet(subject="TIC · 月度境外官方机构与其余投资者净买入", focus="flows", facts=facts, demo=False)


def validate_month(rows):
    if len(rows) != 6 or rows[0].date.day != 1:
        return False
    values = [rows[i].value for i in (0, 1, 3, 4)]
    return (all(float(v).is_integer() and abs(v) < 10**12 for v in values)
            and rows == _facts(None, rows[0].date, values))


def _qualifies(facts):
    # Screen for a sign change outside the official sector masked by a persistent aggregate sign.
    total, official, other, _, _, _, old_total, _, old_other = [f.value for f in facts[:9]]
    return (min(abs(total), abs(other)) >= 10_000 and total * official > 0 > total * other
            and old_total * total > 0 and old_other * other < 0)


def build(facts, now):
    from .research_claude import Packet
    from .research_radar_signals import Lead, at_date

    if not valid(facts) or not _qualifies(facts):
        return
    end = facts[0].date
    observed = at_date(end)
    if not observed <= now < observed + timedelta(days=120):
        return
    packet = Packet(subject=SUBJECT, focus="ticDivergence", facts=facts, purpose="radar", demo=False)
    if packet.evidence_issue(now):
        return
    total, official, other = (x.value for x in facts[:3])
    side = "境外整体净买入，扣除官方机构后净卖出" if total > 0 else "境外整体净卖出，扣除官方机构后净买入"
    return Lead(
        family="ticDivergence", topic="ticDivergence", category="flows", level="priority", direction="mixed",
        title=f"美股 · {side}", observedAt=observed, expiresAt=observed + timedelta(days=120),
        observation=(f"截至 {end} 的完整季度，境外美股净买入 {total/100:+,.2f} 亿美元。"
                     f"官方机构 {official/100:+,.2f} 亿美元，差额 {other/100:+,.2f} 亿美元，差额较上季变号。"),
        chain=["季度净交易总额方向不变", "扣除官方机构后的方向反转", "核对后续月度交易能否持续"],
        opportunity="若其余境外投资者转为持续净买入，跟踪美股需求是否扩展到更多部门。",
        alternative="托管地、估值和交易是不同口径。不能从合计变化推断同一批资金从股票转入国债。",
        invalidation="下个完整季度若合计与差额同向或任一为零，停止外推本季的部门分歧。",
        horizon="下一完整季度的三个月交易", symbols=[], sourceName="美国财政部 · TIC", sourceUrl=TIC_URL, packet=packet)


def detect(batch, now):
    rows = _rows(batch, now)
    if not rows:
        return
    offset = rows[0].month.month % 3
    selected = rows[offset:offset+6]
    inputs = [_numbers(row) for row in reversed(selected)]
    if len(inputs) == 6 and all(inputs):
        return build(_matrix(selected[-1].month, inputs), now)


def screen(db, batch, now, leads, ends):
    """A same-quarter revision may invalidate the finding but must not buy a new run."""
    rows = _rows(batch, now)
    if not rows:
        return
    offset = rows[0].month.month % 3
    if len(rows) < offset + 6 or not all(_numbers(row) for row in rows[offset:offset+6]):
        return
    last = rows[offset].month
    day = last.replace(day=monthrange(last.year, last.month)[1])
    from .research_radar_signals import at_date
    seen = db.execute("SELECT id FROM radar_event WHERE family='ticDivergence' AND observed=? LIMIT 1",
                      (at_date(day).isoformat(),)).fetchone()
    signal = detect(batch, now)
    if seen and (not signal or seen[0] != signal.key()):
        if now.date() < day + timedelta(days=120):
            ends["ticDivergence"] = "revised"
    elif signal:
        leads.append(signal)


def follow(lead, batch, opened, now):
    from .research_radar_followup import FollowUp
    from .research_radar_signals import at_date

    if not lead.packet or build(lead.packet.facts, opened) != lead:
        return
    base = lead.packet.facts
    start = base[0].date + timedelta(days=1)
    months = {r.month: _numbers(r) for r in _rows(batch, now)}
    # Do not roll to an easier later quarter, or treat revisions as forward observations.
    for i in range(12, 36, 4):
        if months.get(base[i].date) != [f.value for f in base[i:i+4]]:
            return
    keys = [start.replace(month=start.month+j) for j in range(3)]
    values = [months.get(k) for k in keys]
    if not all(values):
        return
    end = keys[-1].replace(day=monthrange(keys[-1].year, keys[-1].month)[1])
    if opened.date() >= end or at_date(end) > now:
        return
    total, official, debt, public_debt = [sum(v) for v in zip(*values, strict=True)]
    other = total - official
    persistent = base[0].value * total > 0 and base[2].value * other > 0
    return FollowUp(kind="ticDivergence", through=at_date(end), recordedAt=now,
                    outcome="support" if persistent else "mixed" if not total or not other else "challenge",
                    title="境外美股净交易 · 部门分歧是否延续",
                    text=(f"{start} 至 {end}，境外合计 {total/100:+,.2f} 亿美元，官方机构 {official/100:+,.2f} 亿美元，"
                          f"其余差额 {other/100:+,.2f} 亿美元。同期其余境外投资者的中长期国债净买入"
                          f" {(debt-public_debt)/100:+,.2f} 亿美元。仅核对两个季度的净交易方向。"),
                    source="美国财政部 · TIC", sourceUrl=TIC_URL)
