"""Revisit two independent published studies on overlapping, explicitly dated windows."""
from datetime import datetime, timedelta

from .research_claude import ClaudeError, Packet, read_saved
from .research_public_packets import public_packet
from .research_reserve_funding import packet_for, read
from .research_radar_signals import Lead, LinkedResearch


def _published(db, report, topic, now):
    row = db.execute("""
        SELECT e.id,e.opened,e.payload,c.id,c.started,c.packet,c.result
        FROM radar_agent_run a JOIN radar_event e ON e.id=a.event
        JOIN claude_research_call c ON c.id=a.id AND a.started=c.started
        WHERE a.id=? AND a.published<=? AND c.state='ok'
        AND coalesce(e.reason,'') NOT IN ('invalid','revised')
    """, (report, now.isoformat())).fetchone()
    if not row:
        return
    try:
        key, stamp, raw, *call = row
        event = Lead.model_validate_json(raw)
        opened = datetime.fromisoformat(stamp)
        if (event.key() != key or event.topic != topic or not event.packet or event.packet.demo
                or event.packet.focus != topic or event.packet.evidence_issue(now) or event.linkedResearch):
            return
        _, result, _ = read_saved(call, event.packet)
        if result.agent and event.observedAt <= opened <= result.createdAt <= now:
            return event, opened
    except (ValueError, ClaudeError, RecursionError, TypeError):
        return


def context(db, links, rates, now):
    if (not links or not rates or rates.focus != "realRates" or rates.demo or rates.evidence_issue(now)):
        return
    market = _published(db, links.marketReport, "chipDivergence", now)
    bank = _published(db, links.reserveReport, "reserves", now)
    if not market or not bank:
        return
    stock, _ = market
    reserve, opened = bank
    funding = read(db, reserve, opened, now)
    if not funding:
        return
    a, b, relative = stock.packet.facts[:3]
    real = rates.facts[7]
    weekly = reserve.packet.facts[11]
    # Same endpoints for market and yields. Two overlapping Wednesdays for funding.
    if (not real.start or (a.start, a.date) != (real.start, real.date)
            or not real.start < weekly.date <= real.date or (real.date - weekly.date).days > 3
            or (weekly.start, weekly.date) != (funding.start.day, funding.end.day)
            or weekly.label != "银行准备金变化" or abs(weekly.value) < 75000
            or abs(real.value) < 5 or real.value * weekly.value >= 0 or real.value * relative.value <= 0):
        return
    spread = packet_for(funding).facts[2]
    return Packet(subject="两份原研究 · 指数涨跌与准备金同期融资利差", focus="realRates",
                  facts=[a, b, weekly, spread], demo=False)


def signal(store, batch, now):
    reports = {}
    for topic, report in batch.db.execute("""
        SELECT e.family,a.id FROM radar_event e JOIN radar_agent_run a ON a.event=e.id
        WHERE e.family IN ('reserves','chipDivergence') AND e.closed IS NULL AND e.valid_until>?
          AND a.published<=? ORDER BY e.opened DESC, a.published ASC, a.id
    """, (now.isoformat(), now.isoformat())):
        reports.setdefault(topic, report)
    if len(reports) != 2:
        return
    links = LinkedResearch(marketReport=reports["chipDivergence"], reserveReport=reports["reserves"])
    status, rates = public_packet(store, "realRates", now, batch)
    if status != "ok" or not rates:
        return
    for source in ("treasury", "tips"):
        feed = batch.get(store, source, now)[1].batch
        if not feed or feed.historicalImport or feed.historicalExtract:
            return
    evidence = context(batch.db, links, rates, now)
    if not evidence:
        return
    a, b, reserve, spread = evidence.facts
    from .research_chip_market import close
    through = close(a.date)
    if not through <= now < through + timedelta(days=5):
        return
    return Lead(
        topic="rateTransmission", family="rateTransmission", category="rates", level="priority", direction="mixed",
        observedAt=through, expiresAt=through + timedelta(days=5), linkedResearch=links,
        title="跨报告核查 · 融资成本与半导体相对表现",
        observation=(f"{a.start} 至 {a.date}，十年期实际收益率变化 {rates.facts[7].value:+g} bp，"
                     f"半导体相对纳斯达克 100 涨跌差 {a.value-b.value:+.2f} 个百分点。"
                     f"{reserve.start} 至 {reserve.date}，准备金变化 {reserve.value/100:+,.1f} 亿美元，"
                     f"SOFR 减 IORB 变化 {spread.value:+g} bp。两个窗口仅部分重叠。"),
        chain=["银行准备金", "隔夜融资利差", "长期实际利率", "半导体相对表现"],
        opportunity="若短端融资压力回落而实际利率仍高，检验半导体的相对韧性能否延续。",
        alternative="财政收支可改变准备金。行业消息和盈利预期也会影响相对表现。",
        invalidation="若利差持续走高、实际利率上行且半导体转为落后，重新评估相对韧性。",
        horizon="随后五个配对交易日", symbols=["SOXX", "QQQ", "TIP"],
        sourceName="美国财政部 · 两份公开研究交叉核查", sourceUrl=rates.facts[7].url,
        packet=rates.model_copy(update={"purpose": "radar"}))


