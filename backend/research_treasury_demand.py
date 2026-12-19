"""Freeze the public monthly series when the Agent selects Treasury purchases.

The foreign investor and ETF populations can overlap. Compare signs and
persistence, never sum transactions across the two reporting systems.
"""
from calendar import monthrange
from datetime import date, datetime, timedelta

from pydantic import BaseModel, Field, StrictInt

from .models import UtcDatetime
from .research_claude import ClaudeError, read_saved
from .research_etf import debt_mix
from .research_public import _flow_facts
from .research_tic import TIC_URL, valid_history


class TreasuryPlan(BaseModel):
    reportId: str = Field(pattern=r"^[a-f0-9]{32}$")
    registeredAt: UtcDatetime
    first: date
    nextMonth: date
    quarterEnd: date
    monthly: tuple[StrictInt, StrictInt, StrictInt]
    etfAnnualRate: float


def _history(batch, now):
    view = batch.get(batch.store, "tic", now)[1]
    feed = view.batch
    if (feed and view.state == "ok" and view.fetchedAt and view.fetchedAt <= now and not feed.historicalImport
            and not feed.historicalExtract and feed.flows and len(feed.flows) >= 3
            and valid_history(feed.flows, view.fetchedAt.date())):
        return feed.flows


def _plan(lead, answer, registered, values):
    trace = answer.agent
    if (not trace or trace.previousId or trace.recoveryOf or trace.trigger != "increase"
            or not trace.opportunity or trace.opportunity.expected != "increase"
            or not {"E3", "E11"} <= set(trace.comparison.refs)):
        return
    mix = debt_mix(lead.packet.facts)
    if not mix or not mix.reversal or mix.treasuryChange <= 0 or lead.packet.facts[2].value <= 0:
        return
    first = mix.current + timedelta(days=1)
    cited = [entry for entry in trace.evidence if entry.topic == "flows" and entry.ref in trace.comparison.refs]
    selected = next((e.fact for e in cited if e.ref == trace.watchRef), None)
    if (not selected or selected.date != first or selected.value >= 0 or selected.source != "treasury_tic"
            or selected.label != "美国中长期国债 · 境外净买入" or selected.start or selected.url != TIC_URL
            or selected.unit != "百万美元" or selected.basis != "当月交易额，负值为净卖出"):
        return
    start = ((first - timedelta(days=1)).replace(day=1) - timedelta(days=1)).replace(day=1)
    rolling = selected.model_copy(update={"start": start, "value": sum(values),
                                         "label": "美国中长期国债 · 近三月境外净买入", "basis": "三个连续自然月净买入合计"})
    if values[-1] != selected.value or not any(e.fact == rolling for e in cited):
        return
    end = first.replace(month=first.month+2, day=monthrange(first.year, first.month+2)[1])
    return TreasuryPlan(reportId=answer.id, registeredAt=registered, first=first, monthly=values,
                        etfAnnualRate=lead.packet.facts[2].value, nextMonth=first.replace(month=first.month+1),
                        quarterEnd=end)


def plan_for(db, lead, opened, now, *, batch=None):
    if lead.topic != "etf" or not lead.packet or lead.packet.focus != "etf":
        return
    key = lead.key()
    try:
        stamp = db.execute("SELECT report,registered,oldest,middle,latest FROM radar_treasury_test WHERE event=?",
                           (key,)).fetchone()
        if not stamp and batch is None:
            return
        registered = datetime.fromisoformat(stamp[1]) if stamp else now
        if not opened <= registered <= now:
            return
        saved = db.execute("""SELECT c.id,c.started,c.packet,c.result FROM radar_agent_run r
                              JOIN claude_research_call c ON c.id=r.id AND c.started=r.started
                              WHERE r.event=? AND c.state='ok' AND r.published<=? AND r.published>=c.started
                              AND r.parent IS NULL AND r.started>=?""",
                           (key, registered.isoformat(), opened.isoformat())).fetchone()
        if not saved or (stamp and stamp[0] != saved[0]):
            return
        _, answer, _ = read_saved(saved, lead.packet)
        if stamp:
            return _plan(lead, answer, registered, stamp[2:])
        # No backfill after the next observation has entered the archive.
        rows = _history(batch, now)
        if not rows or not answer.agent or rows[0].month != lead.packet.facts[0].date + timedelta(days=1):
            return
        facts = _flow_facts(rows)
        if any(e.fact not in facts for e in answer.agent.evidence if e.topic == "flows"):
            return
        values = tuple(r.categories[1].netPurchases for r in reversed(rows[:3]))
        if plan := _plan(lead, answer, registered, values):
            db.execute("INSERT INTO radar_treasury_test VALUES(?,?,?,?,?,?)",
                       (key, answer.id, registered.isoformat(), *values))
            return plan
    except (ValueError, TypeError, RecursionError, ClaudeError):
        return


def follow(batch, plan, now, recorded=None):
    from .research_radar_followup import FollowUp
    from .research_radar_signals import at_date
    from .research_rotation import packet_for

    rows = _history(batch, now)
    if not rows or now <= plan.registeredAt:
        return
    amounts = {r.month: r.categories[1].netPurchases for r in rows}
    month = plan.first
    for expected in reversed(plan.monthly):
        if amounts.get(month) != expected:
            return
        month = (month - timedelta(days=1)).replace(day=1)
    value = amounts.get(plan.nextMonth)
    if value is None or (recorded and recorded.netPurchases != value):
        return
    label = ("转为净买入" if value > 0 else "净额为零" if value == 0 else
             "净卖出收窄，仍未转正" if value > plan.monthly[-1] else "仍为净卖出")
    rolling = value + sum(plan.monthly[1:])
    yield FollowUp(kind="treasuryMonth", through=at_date(plan.quarterEnd.replace(day=1) - timedelta(days=1)),
                   recordedAt=now, title="境外中长期国债 · " + label,
                   text=(f"{plan.nextMonth:%Y-%m} 月度净买入由 {plan.monthly[-1]:,} 变为 {value:,} 百万美元。"
                         f"近三个月合计 {rolling:,} 百万美元。仅复核单月方向，尚需核对完整季度。"),
                   outcome="support" if value > 0 else "challenge" if value < 0 else "mixed",
                   source="美国财政部 · TIC", sourceUrl=TIC_URL, netPurchases=value)
    packet = packet_for(batch, now)
    if not packet:
        return
    facts = packet.facts
    if (facts[1].date != plan.quarterEnd or facts[11].date != plan.first - timedelta(days=1)
            or facts[11].value != plan.etfAnnualRate or facts[5].value != plan.monthly[-1]
            or facts[7].value != value):
        return
    net = int(facts[3].value)
    rate = facts[1].value
    good = net > 0 and rate >= plan.etfAnnualRate
    yield FollowUp(kind="treasuryQuarter", through=at_date(plan.quarterEnd), recordedAt=now,
                   title="国债需求 · 完整季度" + ("两项条件均满足" if good else "未同时满足两项条件"),
                   text=(f"境外中长期国债季度净买入 {net:,} 百万美元。ETF 国债净取得季调年率"
                         f"由 {plan.etfAnnualRate:,.1f} 变为 {rate:,.1f} 十亿美元。"
                         "两组投资者可能重叠。需求变化不能证明政府再融资成本下降。"),
                   outcome="support" if good else "challenge" if net < 0 and rate < plan.etfAnnualRate else "mixed",
                   source="美联储 Z.1 与美国财政部 TIC", sourceUrl=facts[1].url)
