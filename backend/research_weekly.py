"""Weekly close synthesis. Build only from verified public observations, never from model prose."""
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from .market import equity_calendar
from .research_cftc import adjacent_reports, CFTC_SOURCE
from .research_chip_market import DELAY, NDX, SOX, IndexPair, close, compare, last_session, shift
from .research_public import PublicFact

TOPIC = "weekReview"
SUBJECT = "收盘周报 · 半导体、银行准备金与股指期货"
QUESTION = (
    "合读板块相对表现、银行准备金及股指期货净仓。主观察引用 E1 至 E6，指出分歧或共同变化。"
    "区分各自的时间窗口，准备金不代表买股资金，净仓不是现金流，期货不是半导体持仓。"
    "提出下周能检验的条件与替代解释，全文定性，用中文简称，不写数字、指数代码或点位。"
)
BANK = "https://fred.stlouisfed.org/series/WRBWFRBL"


class StudyLink(BaseModel):
    topic: Literal["chipDivergence", "positions", "reserves"]
    verdict: Literal["supports", "challenges", "unresolved"]
    report: str = Field(pattern=r"^[a-f0-9]{32}$")


def next_open(day):
    following = shift(day, 1)
    return equity_calendar(following.year).session_open(following.isoformat()).to_pydatetime()


def week(day):
    return day.isocalendar()[:2]


def _fact(label, value, unit, end, source, url, basis, start=None):
    return PublicFact(label=label, value=value, unit=unit, date=end, source=source,
                      url=url, basis=basis, start=start)


def facts(first, last, bank_day, balances, prior, latest, managers, leveraged):
    """Six comparisons followed by all ten raw operands in a fixed order."""
    start, end = first.day, last.day
    if (not start < end or week(end) != week(bank_day) or week(end) != week(latest)
            or bank_day > end or latest > end or bank_day.weekday() != 2
            or not adjacent_reports(prior, latest) or week(shift(end, 1)) == week(end)
            or not week(start) < week(end) == week(shift(start, 1))
            or not all(v == int(v) and 0 < v <= 100_000_000 for v in balances)
            or not all(v == int(v) and abs(v) <= 100_000_000 for v in (*managers, *leveraged))):
        raise ValueError("weekly_dates_or_values")
    intervals = next(i for i in range(1, 6) if shift(start, i) == end)
    market = compare(first, last, intervals)
    basis = "上周最后收盘至本周最后收盘 · 价格指数"
    previous = bank_day - timedelta(days=7)
    rows = [
        _fact("费城半导体指数涨跌幅", market.soxPct, "%", end, "SOX", SOX, basis, start),
        _fact("纳斯达克 100 涨跌幅", market.ndxPct, "%", end, "NDX", NDX, basis, start),
        _fact("半导体相对涨跌差", market.relativePp, "个百分点", end, "SOX-NDX", SOX, basis, start),
        _fact("银行准备金变化", balances[1] - balances[0], "百万美元", bank_day, "fred:WRBWFRBL",
              BANK, "H.4.1 · 1 周变化 · 周三余额 · 未季调", previous),
    ]
    counts = [("资管机构", managers), ("杠杆资金", leveraged)]
    for group, values in counts:
        rows.append(_fact("标普 500 E-mini · " + group + "净持仓变化", values[1] - values[0], "张",
                          latest, "cftc:13874A", CFTC_SOURCE, "TFF 仅期货 · 相对上期", prior))
    for pair in (first, last):
        rows.extend([_fact("费城半导体指数", pair.sox, "点", pair.day, "SOX", SOX, "收盘价"),
                     _fact("纳斯达克 100", pair.ndx, "点", pair.day, "NDX", NDX, "收盘价")])
    for day, value in zip((previous, bank_day), balances, strict=True):
        rows.append(_fact("银行准备金", value, "百万美元", day, "fred:WRBWFRBL", BANK, "H.4.1 · 周三余额 · 未季调"))
    for group, values in counts:
        for day, value in zip((prior, latest), values, strict=True):
            rows.append(_fact("标普 500 E-mini · " + group + "净持仓", value, "张", day, "cftc:13874A",
                              CFTC_SOURCE, "TFF 仅期货 · 多头减空头"))
    return rows


def valid(rows):
    if len(rows) != 16:
        return False
    try:
        first, last = [IndexPair(day=rows[i].date, sox=rows[i].value, ndx=rows[i+1].value) for i in (6, 8)]
        levels = [(rows[i].value, rows[i+1].value) for i in (10, 12, 14)]
        return rows == facts(first, last, rows[11].date, levels[0], rows[12].date, rows[13].date, *levels[1:])
    except (ValueError, TypeError, OverflowError, StopIteration):
        return False


