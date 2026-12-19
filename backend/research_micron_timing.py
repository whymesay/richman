"""Quarter-on-quarter cash conversion from one verified Micron release only."""
from datetime import date, datetime
from hashlib import sha256

from pydantic import BaseModel, Field, FiniteFloat

from .models import UtcDatetime
from .research_capex import quarter
from .research_micron import CashColumn, PriorQuarter, release_period
from .research_public import PublicFact, balance_facts, micron_report, snapshot_feed
from .research_radar_balance import Inputs, _project


class CashDetail(BaseModel):
    checkedAt: UtcDatetime
    columns: tuple[CashColumn, CashColumn]
    balanceChange: int


class MicronTiming(BaseModel):
    capturedAt: UtcDatetime
    base: date
    end: date
    salesGrowthPct: FiniteFloat
    receivablesGrowthPct: FiniteFloat
    spreadPp: FiniteFloat
    priorGapPp: FiniteFloat
    gapPp: FiniteFloat
    priorMarginPct: FiniteFloat
    marginPct: FiniteFloat
    url: str
    cash: CashDetail | None = None


class Document(BaseModel):
    stamp: UtcDatetime
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    prior: PriorQuarter
    cash: CashDetail | None = None


def reparse(db, body, now):
    """Upgrade an existing feed cache only if the original bytes and all primary fields match."""
    view = snapshot_feed(db, "micron_ir", now)
    old = view.batch
    if (view.state != "ok" or not old or not old.facts or not view.fetchedAt or (old.micronPrior and old.micronCash)
            or old.historicalImport or old.historicalExtract or sha256(body).hexdigest() != old.fingerprint):
        return False
    url = old.facts[0].url
    if not url:
        return False
    parsed = micron_report(body, url, view.fetchedAt.date())
    if (not parsed.micronPrior or parsed.facts != old.facts or parsed.balance != old.balance
            or parsed.shares != old.shares or (old.micronCash and old.micronCash != parsed.micronCash)
            or (old.micronPrior and (old.micronPrior != parsed.micronPrior or not parsed.micronCash))):
        return False
    # Preserve the exact feed vintage and all unrelated keys, including fields from newer builds.
    patch = parsed.model_dump_json(include={"micronPrior", "micronCash"}, exclude_none=True)
    cursor = db.execute("""UPDATE public_research_feed SET data=json_patch(data, ?)
        WHERE source_key='micron_ir' AND state='ok' AND json_extract(data,'$.fingerprint')=?
        AND (json_extract(data,'$.micronPrior') IS NULL OR json_extract(data,'$.micronCash') IS NULL)""",
        (patch, old.fingerprint))
    return cursor.rowcount == 1


def _project_timing(lead, opened, now, data, balance):
    check = _project(lead, "MU", balance)
    prior = data.prior
    if (not check or not check.adjacent or prior.end != check.base or check.priorReceivables <= 0
            or check.receivables < 0 or not opened <= check.capturedAt <= data.stamp <= now
            or not check.url or lead.packet.evidence_issue(opened)):
        return
    published, nominal, _ = release_period(check.url)
    if published != check.filed or abs((check.end - nominal).days) > 10:
        return
    details = data.cash
    figures = quarter("MU", lead.packet.facts)[1]
    if details:
        if (not data.stamp <= details.checkedAt <= now or details.balanceChange != check.receivables - check.priorReceivables
                or release_period(check.url)[2] != 0):
            return
        for column, offset in zip(details.columns, (0, 3), strict=True):
            _, profit, flow = figures[offset:offset+3]
            if (column.end, column.income, column.operatingCash) != (profit.date, profit.value, flow.value):
                return
    sales, income, cash = (f.value for f in figures[:3])
    sales_pct = 100 * (sales / prior.sales - 1)
    ar_pct = 100 * (check.receivables / check.priorReceivables - 1)
    return MicronTiming(
        capturedAt=data.stamp, cash=details, base=check.base, end=check.end, url=check.url,
        salesGrowthPct=round(sales_pct, 4), receivablesGrowthPct=round(ar_pct, 4),
        spreadPp=round(ar_pct - sales_pct, 4), priorMarginPct=round(100 * prior.income / prior.sales, 4),
        marginPct=round(100 * income / sales, 4), gapPp=round(100 * (cash - income) / sales, 4),
        priorGapPp=round(100 * (prior.operatingCash - prior.income) / prior.sales, 4))


