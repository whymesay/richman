"""Match TIC transaction months to Federal Reserve ETF quarters without summing the two sources."""
from calendar import monthrange
from datetime import timedelta

from . import research_etf as etf
from .research_public import PublicFact
from .research_tic import TIC_URL, valid_history

SUBJECT = "ETF 与境外投资者的股票和国债交易"
QUESTION = (
    "分别比较连续两季度的股票与国债交易变化。美联储 ETF 是季调年率，TIC 是完整三个月的交易合计。"
    "只能在各口径内比较增减方向，不能相加、比较规模或推定同一批资金轮动。"
    "主观察应同时引用两期、两个来源的股票指标 E1、E3、E11、E13。区分买入放缓与净卖出。"
    "国债覆盖范围不同，季度变化不能解释即时行情。"
)
LABELS = ("美国股票", "美国中长期国债")
WIDTH = 10


def _months(end):
    return [end.replace(month=month, day=1) for month in range(end.month - 2, end.month + 1)]


def _tic(label, start, end, value):
    return PublicFact(label=label + " · 境外净买入", source="treasury_tic", value=value, url=TIC_URL,
                      date=end, start=start, basis="完整自然季度 · 三个月合计" if start else "自然月交易 · 日期为月初",
                      unit="百万美元")


def _group(end, filed, values):
    months = _months(end)
    result = [
        PublicFact(label=etf.FIELDS[name], date=end, start=months[0], filed=filed,
                   value=values[i], unit=etf.UNIT, source=etf.SOURCE, basis=etf.BASIS, url=etf.URL)
        for i, name in enumerate(("equities", "treasuries"))
    ]
    result.extend(_tic(label, months[0], end, sum(values[i+2::2])) for i, label in enumerate(LABELS))
    result.extend(_tic(label, None, month, values[2+i*2+j])
                  for i, month in enumerate(months) for j, label in enumerate(LABELS))
    return result


def validated(facts):
    if len(facts) != WIDTH * 2:
        return False
    filed = facts[0].filed
    if not filed or filed < facts[0].date:
        return False
    for offset in (0, WIDTH):
        block = facts[offset:offset + WIDTH]
        end = block[0].date
        if end.month % 3 or end.day != monthrange(end.year, end.month)[1]:
            return False
        if offset and end + timedelta(days=1) != facts[0].start:
            return False
        if any(abs(f.value) > 1e7 for f in block[:2]) or any(
                not f.value.is_integer() or abs(f.value) >= 1e12 for f in block[4:]):
            return False
        if block != _group(end, filed, [f.value for f in block[:2] + block[4:]]):
            return False
    return True


def rotation_facts(data, history, now):
    if not etf.valid_etf(data) or not valid_history(history, now.date()):
        return []
    months = {row.month: {v.name: v.netPurchases for v in row.categories} for row in history}
    facts = []
    for offset in (0, len(etf.FIELDS)):
        end = data[offset].date
        if not all(month in months for month in _months(end)):
            return []
        series = {f.label: f.value for f in data if f.date == end}
        values = [series[etf.FIELDS[k]] for k in ("equities", "treasuries")]
        values.extend(months[day][label] for day in _months(end) for label in LABELS)
        facts.extend(_group(end, data[0].filed, values))
    return facts if validated(facts) else []


def packet_for(batch, now):
    from .research_claude import Packet
    views = [batch.get(batch.store, topic, now)[1] for topic in ("etf", "tic")]
    if any(not view.batch or view.state != "ok" or not view.fetchedAt or view.fetchedAt > now
           or view.batch.historicalImport or view.batch.historicalExtract for view in views):
        return None
    funds, cross = (v.batch for v in views)
    if not cross.flows:
        return None
    facts = rotation_facts(funds.facts, cross.flows, now)
    if not facts:
        return None
    packet = Packet(subject=SUBJECT, focus="capitalRotation", facts=facts, purpose="radar", demo=False)
    return None if packet.evidence_issue(now) else packet


