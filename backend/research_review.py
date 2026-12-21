"""Follow the last saved research question for each topic without calling a model."""

from calendar import monthrange
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, FiniteFloat

from . import research_nvidia as nvidia
from .models import UtcDatetime
from .research_agent_models import Assessment
from .research_claude import ClaudeError, ClaudeResult, Focus, Packet, load_record
from .research_profit import ISSUERS
from .research_public import PublicFact, RealYieldDay, curve_changes, quarter_anchor, quarter_key, snapshot_feed
from .research_real_rates import RealRatePair, paired_history
from .research_months import InflationWindow, MonthlyLevel, inflation_window
from .research_rates import TreasuryDay


class RelatedClaim(BaseModel):
    part: Literal["observation", "counterpoint", "nextCheck"]
    original: Assessment
    currentRefs: list[str]


class RelatedReport(BaseModel):
    id: str
    focus: Focus
    createdAt: UtcDatetime
    model: str
    claims: list[RelatedClaim]


def related_reports(packet: Packet, reports) -> list[RelatedReport]:
    """Find intact paragraphs, not substitutes for an answer to a different question."""
    if packet.demo or not packet.facts:
        return []
    found = []
    for source, result in reports:
        if source.demo or source.focus == packet.focus:
            continue
        pair = {source.focus, packet.focus}
        if pair == {"quality", "cash"}:
            if source.subject != packet.subject:
                continue
        elif "macroBrief" not in pair or not pair <= {"macroBrief", "inflation", "realRates", "policy"}:
            continue
        claims = []
        original = {f"E{i}": fact for i, fact in enumerate(source.facts, 1)}
        for part in ("observation", "counterpoint", "nextCheck"):
            claim = getattr(result.reading, part)
            refs = []
            for ref in claim.refs:
                # Include the URL, period, units and basis. Never equate
                # a changed source or a rounded display value to an old fact.
                matches = [i for i, fact in enumerate(packet.facts, 1) if fact == original.get(ref)]
                if len(matches) != 1:
                    break
                refs.append(f"E{matches[0]}")
            else:
                if len(set(refs)) == len(claim.refs):
                    claims.append(RelatedClaim(part=part, original=claim, currentRefs=refs))
        if claims:
            found.append(RelatedReport(id=result.id, focus=source.focus, createdAt=result.createdAt,
                                       model=result.model, claims=claims))
    return found


class ObservationCheck(BaseModel):
    previous: PublicFact
    previousRef: str
    current: PublicFact | None
    change: Literal["new_period", "revision", "metadata", "unchanged", "unmatched"]


class CurveFollowUp(BaseModel):
    anchor: date
    status: Literal["waiting", "complete", "missing", "revised"]
    observations: int
    points: list[TreasuryDay]
    changes: list[PublicFact]
    originalPairs: list[RealRatePair] | None = None
    followingPairs: list[RealRatePair] | None = None


class CashConversion(BaseModel):
    quarter: date
    prior: date
    cash: FiniteFloat
    profit: FiniteFloat
    priorCash: FiniteFloat
    priorProfit: FiniteFloat
    operating: FiniteFloat
    priorOperating: FiniteFloat
    capex: FiniteFloat
    priorCapex: FiniteFloat
    principal: FiniteFloat | None = None
    priorPrincipal: FiniteFloat | None = None
    url: str | None = None
    origin: Literal["snapshot", "archived", "imported", "extract", "unknown"] = "snapshot"
    operandRefs: list[str]
    refs: list[str]


class ResearchReview(BaseModel):
    radarEventId: str | None = None
    id: str
    subject: str
    focus: Focus
    model: str
    createdAt: UtcDatetime
    observation: Assessment
    counterpoint: Assessment
    nextCheck: Assessment
    evidence: Literal["changed", "unchanged", "unavailable"]
    checks: list[ObservationCheck]
    nextCurve: CurveFollowUp | None
    nextInflation: InflationWindow | None
    cashBaseline: CashConversion | None
    nextQuarter: CashConversion | None


def _series(fact: PublicFact) -> tuple:
    return fact.source, fact.label, fact.unit, fact.basis, fact.start is not None


def _latest(packet: Packet, series: tuple) -> tuple[int, PublicFact] | None:
    candidates = [(i, f) for i, f in enumerate(packet.facts, 1) if _series(f) == series]
    if not candidates:
        return None
    last = max(f.date for _, f in candidates)
    matches = [(i, f) for i, f in candidates if f.date == last]
    return matches[0] if len(matches) == 1 else None


def _paired_window(history: list[RealRatePair], window: list[TreasuryDay]) -> list[RealRatePair] | None:
    if len(window) != 6:
        return None
    pairs = [p for p in history if window[0].sessionDate <= p.sessionDate <= window[-1].sessionDate]
    if ([p.sessionDate for p in pairs] != [r.sessionDate for r in window]
            or not all(p.connected for p in pairs[1:])
            or not all(-20 <= p.realPct <= 100 for p in pairs)):
        return None
    return pairs