def capture(db, batch, now, leads):
    for lead in leads:
        if lead.topic not in ("MU", "capexCycle") or not lead.packet or lead.packet.demo:
            continue
        row = db.execute("""SELECT e.opened,b.payload,t.payload FROM radar_balance b JOIN radar_event e ON e.id=b.event
           LEFT JOIN radar_micron_timing t ON t.event=b.event
           WHERE b.event=? AND b.symbol='MU' AND (t.payload IS NULL OR
           CASE WHEN json_valid(t.payload) THEN json_extract(t.payload,'$.cash') IS NULL ELSE 0 END)""", (lead.key(),)).fetchone()
        if not row:
            continue
        view = batch.get(batch.store, "micron_ir", now)[1]
        current = view.batch
        if (view.state != "ok" or not current or not view.fetchedAt or view.fetchedAt > now
                or current.historicalImport or current.historicalExtract or not current.micronPrior):
            continue
        try:
            balance = Inputs.model_validate_json(row[1])
            if (balance.facts != balance_facts(current)
                    or quarter("MU", current.facts) != quarter("MU", lead.packet.facts)):
                continue
            doc = Document(stamp=now, digest=current.fingerprint, prior=current.micronPrior)
            if row[2]:
                if not current.micronCash:
                    continue
                saved = Document.model_validate_json(row[2])
                if saved.digest != doc.digest or saved.prior != doc.prior or saved.cash:
                    continue
                doc = saved
            if current.micronCash and (check := _project(lead, "MU", balance)):
                doc.cash = CashDetail(checkedAt=now, columns=current.micronCash,
                                      balanceChange=check.receivables - check.priorReceivables)
            if _project_timing(lead, datetime.fromisoformat(row[0]), now, doc, balance):
                if row[2]:
                    db.execute("UPDATE radar_micron_timing SET payload=? WHERE event=? AND payload=?",
                               (doc.model_dump_json(), lead.key(), row[2]))
                else:
                    db.execute("INSERT OR IGNORE INTO radar_micron_timing VALUES(?,?)", (lead.key(), doc.model_dump_json()))
        except (ValueError, TypeError, RecursionError):
            continue


def read(db, lead, opened, now):
    if lead.topic not in ("MU", "capexCycle") or not lead.packet or lead.packet.demo:
        return
    row = db.execute("""SELECT t.payload,b.payload FROM radar_micron_timing t JOIN radar_balance b
                        ON t.event=b.event AND b.symbol='MU' WHERE t.event=?""", (lead.key(),)).fetchone()
    if row:
        try:
            return _project_timing(lead, opened, now, Document.model_validate_json(row[0]),
                                   Inputs.model_validate_json(row[1]))
        except (ValueError, TypeError, RecursionError):
            return


def supplement(db, batch, lead, reported, now):
    """Reopen a one-shot investment study on a newly verified collection divergence."""
    if lead.topic != "capexCycle" or not reported or not lead.packet or lead.packet.evidence_issue(now):
        return
    from .research_claude import Packet

    row = db.execute("""SELECT e.opened,t.payload FROM radar_event e
        JOIN radar_micron_timing t ON t.event=e.id WHERE e.id=?""", (lead.key(),)).fetchone()
    if not row:
        return
    data = read(db, lead, datetime.fromisoformat(row[0]), now)
    if not data or not reported < data.capturedAt <= now or data.spreadPp <= 0 or data.gapPp >= data.priorGapPp:
        return
    view = batch.get(batch.store, "micron_ir", now)[1]
    current = view.batch
    saved = Document.model_validate_json(row[1])
    if (view.state != "ok" or not current or current.historicalImport or current.historicalExtract
            or not view.fetchedAt or view.fetchedAt > now or saved.digest != current.fingerprint
            or saved.prior != current.micronPrior or quarter("MU", current.facts) != quarter("MU", lead.packet.facts)):
        return
    balances = db.execute("SELECT payload FROM radar_balance WHERE event=? AND symbol='MU'", (lead.key(),)).fetchone()
    if not balances or Inputs.model_validate_json(balances[0]).facts != balance_facts(current):
        return
    release = quarter("MU", lead.packet.facts)[1][0]
    facts = [
        PublicFact(source=release.source, url=data.url, filed=release.filed, label=label,
                   value=value, unit=unit, date=end, start=start, basis=basis)
        for label, value, unit, start, end, basis in (
            ("美光 · 营业收入环比", data.salesGrowthPct, "%", data.base, data.end, "同一公告 · 两个单季的营收"),
            ("美光 · 应收款项环比", data.receivablesGrowthPct, "%", data.base, data.end, "同一公告 · 相邻季末余额"),
            ("美光 · 上季经营现金流率减净利率", data.priorGapPp, "个百分点", None, data.base,
             "同一公告 · 上季经营现金流减净利润，除以上季营收"))]
    return Packet(subject="美光 · 同一公告内的回款与现金兑现", focus="cash", facts=facts, demo=False)


