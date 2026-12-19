"""Recheck the Agent's collection hypothesis against an adjacent Micron quarter."""
from datetime import date, datetime

from pydantic import BaseModel, Field

from .models import UtcDatetime
from .research_capex import quarter
from .research_claude import ClaudeError, Packet, read_saved
from .research_micron import CashColumn, release_period
from .research_micron_timing import read
from .research_public import balance_facts
from .research_radar_balance import Inputs, conversion


class CollectionPlan(BaseModel):
    reportId: str = Field(pattern=r"^[a-f0-9]{32}$")
    registeredAt: UtcDatetime
    end: date
    sales: int
    receivables: int
    cashAfterSpend: int
    columns: tuple[CashColumn, CashColumn] = Field(exclude=True)


def _after_spend(facts, end, operating):
    spending = [f.value for f in facts if f.date == end and f.label == "购置固定资产支出"
                and f.source == "micron_ir" and f.unit == "USD" and "单季" in f.basis and "非 GAAP" not in f.basis]
    if len(spending) != 1 or spending[0] < 0 or not float(spending[0]).is_integer():
        raise ValueError("missing_cash_spend")
    return int(operating) - int(spending[0])


def plan_for(db, lead, opened, now):
    """Only a published, dated report with an explicit expected decline can start this test."""
    if lead.topic != "MU" or not lead.packet or lead.packet.demo or lead.direction != "opportunity":
        return
    row = db.execute("""SELECT c.id,c.started,c.packet,c.result,r.published,b.payload,d.original,d.as_of
        FROM radar_agent_delivery d JOIN radar_agent_run r ON d.report=r.id
        JOIN claude_research_call c ON c.id=r.id AND c.started=r.started
        JOIN radar_balance b ON b.event=r.event AND b.symbol='MU'
        WHERE r.event=? AND c.state='ok' AND d.topic='muCash' AND r.published<=?
        ORDER BY r.published LIMIT 1""", (lead.key(), now.isoformat())).fetchone()
    if not row:
        return
    try:
        _, answer, _ = read_saved(row[:4], lead.packet)
        trace = answer.agent
        stamp = datetime.fromisoformat(row[4])
        timing = read(db, lead, opened, now)
        if (not timing or not timing.cash or not trace or trace.recoveredTopic != "muCash"
                or not opened <= timing.cash.checkedAt <= answer.createdAt <= stamp <= now
                or not trace.opportunity or trace.opportunity.expected != "decrease"
                or trace.previousId != row[6] or timing.end.isoformat() != row[7]):
            return
        watch = trace.evidence[int(trace.watchRef[1:]) - 1]
        original = Inputs.model_validate_json(row[5])
        if (watch.fact != original.facts[1] or watch.topic != "MU.balance"
                or [s.cashColumn for s in trace.steps if s.cashColumn] != [timing.cash.columns[0]]):
            return
        return CollectionPlan(reportId=answer.id, registeredAt=stamp, end=timing.end,
                              sales=quarter("MU", lead.packet.facts)[1][0].value, receivables=watch.fact.value,
                              cashAfterSpend=_after_spend(lead.packet.facts, timing.end, timing.cash.columns[0].operatingCash),
                              columns=timing.cash.columns)
    except (ClaudeError, ValueError, RecursionError, TypeError):
        return


def follow(plan, batch, fetched, now):
    """Use YTD differences only when both comparative columns reconcile with BOTH quarters."""
    from .research_radar_followup import FollowUp
    from .research_radar_signals import at_date

    if (not plan or not batch or batch.historicalImport or batch.historicalExtract or not batch.micronHalf
            or not batch.micronPrior or not fetched or not plan.registeredAt < fetched <= now):
        return
    first, previous = plan.columns
    prior = batch.micronPrior
    if (prior.end, prior.sales, prior.income, prior.operatingCash) != (
            plan.end, plan.sales, first.income, first.operatingCash):
        return
    try:
        balances = balance_facts(batch)
        check = conversion("MU", batch.facts, balances)
        if not check or Packet(focus="quality", subject="XNAS:MU", demo=False, facts=batch.facts).evidence_issue(now):
            return
        values = check[1]
        sales, income, cash = values[:3]
        published, nominal, index = release_period(sales.url)
        if (index != 1 or published != sales.filed or not plan.registeredAt.date() < published <= fetched.date()
                or abs((sales.date - nominal).days) > 10 or sales.date >= published
                or (balances[12].date == first.end and balances[13].value != plan.receivables)):
            return
        for q1, half, offset in zip((first, previous), batch.micronHalf, (0, 3), strict=True):
            if (not 77 <= (half.end - q1.end).days <= 105 or half.end != values[offset].date
                    or half.income - q1.income != values[offset+1].value
                    or half.operatingCash - q1.operatingCash != values[offset+2].value):
                return
        ytd = batch.micronHalf[0]
        adjustment = ytd.receivables - first.receivables
        noncurrent = ytd.noncurrent - first.noncurrent
        gap = cash.value - income.value - noncurrent
        receivables = balances[1].value
        revenue_delta = sales.value - plan.sales
        ar_delta = receivables - plan.receivables
        spare = _after_spend(batch.facts, sales.date, cash.value)
    except (ValueError, TypeError, RecursionError):
        return
    meets = revenue_delta >= 0 and ar_delta < 0 and adjustment > 0 and gap >= 0
    weak = ar_delta >= 0 and adjustment <= 0 and gap < 0
    return FollowUp(
        kind="muCollection", outcome="support" if meets else "challenge" if weak else "mixed",
        through=at_date(published), recordedAt=now, title="美光 · 下季回款及现金覆盖核查",
        source="美光 · 第二财季公告", sourceUrl=sales.url,
        text=(f"{plan.end} 至 {sales.date}，单季营收变化 {revenue_delta/1e8:+,.2f} 亿美元，"
              f"应收余额变化 {ar_delta/1e8:+,.2f} 亿美元。半年累计减首季后，"
              f"应收调整 {adjustment/1e8:+,.2f} 亿美元，其他非流动负债调整 {noncurrent/1e8:+,.2f} 亿美元。"
              f"仅扣除后者，单季经营现金流减净利润 {gap/1e8:+,.2f} 亿美元。"
              f"经营现金流扣除购置固定资产支出后从 {plan.cashAfterSpend/1e8:,.2f} 变为 {spare/1e8:,.2f} 亿美元。"
              "差额按两期公告计算，不能单独确认客户付款加快。"))