def _curve_followup(packet: Packet, rates: list[TreasuryDay] | None,
                    tips: list[RealYieldDay] | None) -> CurveFollowUp | None:
    if packet.focus != "curve" or not any(f.start for f in packet.facts):
        return None
    anchor = max(f.date for f in packet.facts)
    levels = {f.label: f.value for f in packet.facts if f.date == anchor and f.unit == "%"}
    terms = ("美国2 年期国债收益率", "美国10 年期国债收益率")
    if not all(k in levels and sum(f.label == k for f in packet.facts) == 1 for k in terms):
        return None
    result = CurveFollowUp(anchor=anchor, status="missing", observations=0, points=[], changes=[])
    if not rates or any(a.sessionDate >= b.sessionDate for a, b in zip(rates, rates[1:])):
        return result
    window = [r for r in rates if r.sessionDate >= anchor][:6]
    if not window or window[0].sessionDate != anchor:
        return result
    if any((b.sessionDate - a.sessionDate).days > 5 for a, b in zip(window, window[1:])):
        return result
    if (levels[terms[0]], levels[terms[1]]) != (window[0].twoYearPct, window[0].tenYearPct):
        result.status = "revised"
        return result
    result.points = window
    result.observations = len(window) - 1
    result.changes = curve_changes(window)
    result.status = "complete" if result.changes else "waiting"
    if tips:
        # The TIPS archive may have been obtained *after* the original reading.
        # Only annotate that window if both its endpoints and changes still match.
        pairs = paired_history(rates, tips)
        previous = [r for r in rates if r.sessionDate <= anchor][-6:]
        movements = [f for f in packet.facts if f.start]
        if len(movements) == 3 and curve_changes(previous) == movements:
            result.originalPairs = _paired_window(pairs, previous)
        if result.status == "complete":
            result.followingPairs = _paired_window(pairs, window)
    return result


_FREE = "自由现金流（经营现金流减购置固定资产支出）"


def cash_conversion(packet: Packet, source: str) -> CashConversion | None:
    # Use reported quarters only, never reconstruct a missing quarter from YTD.
    nv = source == "nvidia_ir"
    free = nvidia.FREE if nv else _FREE
    labels = ("经营现金流", nvidia.PURCHASES, nvidia.PRINCIPAL) if nv else ("经营现金流", "购置固定资产支出")
    rows = [(i, f) for i, f in enumerate(packet.facts, 1)
            if f.source == source and "单季" in f.basis and f.unit == "USD" and f.label in (free, "净利润")]
    days = sorted({f.date for _, f in rows}, reverse=True)
    if len(days) != 2 or not 350 <= (days[0] - days[1]).days <= 380:
        return None
    if any(f.date > days[0] for f in packet.facts):
        return None
    values = []
    starts = []
    refs = []
    cash_parts = []
    operand_refs = []
    for day in days:
        period = [(i, f) for i, f in rows if f.date == day]
        if len(period) != 2 or len({(f.start, f.filed, f.url) for _, f in period}) != 1:
            return None
        lookup = {f.label: (i, f.value) for i, f in period}
        if free not in lookup or "净利润" not in lookup or lookup["净利润"][1] <= 0:
            return None
        if nv and any(f.basis != (nvidia.NON_GAAP if f.label == free else nvidia.GAAP) for _, f in period):
            return None
        anchor = packet.facts[lookup["净利润"][0] - 1]
        starts.append(anchor.start)
        operands = [(i, f) for i, f in enumerate(packet.facts, 1)
                    if f.label in labels and f.unit == "USD"
                    and (f.source, f.date, f.start, f.basis, f.filed, f.url) ==
                    (source, day, anchor.start, anchor.basis, anchor.filed, anchor.url)]
        items = {f.label: f.value for _, f in operands}
        if (len(operands) != len(labels) or items.keys() != set(labels) or any(items[k] < 0 for k in labels[1:])
                or items["经营现金流"] - sum(items[k] for k in labels[1:]) != lookup[free][1]):
            return None
        for label in labels:
            cash_parts.append(items[label])
            operand_refs.append(next(f"E{i}" for i, f in operands if f.label == label))
        for label in (free, "净利润"):
            index, value = lookup[label]
            values.append(value)
            refs.append(f"E{index}")
    if not nv and len({f.basis for _, f in rows}) != 1:
        return None
    if any(starts) and (not all(starts) or abs((starts[0] - starts[1]).days - (days[0] - days[1]).days) > 7
                        or any(not 77 <= (end - begin).days + 1 <= 105 for begin, end in zip(starts, days))):
        return None
    urls = {f.url for _, f in rows}
    return CashConversion(quarter=days[0], prior=days[1], cash=values[0], profit=values[1],
                          priorCash=values[2], priorProfit=values[3], refs=refs,
                          operating=cash_parts[0], capex=cash_parts[1], priorOperating=cash_parts[len(labels)],
                          priorCapex=cash_parts[len(labels) + 1], operandRefs=operand_refs,
                          principal=cash_parts[2] if nv else None, priorPrincipal=cash_parts[-1] if nv else None,
                          url=next(iter(urls)) if len(urls) == 1 else None)