def opportunity_review(db, now):
    """Surface a later investment review on the original earnings idea, with no second model call."""
    from .research_claude import ClaudeError, read_saved
    from .research_radar_followup import FollowUp, ReportPair
    from .research_radar_signals import Lead

    rows = db.execute("""
        SELECT e.id,e.payload,e.opened,c.id,c.started,c.packet,c.result,r.published
        FROM radar_event e JOIN radar_agent_run r ON r.event=e.id AND r.id=e.call_id
        JOIN claude_research_call c ON c.id=r.id AND c.started=r.started
        WHERE e.family IN ('MU','capexCycle') AND e.closed IS NULL AND e.valid_until>?
          AND e.model_state='ready' AND r.published<=? AND c.state='ok'
          AND NOT EXISTS (SELECT 1 FROM radar_followup f WHERE f.event=e.id AND f.kind='cashDivergence')
        LIMIT 3""", (now.isoformat(), now.isoformat())).fetchall()
    if len(rows) != 2:
        return
    entries = {}
    for key, raw, opened, call, started, packet, result, published in rows:
        try:
            lead = Lead.model_validate_json(raw)
            if lead.key() != key or lead.family != lead.topic or not lead.packet:
                return
            _, answer, _ = read_saved((call, started, packet, result), lead.packet)
            at = datetime.fromisoformat(published)
            opened = datetime.fromisoformat(opened)
            timing = read(db, lead, opened, now)
            if (not answer.agent or not timing or not opened <= answer.createdAt <= at <= now
                    or lead.packet.evidence_issue(answer.createdAt)):
                return
            entries[lead.topic] = lead, timing, answer, at
        except (ClaudeError, ValueError, RecursionError, TypeError):
            return
    if entries.keys() != {"MU", "capexCycle"}:
        return
    original, earlier, first, issued = entries["MU"]
    cycle, data, review, published = entries["capexCycle"]
    trace = review.agent
    if (original.direction != "opportunity" or original.packet.focus != "quality" or cycle.packet.focus != "capexCycle"
            or issued >= published or data.capturedAt > review.createdAt
            or earlier.model_dump(exclude={"capturedAt", "cash"}) != data.model_dump(exclude={"capturedAt", "cash"})
            or quarter("MU", original.packet.facts) != quarter("MU", cycle.packet.facts)
            or trace.verdict != "challenges" or data.spreadPp <= 0 or data.gapPp >= data.priorGapPp
            or data.marginPct <= data.priorMarginPct
            or data.marginPct + data.gapPp >= data.priorMarginPct + data.priorGapPp):
        return
    inputs = [v.fact for v in trace.evidence if v.topic == "muQuarter"]
    tracked = trace.evidence[int(trace.watchRef[1:]) - 1]
    if (tracked.topic != "MU.conversion" or tracked.fact.date != data.end or tracked.fact.value != data.gapPp
            or [f.value for f in inputs] != [data.salesGrowthPct, data.receivablesGrowthPct, data.priorGapPp]
            or [f.date for f in inputs] != [data.end, data.end, data.base]
            or any(f.source != "micron_ir" or f.url != data.url for f in inputs + [tracked.fact])):
        return
    yield original.key(), FollowUp(
        kind="cashDivergence", outcome="challenge", through=published, recordedAt=now,
        title="美光机会复核 · 净利率上升，经营现金流率下降",
        text=(f"截至 {data.end}，净利率从上季 {data.priorMarginPct:.2f}% 升至 {data.marginPct:.2f}%，"
              f"经营现金流率从 {data.priorMarginPct+data.priorGapPp:.2f}% 降至 {data.marginPct+data.gapPp:.2f}%。"
              f"应收环比增幅比营收高 {data.spreadPp:.2f} 个百分点。利润改善尚未带来现金流率同步改善。"
              "两份研判使用同一份公告，未增加新财季。下季核对应收增速能否回落、现金流率能否回升。"),
        source="美光 · 本季公告", sourceUrl=data.url, relatedEventId=cycle.key(),
        reportPair=ReportPair(original=first.id, review=review.id))