def _packet(batch, now, end):
    from .research_claude import Packet
    from .research_public_packets import public_packet
    from .research_radar_feeds import read_document
    from .research_radar_calendar import cot_publication

    db = batch.db
    stamp = db.execute("SELECT fetched FROM radar_source WHERE source='chips' AND state IN ('ok','unchanged')").fetchone()
    doc = read_document(db, "chips", now)
    if not doc or not doc.tape or doc.tape.rows[-1].day != end or not stamp or not stamp[0]:
        return
    if not close(end) + DELAY <= datetime.fromisoformat(stamp[0]) <= now:
        return
    for key in ("h41", "cftc"):
        feed = batch.get(batch.store, key, now)[1]
        if (feed.state != "ok" or not feed.fetchedAt or feed.fetchedAt > now or not feed.batch
                or feed.batch.historicalImport or feed.batch.historicalExtract):
            return
    bank, positions = [public_packet(batch.store, topic, now, batch) for topic in ("reserves", "positions")]
    if any(state != "ok" or not p or p.demo or p.evidence_issue(now) for state, p in (bank, positions)):
        return
    balances = sorted((r for r in bank[1].facts if r.label == "银行准备金"), key=lambda r: r.date)
    contracts = batch.get(batch.store, "cftc", now)[1].batch.positions
    series, = [s for s in contracts if s.contractCode == "13874A"]
    prior, latest = series.observations[-2:]
    slot = cot_publication(latest.date)
    if (not slot or batch.get(batch.store, "cftc", now)[1].fetchedAt < slot
            or batch.get(batch.store, "h41", now)[1].fetchedAt.date() <= balances[-1].date):
        return
    first = next(r for r in reversed(doc.tape.rows) if week(r.day) != week(end))
    rows = facts(first, doc.tape.rows[-1], balances[-1].date, (balances[-2].value, balances[-1].value),
                 prior.date, latest.date, (prior.managers, latest.managers), (prior.leveraged, latest.leveraged))
    if (not all(f in bank[1].facts for f in (rows[3], rows[10], rows[11]))
            or not all(f in positions[1].facts for f in (rows[4], rows[5], rows[13], rows[15]))):
        return
    return Packet(subject=SUBJECT, focus=TOPIC, purpose="radar", demo=False, facts=rows)


def _matches(topic, original, weekly):
    rows = weekly.facts
    if original.focus == "reserves" and topic == "reserves":
        return all(rows[i] in original.facts for i in (3, 10, 11))
    if original.focus in ("positions", "positionTurn") and topic == "positions":
        return all(rows[i] in original.facts for i in (4, 5, 13, 15))
    if original.focus == topic == "chipDivergence":
        return all(any((f.label, f.value, f.date, f.url) == (r.label, r.value, r.date, r.url)
                       for f in original.facts) for r in rows[8:10])
    return False


def _sources(db, packet, now, required=None):
    from .research_agent_queue import _rows, _unpack
    from .research_claude import ClaudeError
    by_topic = {}
    # Pending initial issues stay tied to the same current, published studies.
    for row in _rows(db, now, current=True):
        if required and row[1] not in required:
            continue
        try:
            lead, result, _ = _unpack(row)
            if (lead.topic not in ("chipDivergence", "reserves", "positions")
                    or not result or not result.agent or result.createdAt > now
                    or not _matches(lead.topic, lead.packet, packet)):
                continue
            by_topic[lead.topic] = StudyLink(topic=lead.topic, report=result.id, verdict=result.agent.verdict)
        except (ValueError, ClaudeError, TypeError, RecursionError, IndexError):
            continue
    return sorted(by_topic.values(), key=lambda link: link.topic)


def consistent(lead, opened):
    links, packet = lead.weeklyReports, lead.packet
    if (not links or not packet or lead.topic != TOPIC or lead.family != TOPIC
            or packet.focus != TOPIC or packet.demo or packet.evidence_issue(opened)
            or packet.purpose != "radar" or len({x.report for x in links}) != len(links)
            or [x.topic for x in links] != sorted({x.topic for x in links})):
        return False
    day = packet.facts[0].date
    return lead.observedAt == close(day) and lead.expiresAt == next_open(day) and opened < lead.expiresAt


