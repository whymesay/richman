"""Reopen a prior TFF alert when both groups move against the initial leveraged change."""
from datetime import datetime, timedelta

from .research_cftc import CONTRACTS, CFTC_SOURCE, FuturesSeries, PositionPoint, adjacent_reports

SUBJECT = "期货净仓变化的后续反证"
QUESTION = (
    "只比较同一品种相邻两段持仓变化。先区分部分抵消、全部抵消和超过原变化，不能把变化方向等同于净多空方向。"
    "两段天数可能不同，不比较每日速度，不推断现货买卖、开平仓、现金流、价格或动机。"
    "主观察同时引用此前与最新杠杆净仓变化 E14、E7 和最新资管净仓变化 E4。"
    "品种用股指、国债或比特币代称，正文不写数字或合约代码。"
)


def _facts(code, points):
    from .research_public import _position_facts
    def pair(rows):
        return _position_facts([FuturesSeries(contractCode=code, name=CONTRACTS[code][1], observations=rows)])
    return pair(points[-2:]) + pair(points[:2])


def valid(facts):
    if len(facts) != 14:
        return False
    code = facts[0].source.removeprefix("cftc:")
    if code not in CONTRACTS or not facts[13].start:
        return False
    before, initial, after = facts[13].start, facts[7].date, facts[0].date
    if not adjacent_reports(before, initial) or not adjacent_reports(initial, after):
        return False
    if any(not f.value.is_integer() or abs(f.value) >= 10**10 for f in facts if f.unit == "张"):
        return False
    points = []
    for offset in (7, 0):
        oi, mgr, lev = (facts[offset + i].value for i in (0, 1, 4))
        if oi <= 0 or max(abs(mgr), abs(lev)) > oi:
            return False
        points.append(PositionPoint(date=facts[offset].date, openInterest=int(oi), managers=int(mgr), leveraged=int(lev)))
    # Only the two net levels are inferred at the oldest date. Its OI is not emitted.
    prior = points[0].model_copy(update=dict(date=before, managers=int(points[0].managers - facts[10].value),
                                             leveraged=int(points[0].leveraged - facts[13].value)))
    first, latest = facts[13].value, facts[6].value
    return (abs(first) >= .025 * points[0].openInterest and first * latest < 0
            and 5 * abs(latest) >= abs(first) and latest * facts[3].value > 0
            and _facts(code, [prior, *points]) == facts)