def cash_facts(column, packet):
    """Rebuild a compact scenario from signed cash-flow items, never from balance deltas."""
    figures = quarter("MU", packet.facts)
    if packet.demo or packet.focus != "quality" or not figures:
        raise ValueError("invalid_cash_packet")
    revenue, income, flow = figures[1][:3]
    if (packet.facts[3:5] != [income, flow] or not flow.url or release_period(flow.url)[2] != 0
            or (column.end, column.income, column.operatingCash) != (revenue.date, income.value, flow.value)):
        raise ValueError("invalid_cash_period")
    gap = column.operatingCash - column.income
    if not (column.receivables < 0 and 0 < gap < column.noncurrent):
        raise ValueError("invalid_cash_sensitivity")
    return [PublicFact(source="micron_ir", date=column.end, filed=flow.filed, url=flow.url, unit="USD",
                       label=label, value=value, basis=basis)
            for label, value, basis in (
                ("应收款项调整", column.receivables, "美光公告 · 单季经营现金流调整项"),
                ("其他非流动负债调整", column.noncurrent, "美光公告 · 单季经营现金流调整项"),
                ("剔除该项后的经营现金流减净利润", gap - column.noncurrent,
                 "仅扣除其他非流动负债调整 · 静态测算，非披露值或预测"))]


def cash_review(db, batch, lead, report, created, watch, now):
    """Resume the original receivables watch only after a verified same-release reconciliation."""
    if (lead.topic != "MU" or lead.direction != "opportunity" or not lead.packet or not created or not watch
            or watch.topic != "MU.balance" or watch.fact.label != "应收款项" or lead.packet.evidence_issue(now)):
        return
    from .research_claude import Packet
    from .research_radar_followup import FollowUp

    row = db.execute("""SELECT e.opened,t.payload,f.payload,b.payload FROM radar_event e
        JOIN radar_micron_timing t ON t.event=e.id JOIN radar_followup f ON f.event=e.id
        JOIN radar_balance b ON b.event=e.id AND b.symbol='MU'
        WHERE e.id=? AND f.kind='cashDivergence' AND e.call_id=? AND e.closed IS NULL""",
                     (lead.key(), report)).fetchone()
    if not row:
        return
    try:
        entry = FollowUp.model_validate_json(row[2])
        data = read(db, lead, datetime.fromisoformat(row[0]), now)
        if (not data or not data.cash or not created < data.cash.checkedAt <= now
                or not entry.reportPair or entry.reportPair.original != report or entry.sourceUrl != data.url
                or not created < entry.through <= entry.recordedAt <= now or entry.outcome != "challenge"
                or data.spreadPp <= 0 or data.gapPp >= data.priorGapPp):
            return
        view = batch.get(batch.store, "micron_ir", now)[1]
        current = view.batch
        saved = Document.model_validate_json(row[1])
        if (view.state != "ok" or not current or current.historicalImport or current.historicalExtract
                or not view.fetchedAt or view.fetchedAt > now or saved.digest != current.fingerprint
                or current.micronCash != data.cash.columns or current.micronPrior != saved.prior
                or current.facts != lead.packet.facts or watch.fact.date != data.end
                or watch.fact not in balance_facts(current) or Inputs.model_validate_json(row[3]).facts != balance_facts(current)):
            return
        column = data.cash.columns[0]
        packet = Packet(subject="美光 · 本季经营现金流调整与单项敏感性", focus="cash",
                        facts=cash_facts(column, lead.packet), demo=False)
        return packet, column
    except (ValueError, TypeError, RecursionError):
        return