def direction(facts):
    # Relative to each series' own absolute levels, so no scale conversion is required.
    signs = []
    for a, b in zip(facts[:4], facts[WIDTH:WIDTH+4]):
        change = a.value - b.value
        if not change or abs(change) < 0.05 * (abs(a.value) + abs(b.value)):
            return None
        signs.append(1 if change > 0 else -1)
    return signs[0] if signs[0] == signs[2] == -signs[1] == -signs[3] else None


def signal(packet, now):
    from .research_radar_signals import Lead, at_date
    if not packet:
        return None
    facts = packet.facts
    sign = direction(facts)
    observed = at_date(facts[0].filed)
    if not sign or not observed <= now < observed + timedelta(days=45):
        return None
    quarter = facts[0].date
    focus = "股票交易净额上升、国债下降" if sign > 0 else "股票交易净额下降、国债上升"
    shift = "增多" if sign > 0 else "减少"
    first, second = facts[0].value, facts[2].value
    qualifier = "两项股票指标仍为正，反映买入放缓。" if min(first, second) > 0 and sign < 0 else ""
    return Lead(family="capitalRotation", topic="capitalRotation", category="flows", level="priority",
                direction="mixed", observedAt=observed, expiresAt=observed + timedelta(days=45),
                title=f"{focus} · {quarter.year} 年第{quarter.month//3}季度",
                observation=(f"截至 {quarter} 的季度，ETF 公司股票净取得从 {facts[10].value:,.1f} 变为"
                             f" {first:,.1f} 十亿美元（季调年率）。境外股票净买入从 {facts[12].value:,.0f}"
                             f" 变为 {second:,.0f} 百万美元（季度合计）。{qualifier}"),
                chain=[f"两项股票交易指标环比{shift}", "国债交易向相反方向变化", "核对后续交易与利率"],
                opportunity=("若企业现金流跟上并且实际利率稳定，关注股票配置需求延续的条件。" if sign > 0 else
                             "若国债交易继续增强且实际利率下行，可跟踪长久期资产的融资成本是否缓解。"),
                alternative="ETF 与境外交易的参与者可能重叠。债券到期、组合再平衡也会改变交易，不能识别同一笔资金的去向。",
                invalidation="若下一完整季度两个来源的变化方向分化，或股票与国债不再反向，停止外推。",
                horizon="下一组完整季度披露", symbols=["SPY", "IEF"],
                sourceName="美联储 Z.1 与美国财政部 TIC · 日期为 Z.1 发布日", sourceUrl=etf.URL, packet=packet)


def follow(lead, batch, now):
    from .research_radar_followup import FollowUp
    from .research_radar_signals import at_date
    if not lead.packet or lead.packet.evidence_issue(now):
        return
    packet = packet_for(batch, now)
    if not packet:
        return
    facts = packet.facts
    if facts[WIDTH].date != lead.packet.facts[0].date or facts[0].filed <= lead.observedAt.date():
        return
    old = direction(lead.packet.facts)
    same_base = all(a.value == b.value for a, b in zip(facts[WIDTH:], lead.packet.facts[:WIDTH]))
    current = direction(facts)
    verdict = "mixed" if not same_base or not old else "support" if current == old else "challenge"
    title = {"support": "季度股债交易延续原方向", "challenge": "新一季未延续相同的股债分化",
             "mixed": "原季度基准已修订，暂停方向比较"}[verdict]
    yield FollowUp(kind="rotation", title=title, through=at_date(facts[0].filed), recordedAt=now,
                   outcome=verdict, source="美联储 Z.1 和美国财政部 TIC", sourceUrl=etf.URL,
                   text=(f"截至 {facts[0].date}，ETF 公司股票和国债净取得分别为 {facts[0].value:,.1f}、"
                         f"{facts[1].value:,.1f} 十亿美元（季调年率）。境外股票和中长期国债净买入分别为"
                         f" {facts[2].value:,.0f}、{facts[3].value:,.0f} 百万美元（季度合计）。"))