def detect(db, batch, now):
    from .research_claude import Packet
    from .research_radar_signals import Lead, at_date, position_driver
    from .research_radar_positions import PositionReview

    view = batch.get(batch.store, "cftc", now)[1]
    data = view.batch
    if (not data or view.state != "ok" or not view.fetchedAt or view.fetchedAt > now
            or data.historicalImport or data.historicalExtract or not data.positions):
        return
    for key, raw, opened in db.execute("""
            SELECT id,payload,opened FROM radar_event WHERE family='positions'
            AND opened<=? AND opened>=? AND coalesce(reason,'') IN ('','threshold','expired','superseded','escalated')
            ORDER BY opened DESC LIMIT 8""", (now.isoformat(), (now - timedelta(days=21)).isoformat())):
        try:
            original = Lead.model_validate_json(raw)
            if (original.key() != key or original.topic != "positions" or not original.packet
                    or original.packet.demo or original.packet.focus != "positions"
                    or original.packet.evidence_issue(now) or datetime.fromisoformat(opened) >= view.fetchedAt):
                continue
            driver = position_driver(original.packet.facts)
            if not driver:
                continue
            code = driver[2].source.removeprefix("cftc:")
            series = next((s for s in data.positions if s.contractCode == code), None)
            if code not in CONTRACTS or not series or len(series.observations) < 3:
                continue
            a, b, c = series.observations[-3:]
            stamp = at_date(c.date)
            if not (stamp <= view.fetchedAt <= now < stamp + timedelta(days=10)):
                continue
            review = PositionReview(capturedAt=view.fetchedAt, contractCode=code, before=a, initial=b, subsequent=c)
            frozen = db.execute("SELECT payload FROM radar_position_review WHERE event=?", (key,)).fetchone()
            if frozen and PositionReview.model_validate_json(frozen[0]).model_copy(
                    update={"capturedAt": view.fetchedAt}) != review:
                continue
            if not review.matches(original) or b.date != original.observedAt.date():
                continue
            packet = Packet(focus="positionTurn", subject=SUBJECT, facts=_facts(code, [a, b, c]), demo=False, purpose="radar")
            if packet.evidence_issue(now):
                continue
        except (ValueError, RecursionError):
            continue
        initial, change = b.leveraged - a.leveraged, c.leveraged - b.leveraged
        suffix = ("部分抵消" if abs(change) < abs(initial) else
                  "恰好抵消" if abs(change) == abs(initial) else "超过原变化")
        name = CONTRACTS[code][1]
        return Lead(topic="positions", family="positions", category="flows", level="priority", direction="mixed",
                    observedAt=stamp, expiresAt=stamp + timedelta(days=10),
                    title=f"{name} 杠杆净仓反向变化 · {suffix}",
                    observation=(f"{a.date} 至 {b.date}，杠杆资金净仓变化 {initial:+,} 张。"
                                 f"{b.date} 至 {c.date} 变化 {change:+,} 张，资管机构净仓同期变化"
                                 f" {c.managers-b.managers:+,} 张。相对最早一期，杠杆净仓仍相差 {c.leveraged-a.leveraged:+,} 张。"),
                    chain=["前期净仓明显变化", "杠杆净仓变化反向，资管同向跟随", "核对下一期多空两侧"],
                    opportunity="若反向调整延续，复核前期趋势是否减弱，并对照现货与利率变化。",
                    alternative="套保和跨期调整也会改变净仓。两段间隔可能不同，不能推断资金流向或价格。",
                    invalidation="若下一期杠杆净仓变化再次反向，撤销本次调整延续的假设。",
                    horizon="下一期同一合约的 CFTC 持仓", symbols={"13874A": ["SPY"], "043602": ["IEF"],
                    "133741": ["BTC"]}[code], sourceName="CFTC · TFF 仅期货", sourceUrl=CFTC_SOURCE, packet=packet)


def linked(db, event, now):
    """Only link an exact frozen predecessor and its observed reversal."""
    from .research_radar_api import EpisodeStep
    from .research_radar_followup import followups
    from .research_radar_positions import PositionReview
    from .research_radar_signals import Lead
    origin = event.lead
    if not origin.packet or origin.packet.focus not in ("positions", "positionTurn"):
        return
    previous = origin.packet.focus == "positionTurn"
    for key, opened, raw in db.execute("""
            SELECT id,opened,payload FROM radar_event WHERE family='positions'
            AND id!=? AND opened<=? AND opened BETWEEN ? AND ?
            AND coalesce(reason,'') NOT IN ('invalid','revised') ORDER BY opened LIMIT 20""",
            (event.id, now.isoformat(), (event.openedAt - timedelta(days=21)).isoformat(),
             (event.openedAt + timedelta(days=21)).isoformat())):
        try:
            other = Lead.model_validate_json(raw)
            at = datetime.fromisoformat(opened)
            if (key != other.key() or not other.packet or other.topic != "positions"
                    or other.observedAt > at or (at < event.openedAt) != previous):
                continue
            first, second = (other, origin) if previous else (origin, other)
            if first.packet.focus != "positions" or second.packet.focus != "positionTurn":
                continue
            frozen = db.execute("SELECT payload FROM radar_position_review WHERE event=?", (first.key(),)).fetchone()
            if not frozen:
                continue
            view = PositionReview.model_validate_json(frozen[0])
            if (view.capturedAt > now or not view.matches(first)
                    or _facts(view.contractCode, [view.before, view.initial, view.subsequent]) != second.packet.facts):
                continue
            checks = [c.title for c in followups(db, key) if c.recordedAt <= now]
            return EpisodeStep(id=key, level=other.level, openedAt=at, observedAt=other.observedAt,
                               observation=other.observation, checks=checks)
        except (ValueError, RecursionError):
            continue
