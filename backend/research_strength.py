"""A prospective local checkpoint for an agent watching rising real yields."""
from datetime import date, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat

from .market import equity_calendar
from .models import UtcDatetime
from .research_chip_market import DELAY, IndexPair, Performance, close, compare, shift
from .research_chip_rates import matched, read as read_basis
from .research_claude import ClaudeError, read_saved
from .research_public import tips_url


class StrengthPlan(BaseModel):
    reportId: str = Field(pattern="^[a-f0-9]{32}$")
    registeredAt: UtcDatetime
    baseline: IndexPair
    real: FiniteFloat
    due: date
    final: date


class StrengthResult(BaseModel):
    move: Performance
    realBp: FiniteFloat
    state: Literal["strength", "weakness", "relative", "unconfirmed"]


def _plan(lead, basis, answer, registered):
    """Neither the choice of indicator nor the baseline may come from a later review."""
    trace = answer.agent
    if (not trace or trace.trigger != "increase" or trace.previousId or trace.recoveryOf
            or answer.createdAt > registered or basis.capturedAt > registered
            or lead.packet.facts[2].value <= 0 or lead.packet.facts[5].value >= 0):
        return
    selected = next((r for r in trace.evidence if r.ref == trace.watchRef), None)
    if not selected or selected.topic != "realRates" or selected.ref not in trace.comparison.refs:
        return
    row = selected.fact
    day = basis.end.day
    next_day = shift(day, 1)
    opening = equity_calendar(next_day.year).session_open(next_day.isoformat()).to_pydatetime()
    if (registered >= opening or row.date != day or row.value != basis.end.real or row.unit != "%"
            or row.label != "10 年期实际收益率" or row.source != "treasury_tips"
            or row.url != tips_url(day.year) or row.basis != "TIPS 实际平价收益率" or row.start or row.filed):
        return
    baseline = IndexPair(day=day, sox=lead.packet.facts[30].value, ndx=lead.packet.facts[31].value)
    return StrengthPlan(reportId=answer.id, registeredAt=registered, baseline=baseline, real=row.value,
                        due=shift(day, 2), final=basis.due)


def plan_for(db, lead, opened, now, *, register=False):
    if lead.topic != "chipDivergence":
        return
    basis = read_basis(db, lead, opened, now)
    if not basis:
        return
    key = lead.key()
    stamp = db.execute("SELECT report,registered FROM radar_strength WHERE event=?", (key,)).fetchone()
    if not stamp and not register:
        return
    try:
        registered = datetime.fromisoformat(stamp[1]) if stamp else now
        if not opened <= registered <= now:
            return
        saved = db.execute("""SELECT c.id,c.started,c.packet,c.result FROM radar_agent_run r
                              JOIN claude_research_call c ON c.id=r.id AND c.started=r.started
                              WHERE r.event=? AND c.state='ok' AND r.published<=? AND r.published>=c.started
                              ORDER BY r.started,r.rowid LIMIT 1""", (key, registered.isoformat())).fetchone()
        if not saved or (stamp and stamp[0] != saved[0]):
            return
        _, answer, _ = read_saved(saved, lead.packet)
        if opened > answer.createdAt:
            return
        plan = _plan(lead, basis, answer, registered)
        if plan and not stamp:
            db.execute("INSERT INTO radar_strength(event,report,registered) VALUES(?,?,?)",
                       (key, plan.reportId, registered.isoformat()))
        return plan
    except (ClaudeError, ValueError, IndexError, RecursionError):
        return


def outcome(plan, tape, rates, now):
    if (not tape or now < close(plan.due) + DELAY or plan.due not in rates
            or rates.get(plan.baseline.day) != plan.real):
        return
    prices = {r.day: r for r in tape.rows}
    if prices.get(plan.baseline.day) != plan.baseline or plan.due not in prices:
        return
    move = compare(plan.baseline, prices[plan.due], 2)
    real = round((rates[plan.due] - plan.real) * 100, 4)
    state = "unconfirmed"
    if real > 0:
        if move.relativePp > 0:
            state = "strength" if move.soxPct > 0 else "relative"
        elif move.relativePp < 0 and move.soxPct < 0:
            state = "weakness"
    return StrengthResult(move=move, realBp=real, state=state)


def check(db, batch, lead, opened, tape, now):
    from .research_radar_followup import FollowUp
    if now > opened + timedelta(days=40):
        return
    plan = plan_for(db, lead, opened, now, register=True)
    if not plan or not close(plan.due) + DELAY <= now < close(plan.final) + DELAY:
        return
    result = outcome(plan, tape, matched(batch), now)
    if not result:
        return
    move = result.move
    name = {"strength": "实际利率上升，半导体上涨且跑赢",
            "weakness": "实际利率上升，半导体下跌且落后",
            "relative": "实际利率上升，半导体相对领先但未上涨",
            "unconfirmed": "半导体相对强势条件未满足"}[result.state]
    yield FollowUp(kind="chipStrength2", through=close(plan.due), recordedAt=now, outcome="mixed",
                   strength=result, title="两日预检 · " + name,
                   text=(f"{move.start} 至 {move.end}，十年期实际收益率 {result.realBp:+g} bp，"
                         f"费城半导体指数 {move.soxPct:+.2f}%，纳斯达克 100 {move.ndxPct:+.2f}%，"
                         f"相差 {move.relativePp:+.2f} 个百分点。"
                         f"本机规则跟踪 Agent 所选指标，第五日 {plan.final} 另行复核。不能证明因果。"),
                   source="美国财政部与 Yahoo Finance", sourceUrl=tips_url(plan.due.year))