def signal(batch, now):
    from .research_radar_signals import Lead
    db = batch.db
    end = last_session(now)
    if week(shift(end, 1)) == week(end) or now >= next_open(end):
        return
    # A revision or a later third study must not create a second notification or a second debit.
    existing = db.execute("""SELECT id,opened,payload,call_id,closed FROM radar_event
        WHERE family=? AND observed=?""", (TOPIC, close(end).isoformat())).fetchone()
    if existing and (existing[3] or existing[4]):
        return
    try:
        packet = _packet(batch, now, end)
        if not packet or packet.evidence_issue(now):
            return
        if existing:
            lead = Lead.model_validate_json(existing[2])
            if (lead.key() == existing[0] and consistent(lead, datetime.fromisoformat(existing[1]))
                    and lead.packet == packet and lead.weeklyReports == _sources(
                        db, packet, now, {x.report for x in lead.weeklyReports})):
                return lead
            return
        links = _sources(db, packet, now)
        if len(links) < 2:
            return
        _, _, relative, bank, managed, leveraged = packet.facts[:6]
        return Lead(
            family=TOPIC, topic=TOPIC, category="market", level="priority", direction="mixed",
            observedAt=close(end), expiresAt=next_open(end), weeklyReports=links, packet=packet,
            title="收盘周报 · 半导体相对表现与资金面能否相互印证？",
            observation=(f"{relative.start} 至 {end}，费城半导体相对纳斯达克 100 的涨跌差为 "
                         f"{relative.value:+.2f} 个百分点。截至 {bank.date}，银行准备金一周变化 "
                         f"{bank.value/100:+,.2f} 亿美元。{managed.start} 至 {managed.date}，标普股指期货"
                         f"资管机构、杠杆资金净仓分别变化 {managed.value:+,.0f} 张和 {leveraged.value:+,.0f} 张。"),
            chain=["银行准备金变化", "核对实际融资压力", "对照股指期货净仓", "检查半导体相对表现"],
            opportunity="若资金成本回落且半导体持续跑赢，进一步核查供应商回款和订单能否支持相对强势。",
            alternative="财税收支影响准备金，机构也会用股指期货对冲。不同窗口的变化不能直接认定为资金流向。",
            invalidation="若下一周半导体相对表现转弱或融资压力上升，重新评估资金条件改善的假设。",
            horizon="下周收盘和新一期融资数据", symbols=["SOXX", "QQQ", "SPY"],
            sourceName="Yahoo Finance · 美联储 H.4.1 · CFTC", sourceUrl=SOX)
    except (ValueError, OverflowError, TypeError, StopIteration, IndexError, RecursionError):
        return


def watch_context(db, lead, catalog, now):
    """Only disclose a topic and label if a freshly verified tool can reproduce the prior observation."""
    from .research_agent import newest
    from .research_claude import ClaudeError, read_saved
    result = []
    for link in lead.weeklyReports or []:
        row = db.execute("""SELECT e.payload,e.id,c.id,c.started,c.packet,c.result FROM radar_agent_run r
            JOIN radar_event e ON e.id=r.event JOIN claude_research_call c ON c.id=r.id AND c.started=r.started
            WHERE r.id=? AND r.published<=? AND c.state='ok'""", (link.report, now.isoformat())).fetchone()
        if not row:
            return None
        try:
            from .research_radar_signals import Lead
            original = Lead.model_validate_json(row[0])
            packet, answer, _ = read_saved(row[2:], original.packet)
            trace = answer.agent
            if (original.key() != row[1] or original.topic != link.topic or packet.evidence_issue(answer.createdAt)
                    or not trace or trace.verdict != link.verdict or answer.createdAt > now or packet.demo
                    or not _matches(link.topic, packet, lead.packet)):
                return None
            watched = trace.evidence[int(trace.watchRef[1:]) - 1]
            other = catalog.get(watched.topic)
            if other and watched.fact in newest(other):
                result.append({"source": {"chipDivergence": "E3", "reserves": "E4", "positions": "E6"}[link.topic],
                               "topic": watched.topic, "label": watched.fact.label})
        except (ClaudeError, ValueError, IndexError, TypeError, RecursionError):
            return None
    return result


def next_window(day):
    first = last = shift(day, 1)
    for intervals in range(5):
        following = shift(last, 1)
        if week(following) != week(first):
            return first, last, intervals
        last = following
    raise ValueError("invalid_exchange_week")


def follow(lead, opened, now, tape, funding):
    from .research_funding import SOFR
    from .research_radar_followup import FollowUp
    if (not tape or not funding or funding.state == "stale" or not consistent(lead, opened)
            or now - lead.observedAt > timedelta(days=21)):
        return
    first, last, intervals = next_window(lead.observedAt.date())
    if (not intervals or now < close(last) + DELAY or funding.points[-1].day >= now.date()
            or tape.rows[-1].day > last_session(now)):
        return
    prices = {p.day: p for p in tape.rows}
    rates = {p.day: p.spreadBp for p in funding.points}
    if not {first, last} <= prices.keys() & rates.keys():
        return
    change = rates[last] - rates[first]
    move = compare(prices[first], prices[last], intervals)
    if change < 0 and move.relativePp > 0:
        outcome, note = "support", "融资利差收窄，半导体跑赢，两项条件均符合。"
    elif change > 0 or move.relativePp < 0:
        outcome, note = "challenge", "融资利差走阔或半导体跑输，出现反证。"
    else:
        outcome, note = "mixed", "至少一项持平，未确认两项条件。"
    yield FollowUp(
        kind="weekFunding", through=close(last), recordedAt=now, outcome=outcome,
        title="收盘周报复核 · 下周首尾交易日对照",
        text=(f"{first} 至 {last}，按相同生效日对照，SOFR 减 IORB 从 {rates[first]:+g} 到 "
              f"{rates[last]:+g} bp。费城半导体 {move.soxPct:+.2f}%，纳斯达克 100 {move.ndxPct:+.2f}%，"
              f"相差 {move.relativePp:+.2f} 个百分点。{note}仅核对预设条件，不能证明因果或交易收益。"),
        source="纽约联储、美联储与 Yahoo Finance", sourceUrl=SOFR)
