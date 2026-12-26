"""Explain operating profit and cash generation from a single comparable filing pair."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from math import isfinite
from typing import Literal

from pydantic import BaseModel, FiniteFloat

from .company_financials import Filing, FilingSource
from .company_rolling import (
    RollingEvidence,
    RollingMetrics,
    Trend,
    classify,
    disclosure_day,
    rolling_years,
)
from .company_sec_cash import PurchaseBasis
from .company_study import comparable
from .demo import DEMO_LAST_CLOSE
from .market import NEW_YORK
from .models import UtcDatetime
from .research_earnings_archive import EarningsCalendar


class EarningsDate(BaseModel):
    date: date
    confirmed: bool
    source: str
    checkedAt: UtcDatetime | None
    stale: bool


def upcoming_earnings(calendar: EarningsCalendar, now: datetime, demo: bool) -> dict[str, EarningsDate]:
    """Show only known calendar dates, never infer a date from a prior quarter."""
    today = now.astimezone(NEW_YORK).date()
    checks = {item.source: item for item in calendar.sources}
    events: dict[str, EarningsDate] = {}
    released = set()
    pending = []
    for row in calendar.rows:
        if ((row.source == "demo") != demo or row.vendorUpdatedAt and row.vendorUpdatedAt > now
                or not today <= row.date <= today + timedelta(days=30)):
            continue
        check = checks.get(row.source, calendar)
        # The fixture is synthesized on demand. Its calendar clock is sampled
        # after the page cutoff, not an independent observation from the future.
        stamp = now if demo else check.checkedAt
        if stamp and stamp > now:
            continue
        if row.actualAvailableAt or row.actualRevenue is not None or row.actualEps is not None:
            released.add((row.instrumentId, row.date))
            continue
        stale = not demo and (check.status != "ok" or not stamp or now - stamp > timedelta(days=2))
        pending.append((row.instrumentId, EarningsDate(
            date=row.date, confirmed=row.confirmed, source=row.source, checkedAt=stamp, stale=stale,
        )))
    # Another provider may already have reported results for the same session.
    for key, event in sorted(pending, key=lambda pair: (pair[1].stale, pair[1].date, not pair[1].confirmed)):
        if (key, event.date) not in released:
            events.setdefault(key, event)
    return events


class OperatingBridge(BaseModel):
    growthPct: FiniteFloat
    marginChangePp: FiniteFloat | None
    operatingChange: FiniteFloat | None
    revenueEffect: FiniteFloat | None
    marginEffect: FiniteFloat | None
    grossMarginEffect: FiniteFloat | None
    expenseRatioEffect: FiniteFloat | None
    purchaseBasis: PurchaseBasis | None
    cashBasis: Literal["direct", "secDifference", "issuerDifference"] | None
    freeCashFlow: FiniteFloat | None
    priorFreeCashFlow: FiniteFloat | None
    cashChange: FiniteFloat | None


class QualityMetrics(BaseModel):
    instrumentId: str
    demo: bool
    status: Literal["ready", "missing", "stale", "incomparable", "partial"]
    trend: Trend | None = None
    rolling: RollingMetrics | None = None
    bridge: OperatingBridge | None = None
    comparisonAfter: date | None = None
    nextEarnings: EarningsDate | None = None


class CompanyQuality(QualityMetrics):
    rollingEvidence: RollingEvidence | None = None
    current: Filing | None = None
    prior: Filing | None = None


class QualityRow(QualityMetrics):
    end: date | None
    period: Literal["quarter", "annual"] | None
    source: str | None

    @classmethod
    def from_company(cls, company: CompanyQuality) -> "QualityRow":
        current = company.current
        return cls(**company.model_dump(exclude={"current", "prior", "rollingEvidence"}),
                   end=current.end if current else None, period=current.period if current else None,
                   source=current.source if current else None)


class QualityHistory(BaseModel):
    instrumentId: str
    demo: bool
    source: FilingSource | None
    checkedAt: UtcDatetime
    rows: list[CompanyQuality]


class QualityScreen(BaseModel):
    demo: bool
    readOnly: bool
    secSyncIds: list[str]
    checkedAt: UtcDatetime
    rows: list[QualityRow]


def _free_cash_flow(row: Filing, use_difference: bool, purchase: PurchaseBasis) -> Decimal | None:
    if use_difference and row.secCash:
        return Decimal(str(row.secCash.cash)) - Decimal(str(row.secCash.capex))
    charge = getattr(row, purchase)
    if row.cash is not None and charge is not None:
        return Decimal(str(row.cash)) - Decimal(str(charge))
    return None


def _bridge(current: Filing, prior: Filing) -> OperatingBridge | None:
    revenue, base = Decimal(str(current.revenue)), Decimal(str(prior.revenue))
    change = scale = margin = difference = gross = expense = None
    if current.operating is not None and prior.operating is not None:
        profit, previous = Decimal(str(current.operating)), Decimal(str(prior.operating))
        change = profit - previous
        # Apply the old margin to incremental sales, then revalue all current
        # sales at the new margin. The two effects reconcile to the dollar change.
        scale = (revenue - base) * previous / base
        margin = (profit * base - previous * revenue) / base
        difference = margin / revenue * 100
        if current.gross is not None and prior.gross is not None:
            gross_profit, old_gross = Decimal(str(current.gross)), Decimal(str(prior.gross))
            gross = (gross_profit * base - old_gross * revenue) / base
            expense = ((profit - gross_profit) * base - (previous - old_gross) * revenue) / base
    # Keep independently reported fields intact. A quarterly difference may
    # only be compared with the other column from the very same two filings.
    use_difference = (
        current.source == prior.source == "sec" and current.period == prior.period == "quarter"
        and current.secCash is not None and prior.secCash is not None and current.url is not None
        and current.url == prior.url and current.secCash.previousUrl == prior.secCash.previousUrl
        and current.secCash.quarter == prior.secCash.quarter and current.secCash.purchaseBasis == prior.secCash.purchaseBasis
        and current.cash is None and current.capex is None and prior.cash is None and prior.capex is None
    )
    purchase: PurchaseBasis = "capex"
    if use_difference:
        purchase = current.secCash.purchaseBasis
    elif current.source == prior.source == "sec" and current.capex is None and prior.capex is None and (
            current.productivePurchases is not None or prior.productivePurchases is not None):
        purchase = "productivePurchases"
    cash = _free_cash_flow(current, use_difference, purchase)
    old_cash = _free_cash_flow(prior, use_difference, purchase)
    basis = None
    if cash is not None and old_cash is not None:
        basis = "secDifference" if use_difference else (
            "issuerDifference" if current.source == "issuer" and (current.baseUrl or prior.baseUrl) else "direct"
        )
    growth = (revenue - base) / base * 100
    if any(n is not None and not isfinite(n) for n in (growth, difference, scale, margin, gross, expense)):
        return None
    return OperatingBridge(
        growthPct=growth, marginChangePp=difference,
        operatingChange=change, revenueEffect=scale, marginEffect=margin,
        grossMarginEffect=gross, expenseRatioEffect=expense,
        purchaseBasis=purchase if cash is not None or old_cash is not None else None,
        cashBasis=basis, freeCashFlow=cash, priorFreeCashFlow=old_cash,
        cashChange=cash - old_cash if cash is not None and old_cash is not None else None,
    )


def _available(rows: list[Filing], now: datetime, demo: bool) -> tuple[date, list[Filing]]:
    if demo:
        # Synthetic daily prices stop here. Do not compare them with a newer
        # synthetic quarter when the running calendar rolls forward.
        now = min(now, DEMO_LAST_CLOSE)
    today = now.astimezone(NEW_YORK).date()
    candidates = [row for row in rows if (row.source == "demo") == demo
                  and disclosure_day(row) <= today and (row.observed is None or row.observed <= now)]
    candidates.sort(key=lambda row: (
        row.end, row.period == "quarter", row.filedKnown, row.source != "yahoo", row.filed,
        row.observed or datetime.min.replace(tzinfo=UTC), row.reference,
    ), reverse=True)
    return today, candidates


def company_quality(instrument: str, rows: list[Filing], now: datetime, demo: bool,
                    earnings: EarningsDate | None = None) -> CompanyQuality:
    """Use only evidence available now. Never backfill a quarterly gap with a full year."""
    today, candidates = _available(rows, now, demo)
    result = CompanyQuality(instrumentId=instrument, demo=demo, status="missing", nextEarnings=earnings)
    if not candidates:
        return result
    current = result.current = candidates[0]
    if today - current.end > timedelta(days=150 if current.period == "quarter" else 460):
        result.status = "stale"
        return result
    return _compare(result, candidates, current)


def _compare(result: CompanyQuality, candidates: list[Filing], current: Filing) -> CompanyQuality:
    prior = comparable(candidates, current)
    if prior is None:
        result.status = "incomparable"
        return result
    result.prior = prior
    # Day-only disclosures can occur after the close. Do not compare the
    # financial trend to a price stance until a strictly later session.
    result.comparisonAfter = max(disclosure_day(current), disclosure_day(prior))
    if rolling := rolling_years(candidates, current, prior):
        result.rolling, result.rollingEvidence = rolling
    bridge = result.bridge = _bridge(current, prior)
    if not bridge or bridge.marginChangePp is None:
        result.status = "partial"
        return result
    result.status = "ready"
    result.trend = classify(bridge.growthPct, bridge.marginChangePp)
    return result


def quality_history(instrument: str, rows: list[Filing], now: datetime, demo: bool,
                    source: FilingSource | None = None) -> QualityHistory:
    """Reconcile each period from one source, not a simulated trading signal.

    Historical releases may have been imported later. Keep the latest local
    version of each document, but never borrow a later period's restated
    comparative column for an earlier point on the chart.
    """
    _, available = _available(rows, now, demo)
    if not source and available:
        source = available[0].source
    filings = [row for row in available if row.source == source]
    anchors: dict[date, Filing] = {}
    latest: dict[str, date] = {}
    for row in filings:
        if row.source == "sec":
            if not row.url or latest.setdefault(row.url, row.end) != row.end:
                continue
            # An accession that only supplied a prior-year comparative column
            # does not establish the release for that older fiscal period.
            if (row.filed - row.end).days > 330:
                continue
        anchors.setdefault(row.end, row)
        if len(anchors) == 8:
            break
    history = QualityHistory(instrumentId=instrument, demo=demo, source=source, checkedAt=now, rows=[])
    for end, current in anchors.items():
        day = disclosure_day(current)
        candidates = [row for row in filings if row.end <= end and disclosure_day(row) <= day]
        result = CompanyQuality(instrumentId=instrument, demo=demo, current=current, status="incomparable")
        history.rows.append(_compare(result, candidates, current))
    return history
