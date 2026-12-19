"""An observable CPI direction change, with a prospective rates check and a monthly retest."""
from datetime import timedelta

from .research_months import distance, inflation_window, verified_months
from .research_real_rates import paired_history


def _observations(view, now):
    if not view.batch or view.state != "ok" or not view.fetchedAt or view.fetchedAt > now:
        return
    data = view.batch
    if data.historicalImport or data.historicalExtract:
        return
    return verified_months(data.months, data.facts, view.fetchedAt.date())


def _values(packet):
    if not packet or packet.demo or packet.focus != "inflation" or len(packet.facts) != 8:
        return
    facts = packet.facts
    month = facts[0].date
    for i, fact in enumerate(facts):
        lag = (0, 1, 3, 12)[i % 4]
        if fact.date != month or month.day != 1 or fact.source != ("fred:CPIAUCSL" if i < 4 else "fred:UNRATE"):
            return
        if lag == 0:
            if fact.start:
                return
        elif not fact.start or fact.start.day != 1 or distance(month, fact.start) != lag:
            return
    return month, facts[1].value, facts[2].value, facts[5].value


def signal(view, packet, now):
    """A full latest-month pair only. Never splice the first release of one series into the other."""
    from .research_radar_signals import Lead, at_date
    rows = _observations(view, now)
    values = _values(packet)
    if (not rows or not values or packet.facts != view.batch.facts or packet.evidence_issue(now)
            or rows[-1].month != values[0] or not 1 <= distance(now.date(), values[0]) <= 2):
        return
    month, current, quarter, jobs = values
    if current * quarter >= 0:
        return
    falling = current < 0
    end = (month + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    # Date of the last reference month, not a fabricated release date.
    return Lead(
        topic="inflation", family="inflation", category="rates", direction="mixed", level="priority",
        observedAt=at_date(end), expiresAt=at_date(end) + timedelta(days=62),
        title="美国物价 · 单月回落，三个月累计仍升" if falling else "美国物价 · 单月反弹，三个月累计仍降",
        observation=(f"{month:%Y-%m} 季调 CPI 环比 {current:+.3f}%，三个月累计 {quarter:+.3f}%。"
                     f"同月失业率 {packet.facts[4].value:g}%，环比 {jobs:+.2f} 个百分点。"
                     "使用当前版本。观察月末与发布日期不同。"),
        chain=["物价动能改变", "核对就业是否同步降温" if falling else "核对就业是否同步改善", "观察债市通胀补偿"],
        opportunity=("若物价压力持续缓和、就业稳定且长端名义利率下降，融资成本敏感的企业可能受益。"
                     if falling else "若物价压力回升且就业稳定，跟踪具备定价能力的企业能否抵消成本上行。"),
        alternative="短期能源价格波动、季调和数据修订都可能改变单月方向。通胀补偿也受风险与流动性溢价影响。",
        invalidation="若次月物价方向反转，撤销延续假设。若市场通胀补偿反向，单独质疑利率传导。",
        horizon="发现后五个配对间隔及下一完整观察月", symbols=["TIP", "IEF", "QQQ"],
        sourceName="FRED · 季调 CPI 与失业率", sourceUrl=packet.facts[0].url,
        packet=packet.model_copy(update={"purpose": "radar"}))


def follow_month(lead, view, opened, now):
    from .research_radar_followup import FollowUp, at_date
    values = _values(lead.packet)
    rows = _observations(view, now)
    if not rows or not values or view.fetchedAt <= opened:
        return
    month, prior, _, _ = values
    pair = [r for r in rows if distance(r.month, month) in (0, 1)]
    if len(pair) != 2 or any(r.cpi is None or r.unemployment is None for r in pair):
        return
    a, b = pair
    # Compute both changes within the same newly received vintage.
    revised = a.cpi != lead.packet.facts[0].value or a.unemployment != lead.packet.facts[4].value
    change = round(100 * (b.cpi / a.cpi - 1), 4)
    jobs = round(b.unemployment - a.unemployment, 4)
    result = "support" if prior * change > 0 else "challenge" if prior * change < 0 else "mixed"
    return FollowUp(kind="macroMonth", through=at_date(b.month), recordedAt=now,
                    title="次月 CPI 是否保持单月方向", outcome=result, source=lead.sourceName,
                    sourceUrl=lead.sourceUrl,
                    text=(f"{b.month:%Y-%m} 季调 CPI 环比 {change:+.3f}%，失业率变化 {jobs:+.2f} 个百分点。"
                          "仅验证物价方向，失业率另列。"
                          + ("前月水平已修订，本次环比完全使用新版本，原预警保持不变。" if revised else "")))


def follow_quarter(lead, view, opened, now):
    """Test the medium-term price/jobs combination independently of the one-month move."""
    from .research_radar_followup import FollowUp, at_date
    values = _values(lead.packet)
    rows = _observations(view, now)
    if not values or not rows or view.fetchedAt <= opened:
        return
    window = inflation_window(lead.packet.facts, rows)
    if not window or window.status != "complete":
        return
    base, end = window.observations[0], window.observations[-1]
    prices = round(100 * (end.cpi / base.cpi - 1), 4)
    jobs = round(end.unemployment - base.unemployment, 4)
    sign = values[2]
    outcome = "mixed"
    if prices * sign < 0 and jobs * sign > 0:
        outcome = "challenge"
    elif prices * sign > 0 and jobs * sign < 0:
        outcome = "support"
    return FollowUp(kind="macroQuarter", through=at_date(end.month), recordedAt=now,
                    title="三个月物价与就业组合核查", outcome=outcome, source=lead.sourceName,
                    sourceUrl=lead.sourceUrl,
                    text=(f"{base.month:%Y-%m} 至 {end.month:%Y-%m} 季调 CPI 累计 {prices:+.3f}%，"
                          f"失业率变化 {jobs:+.2f} 个百分点。原三个月物价方向为"
                          + ("上升" if sign > 0 else "下降") + "。仅核对组合，不能推定利率政策。"
                          + ("基期有修订，起止值来自同一新版。" if base != window.baseline else "")))


def follow_market(lead, nominal, real, opened, now):
    from .research_radar_followup import FollowUp, at_date
    values = _values(lead.packet)
    if not values or not all(v.batch and v.state == "ok" and v.fetchedAt and opened < v.fetchedAt <= now
                             for v in (nominal, real)):
        return
    pairs = paired_history(nominal.batch.rates or [], real.batch.tips or [])
    future = [p for p in pairs if opened.date() < p.sessionDate <= min(nominal.fetchedAt, real.fetchedAt).date()]
    if (len(future) < 6 or not any(p.sessionDate <= opened.date() for p in pairs)
            or not all(p.connected for p in future[:6])):
        return
    a, b = future[0], future[5]
    move = round(100 * (b.compensationPct - a.compensationPct), 4)
    cost = round(100 * (b.realPct - a.realPct), 4)
    direction = move * values[1]
    return FollowUp(kind="macroRates", through=at_date(b.sessionDate), recordedAt=now,
                    title="发现后通胀补偿方向核对", source="美国财政部 · 名义与实际利率", sourceUrl=None,
                    outcome="support" if direction > 0 else "challenge" if direction < 0 else "mixed",
                    text=(f"{a.sessionDate} 至 {b.sessionDate} 的五个配对间隔，十年期通胀补偿代理变化 {move:+.1f} bp，"
                          f"实际利率变化 {cost:+.1f} bp。只检验发现后的方向，不能归因于某次发布。"))


def first_print(view, now):
    """A local-only heads-up while reference months differ. Never mix or fill the missing series."""
    from .research_radar_signals import Lead, at_date

    rows = _observations(view, now)
    if not rows or len(rows) < 2 or not 1 <= distance(now.date(), rows[-1].month) <= 2:
        return
    a, b = rows[-2:]
    if (a.cpi is None or a.unemployment is None or (b.cpi is None) == (b.unemployment is None)):
        return
    jobs = b.cpi is None
    change = round(b.unemployment - a.unemployment if jobs else 100 * (b.cpi / a.cpi - 1), 4)
    if not change:
        return
    observed = "失业率" if jobs else "季调 CPI"
    waiting = "季调 CPI" if jobs else "失业率"
    source = "fred:UNRATE" if jobs else "fred:CPIAUCSL"
    fact = next((f for f in view.batch.facts if f.date == b.month and f.start == a.month and f.source == source), None)
    if not fact or fact.value != change:
        return
    through = at_date((b.month + timedelta(days=32)).replace(day=1) - timedelta(days=1))
    return Lead(
        topic="macroFirst", family="macroFirst", category="rates", direction="mixed", level="watch",
        observedAt=through, expiresAt=through + timedelta(days=45),
        title=f"{observed}已更新，等待同月{waiting}",
        observation=f"{b.month:%Y-%m} {observed}环比 {change:+.3f} {fact.unit}。{waiting}仅到 {a.month:%Y-%m}。",
        chain=[observed + "先更新", "等待同月" + waiting, "核对实际利率和通胀补偿"],
        opportunity="若物价压力回落且就业保持稳定，再观察融资环境是否改善。",
        alternative="两组统计的发布时间不同，提前到达的一项无法验证另一项的方向。",
        invalidation="补齐同月数据后结束单项观察，重新核对物价和就业的组合。",
        horizon="同月数据补齐时", symbols=["TIP", "IEF", "QQQ"], sourceName="FRED · " + observed,
        sourceUrl=fact.url)