def _adjacent(baseline: CashConversion, candidate: CashConversion) -> bool:
    return (77 <= (candidate.quarter - baseline.quarter).days <= 105
            and 77 <= (candidate.prior - baseline.prior).days <= 105)


def retained_followup(db, packet: Packet, baseline: CashConversion, now: datetime) -> CashConversion | None:
    """Recover exactly the next issuer filing when the live card has moved further ahead."""
    source = ISSUERS.get(packet.subject)
    if source not in ("microsoft_ir", "nvidia_ir", "micron_ir"):
        return None
    nominal = quarter_anchor(source, packet.facts)
    if not nominal or nominal.year >= 9998:
        return None
    year, month = divmod(nominal.year * 12 + nominal.month + 2, 12)
    end = date(year, month + 1, monthrange(year, month + 1)[1])
    view = snapshot_feed(db, quarter_key(source, end), now)
    batch = view.batch
    if view.state != "ok" or not batch or quarter_anchor(source, batch.facts) != end:
        return None
    quarter = Packet(subject=packet.subject, focus="quality", facts=batch.facts, demo=False)
    if quarter.evidence_issue(now):
        return None
    candidate = cash_conversion(quarter, source)
    if not candidate or not _adjacent(baseline, candidate):
        return None
    candidate.origin = ("extract" if batch.historicalExtract else "imported" if batch.historicalImport
                        else "unknown" if batch.historicalImport is None else "archived")
    # These facts have no citation numbers in the original or latest prompt.
    candidate.refs = []
    candidate.operandRefs = []
    return candidate


def compare(packet: Packet, result: ClaudeResult, current: Packet | None, *,
            rates: list[TreasuryDay] | None = None, tips: list[RealYieldDay] | None = None,
            months: list[MonthlyLevel] | None = None) -> ResearchReview:
    reading = result.reading
    if current and (current.focus != packet.focus or current.subject != packet.subject or current.demo):
        current = None
    checks = []
    # A reference may be the prior-year column. Compare latest to latest,
    # independently of which column the original question happened to cite.
    series = dict.fromkeys(_series(packet.facts[int(ref[1:]) - 1]) for ref in reading.nextCheck.refs)
    for key in series:
        entry = _latest(packet, key)
        if not entry:
            continue
        index, previous = entry
        latest = _latest(current, key) if current else None
        live = latest[1] if latest else None
        if live is None or live.date < previous.date or live.date == previous.date and live.start != previous.start:
            change = "unmatched"
            live = None
        elif live.date > previous.date:
            change = "new_period"
        elif previous.value != live.value:
            change = "revision"
        elif previous.filed != live.filed or previous.url != live.url:
            change = "metadata"
        else:
            change = "unchanged"
        checks.append(ObservationCheck(previous=previous, previousRef=f"E{index}", current=live, change=change))
    baseline = following = None
    if packet.focus in ("cash", "quality"):
        cited = [packet.facts[int(ref[1:]) - 1] for ref in reading.nextCheck.refs]
        sources = {f.source for f in cited}
        if len(sources) == 1 and {nvidia.FREE if cited[0].source == "nvidia_ir" else _FREE, "净利润"} <= {f.label for f in cited}:
            baseline = cash_conversion(packet, cited[0].source)
            if baseline and current:
                candidate = cash_conversion(current, cited[0].source)
                if candidate and _adjacent(baseline, candidate):
                    following = candidate
    if not current or not current.facts or not rates or rates[-1].sessionDate != max(f.date for f in current.facts):
        rates = None
    return ResearchReview(
        nextInflation=(inflation_window(packet.facts, months if current else None)
                       if packet.focus == "inflation" else None),
        nextCurve=_curve_followup(packet, rates, tips),
        cashBaseline=baseline, nextQuarter=following,
        id=result.id, subject=packet.subject, focus=packet.focus, createdAt=result.createdAt,
        model=result.model, observation=reading.observation, counterpoint=reading.counterpoint,
        nextCheck=reading.nextCheck, checks=checks,
        evidence="unavailable" if not current else "unchanged" if current == packet else "changed",
    )


def latest_reports(db, now: datetime) -> list[tuple[Packet, ClaudeResult]]:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='claude_research_call'").fetchone():
        return []
    # Group before limiting so a high-frequency topic cannot hide a quarterly one.
    rows = db.execute("""
        WITH reports AS (
            SELECT id, started, packet, result, row_number() OVER (
                PARTITION BY json_extract(packet, '$.focus'), json_extract(packet, '$.subject')
                ORDER BY started DESC, id DESC
            ) AS rank
            FROM claude_research_call WHERE state='ok' AND json_valid(packet)
        )
        SELECT id, started, packet, result FROM reports WHERE rank=1 ORDER BY started DESC, id DESC LIMIT 30
    """)
    reports = []
    for row in rows:
        try:
            packet, result = load_record(row)
            if result.createdAt <= now and not packet.evidence_issue(now):
                reports.append((packet, result))
        except (ClaudeError, ValueError, OverflowError):
            continue
    return reports
