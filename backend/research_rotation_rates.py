"""Freeze only pre-alert Treasury observations. Later data can test a rate condition, never prove a flow."""
from datetime import timedelta

from pydantic import BaseModel, Field

from .models import UtcDatetime
from .research_public import tips_url
from .research_real_rates import RealRatePair, paired_history
from .research_rotation import direction


class RotationBasis(BaseModel):
    retrievedAt: UtcDatetime
    capturedAt: UtcDatetime
    rows: list[RealRatePair] = Field(min_length=1, max_length=46)

    def valid(self, lead, opened, now):
        if not (lead.packet and lead.packet.focus == "capitalRotation" and not lead.packet.evidence_issue(opened)
                and lead.observedAt.date() == lead.packet.facts[0].filed
                and lead.observedAt.date() == self.rows[0].sessionDate
                and self.rows[-1].sessionDate <= self.retrievedAt.date()
                and self.retrievedAt <= opened <= self.capturedAt <= now
                and 0 <= (opened.date() - self.rows[-1].sessionDate).days <= 5):
            return False
        for i, row in enumerate(self.rows):
            if round(row.nominalPct - row.realPct, 8) != row.compensationPct:
                return False
            if i and (not row.connected or not 1 <= (row.sessionDate - self.rows[i-1].sessionDate).days <= 5):
                return False
        return True


def read_basis(db, lead, opened, now):
    if lead.topic != "capitalRotation":
        return None
    result = db.execute("SELECT payload FROM radar_rotation_basis WHERE event=?", (lead.key(),)).fetchone()
    if result:
        try:
            basis = RotationBasis.model_validate_json(result[0])
            if basis.valid(lead, opened, now):
                return basis
        except (ValueError, RecursionError):
            pass
    return None


def review(db, batch, lead, opened, now):
    from .research_radar_followup import FollowUp
    from .research_radar_signals import at_date
    views = [batch.get(batch.store, key, now)[1] for key in ("treasury", "tips")]
    if any(v.state != "ok" or not v.fetchedAt or v.fetchedAt > now or not v.batch
           or v.batch.historicalImport or v.batch.historicalExtract for v in views):
        return
    nominal, real = views[0].batch.rates, views[1].batch.tips
    if not nominal or not real:
        return
    pairs = paired_history(nominal, real)
    if not pairs or pairs[-1].sessionDate > min(v.fetchedAt.date() for v in views):
        return
    basis = read_basis(db, lead, opened, now)
    if not basis:
        retrieved = max(v.fetchedAt for v in views)
        rows = [p for p in pairs if p.sessionDate >= lead.observedAt.date()]
        if (retrieved > opened or not 1 <= len(rows) <= 46
                or rows[-1].sessionDate != max(r.sessionDate for r in nominal + real)):
            return
        basis = RotationBasis(retrievedAt=retrieved, capturedAt=now, rows=rows)
        if not basis.valid(lead, opened, now):
            return
        db.execute("INSERT OR IGNORE INTO radar_rotation_basis VALUES(?,?)",
                   (lead.key(), basis.model_dump_json()))
        return
    anchor = basis.rows[-1]
    window = [row for row in pairs if row.sessionDate >= anchor.sessionDate][:6]
    if (len(window) != 6 or window[0].sessionDate != anchor.sessionDate
            or window[-1].sessionDate <= opened.date() or not all(row.connected for row in window[1:])):
        return
    last = window[-1]
    delta = round((last.realPct - anchor.realPct) * 100, 4)
    revised = window[0].realPct != anchor.realPct or window[0].nominalPct != anchor.nominalPct
    # When stock flows slowed, the conditional easing scenario requires lower real yields.
    # For rising stock flows, the original condition is stability, not a directional bet.
    easing = direction(lead.packet.facts) == -1
    matches = delta <= -3 if easing else abs(delta) < 3
    outcome = "mixed" if revised or (easing and abs(delta) < 3) else "support" if matches else "challenge"
    condition = "下降至少 3 bp" if easing else "变化绝对值不足 3 bp"
    yield FollowUp(kind="rotation5", through=at_date(last.sessionDate), recordedAt=now,
                   title="利率基准已修订，暂停比较" if revised else "股债预警后五期 · 实际利率条件",
                   text=(f"以预警时已知的 {anchor.sessionDate} 为基准，截至 {last.sessionDate}，"
                         f"十年期实际利率从 {anchor.realPct:.2f}% 变为 {last.realPct:.2f}%（{delta:+.1f} bp）。"
                         f"核查条件为{condition}，仅检验利率环境，无法验证资金去向或企业融资成本。"),
                   outcome=outcome, source="美国财政部 · TIPS 实际收益率", sourceUrl=tips_url(last.sessionDate.year))