def follow(db, batch, lead, opened, now, tape, funding):
    """Compare exact closes with effective dates. Never substitute a nearby SOFR fixing."""
    from .research_chip_market import DELAY, close, compare, shift
    from .research_chip_rates import matched
    from .research_radar_followup import FollowUp
    from .research_funding import SOFR

    if (lead.topic != "rateTransmission" or not lead.linkedResearch or not lead.packet
            or not tape or not funding or funding.state == "stale" or funding.points[-1].day >= now.date()
            or not lead.observedAt <= opened <= now <= lead.observedAt + timedelta(days=35)):
        return
    start = lead.observedAt.date()
    end = shift(start, 5)
    if (now < close(end) + DELAY or opened >= close(shift(start, 1))
            or not context(db, lead.linkedResearch, lead.packet, now) or start != lead.packet.facts[0].date):
        return
    rates = matched(batch)
    spread = {p.day: p.spreadBp for p in funding.points}
    prices = {p.day: p for p in tape.rows}
    if not {start, end} <= rates.keys() & spread.keys() & prices.keys():
        return
    # A revised baseline does not describe the original investigation.
    stock, _ = _published(db, lead.linkedResearch.marketReport, "chipDivergence", now)
    original = stock.packet.facts
    if (rates[start] != lead.packet.facts[1].value or prices[start].sox != original[30].value
            or prices[start].ndx != original[31].value):
        return
    move = compare(prices[start], prices[end], 5)
    change = round((rates[end] - rates[start]) * 100, 4)
    short = round(spread[end] - spread[start], 4)
    outcome = "mixed"
    if short * change <= 0 or not move.relativePp:
        note = "两项融资指标未同向变动或相对涨跌持平，不能判断传导。"
    elif change * move.relativePp < 0:
        outcome = "support"
        note = "长短端同向，半导体相对表现反向，符合融资成本传导假设。"
    else:
        outcome = "challenge"
        note = "长短端同向，半导体相对表现也同向，不支持融资成本传导假设。"
    yield FollowUp(kind="transmission5", through=close(end), recordedAt=now, outcome=outcome,
                   title="同一窗口 · 长短端融资与半导体相对表现",
                   text=(f"{start} 至 {end}，十年期实际收益率变化 {change:+g} bp，"
                         f"SOFR 减 IORB 从 {spread[start]:+g} 至 {spread[end]:+g} bp（{short:+g} bp）。"
                         f"费城半导体 {move.soxPct:+.2f}%，纳斯达克 100 {move.ndxPct:+.2f}%，"
                         f"相差 {move.relativePp:+.2f} 个百分点。{note}只比较方向，不能确认因果。"),
                   source="纽约联储、美联储、美国财政部与 Yahoo Finance", sourceUrl=SOFR)
