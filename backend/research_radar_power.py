"""Join an hourly alert to pre-existing issuer disclosures, never to later backfills."""
from datetime import timedelta

from pydantic import BaseModel

from .models import UtcDatetime
from .research_capex import CycleRow, SUBJECT, SYMBOLS, assemble, quarter
from .research_claude import Packet
from .research_public_packets import TOPICS, public_packet
from .research_radar_signals import ISSUERS


class PowerBaseline(BaseModel):
    capturedAt: UtcDatetime
    lastRetrievedAt: UtcDatetime
    rows: list[CycleRow]


class Inputs(BaseModel):
    capturedAt: UtcDatetime
    lastRetrievedAt: UtcDatetime
    packet: Packet

    def project(self, lead, opened, now):
        p = self.packet
        if (not lead.observedAt <= opened <= self.capturedAt <= now
                or self.lastRetrievedAt > opened or p.subject != SUBJECT or p.focus != "capexCycle"
                or p.demo or p.purpose != "radar" or p.evidence_issue(opened)):
            return None
        rows, _ = assemble(dict.fromkeys(SYMBOLS, p.facts))
        if not rows or any(row.filed > self.lastRetrievedAt.date()
                           or not 0 <= (lead.observedAt.date() - row.filed).days <= 90 for row in rows):
            return None
        return PowerBaseline(capturedAt=self.capturedAt, lastRetrievedAt=self.lastRetrievedAt, rows=rows)


def read_baseline(db, lead, opened, now):
    if lead.topic not in ("grid", "gridDemand") or lead.level != "priority" or not lead.packet:
        return None
    row = db.execute("SELECT payload FROM radar_power_baseline WHERE event=?", (lead.key(),)).fetchone()
    if row:
        try:
            return Inputs.model_validate_json(row[0]).project(lead, opened, now)
        except (ValueError, RecursionError):
            pass
    return None


def capture(db, batch, lead, opened, now):
    from .research_agent import compute_cash
    baseline = read_baseline(db, lead, opened, now)
    if baseline or lead.level != "priority" or not lead.packet or lead.packet.demo or now - opened > timedelta(days=1):
        return baseline
    fetched = []
    for symbol in SYMBOLS:
        _, view = batch.get(batch.store, TOPICS[symbol][0], now)
        if not view.fetchedAt or view.fetchedAt > opened:
            return None
        fetched.append(view.fetchedAt)
    packet = compute_cash(batch.store, batch, now)
    if not packet:
        return None
    inputs = Inputs(capturedAt=now, lastRetrievedAt=max(fetched), packet=packet)
    if view := inputs.project(lead, opened, now):
        db.execute("INSERT OR IGNORE INTO radar_power_baseline VALUES(?,?)",
                   (lead.key(), inputs.model_dump_json()))
        return read_baseline(db, lead, opened, now)
    return None


def follow(lead, baseline, batch, now, completed):
    """Test growth direction only. A matching sign is not a test of causality."""
    from .research_radar_followup import FollowUp
    from .research_radar_signals import at_date

    down = lead.family.endswith("/low") if lead.topic == "gridDemand" else lead.direction == "risk"
    for base in baseline.rows:
        sym = base.symbol
        kind = "power" + sym
        if (lead.key(), kind) in completed or (now.date() - base.end).days < 77:
            continue
        _, feed = batch.get(batch.store, TOPICS[sym][0], now)
        if (not feed.batch or feed.batch.historicalImport or feed.batch.historicalExtract or not feed.fetchedAt
                or not baseline.lastRetrievedAt < feed.fetchedAt <= now):
            continue
        state, packet = public_packet(batch.store, sym + ".cash", now, batch)
        if state != "ok" or not packet or packet.demo or packet.subject != "XNAS:" + sym:
            continue
        pair = quarter(sym, packet.facts)
        if not pair:
            continue
        row, _ = pair
        if (not 77 <= (row.end - base.end).days <= 105 or not 77 <= (row.prior - base.prior).days <= 105
                or not lead.observedAt.date() < row.end <= row.filed <= feed.fetchedAt.date()):
            continue
        spend = sym == "MSFT"
        label = "固定资产购置支出" if spend else "营业收入"
        start = base.spendGrowth if spend else base.revenueGrowth
        latest = row.spendGrowth if spend else row.revenueGrowth
        delta = latest - start
        same = delta < 0 if down else delta > 0
        tendency = "持平" if delta == 0 else "与用电偏离同向" if same else "与用电偏离反向"
        yield FollowUp(kind=kind, through=at_date(row.filed), recordedAt=now,
                       title=f"{ISSUERS[sym]} · {label}增速{tendency}",
                       text=(f"财季末 {base.end} 至 {row.end}，{label}同比增速从 {start:+.2f}% 变为 {latest:+.2f}%。"
                             f"经营现金流与净利润之比从 {base.cashToProfit:.2f} 变为 {row.cashToProfit:.2f}。"
                             "公司整体财报和区域小时负荷口径不同，不能确定算力需求或采购关系。"),
                       outcome="mixed", source=f"{sym} · 公司公告", sourceUrl=row.url)