def _pace(lead, batch, now):
    """Next quarter's reported TIC months, anchored to the same three source rows."""
    if (lead.topic != "capitalRotation" or not lead.packet or lead.packet.demo
            or lead.packet.focus != "capitalRotation" or lead.packet.evidence_issue(now)
            or not direction(lead.packet.facts)):
        return
    view = batch.get(batch.store, "tic", now)[1]
    data = view.batch
    if (view.state != "ok" or not view.fetchedAt or view.fetchedAt > now or not data
            or data.historicalImport or data.historicalExtract
            or not valid_history(data.flows, view.fetchedAt.date())):
        return
    prior = lead.packet.facts
    totals = {row.month: {v.name: v.netPurchases for v in row.categories} for row in data.flows}
    for fact in prior[4:10]:
        name = fact.label.split(" · ")[0]
        if totals.get(fact.date, {}).get(name) != fact.value:
            return
    first = prior[0].date + timedelta(days=1)
    months = [first.replace(month=first.month+i) for i in range(3)]
    known = [day for day in months if day in totals]
    if not known or known != months[:len(known)]:
        return
    sums = [sum(totals[day][label] for day in known) for label in LABELS]
    if any(abs(value) >= 3e12 for value in sums):
        return
    return view.fetchedAt, known, sums


def _scenarios(prior, first, last, sums):
    rows = []
    for i, name in enumerate(LABELS):
        common = dict(source="treasury_tic", url=TIC_URL, start=first, date=last, unit="百万美元")
        rows.append(PublicFact(**common, label=name + " · 已披露净买入", value=sums[i],
                               basis="新季度已披露月份合计 · 日期为月初"))
        rows.append(PublicFact(**common, label=name + " · 剩余月份持平门槛", value=prior[2+i].value - sums[i],
                               basis="截至已披露月的试算 · 上季度净买入减已披露合计，非预测"))
    return rows


def scenario_packet(lead, batch, now):
    from .research_claude import Packet
    progress = _pace(lead, batch, now)
    if not progress or len(progress[1]) >= 3:
        return
    _, months, sums = progress
    return Packet(focus="flows", subject="TIC · 余下月份与前季持平的交易净额试算", demo=False,
                  facts=_scenarios(lead.packet.facts, months[0], months[-1], sums))


def valid_scenarios(packet, rows):
    if packet.focus != "capitalRotation" or not validated(packet.facts) or len(rows) != 4:
        return False
    start = packet.facts[0].date + timedelta(days=1)
    last = rows[0].date
    sums = [r.value for r in rows[::2]]
    return (last in (start, start.replace(month=start.month+1))
            and all(v.is_integer() and abs(v) < 3e12 for v in sums)
            and rows == _scenarios(packet.facts, start, last, sums))


def monthly(lead, batch, opened, now):
    from .research_radar_followup import FollowUp
    from .research_radar_signals import at_date
    if not (lead.observedAt <= opened <= now):
        return
    progress = _pace(lead, batch, now)
    if not progress:
        return
    retrieved, months, sums = progress
    n = len(months)
    last = months[-1]
    period = f"{months[0]:%Y-%m}" + (f" 至 {last:%Y-%m}" if n > 1 else "")
    timing = "预警时已知" if retrieved <= opened else "预警后入库"
    title = f"境外交易 · {period} · {timing}"
    if all(v < 0 for v in sums):
        title += " · 股债均为净卖出"
    elif all(v > 0 for v in sums):
        title += " · 股债均为净买入"
    text = f"新季度三个自然月中已披露 {n} 个月，美国股票净买入 {sums[0]:+,}、中长期国债 {sums[1]:+,} 百万美元。"
    if n < 3:
        gaps = [lead.packet.facts[2+i].value - x for i, x in enumerate(sums)]
        text += (f"若要分别追平上季，剩余 {3-n} 个月合计需达到 {gaps[0]:+,.0f}、{gaps[1]:+,.0f} 百万美元。"
                 "这是持平门槛，不预测后续交易。")
    text += "负数表示净卖出。仅核对 TIC，完整股债判断仍需同季 ETF 数据。"
    yield FollowUp(kind=f"rotationMonth{n}", through=at_date(last.replace(day=monthrange(last.year, last.month)[1])),
                   recordedAt=now, title=title, text=text, outcome="mixed",
                   source="美国财政部 · TIC 表一", sourceUrl=TIC_URL)
