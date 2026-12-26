"""Two comparable trailing years, with every signed input retained for inspection."""

import itertools
from datetime import date, timedelta
from decimal import Decimal
from math import isfinite
from typing import Literal

from pydantic import BaseModel, FiniteFloat

from .company_financials import Filing
from .company_sec_cash import PurchaseBasis
from .company_study import comparable
from .market import NEW_YORK
from .models import UtcDatetime

type Trend = Literal["improving", "weakening", "mixed"]
type Method = Literal["annual", "quarters", "rollForward"]


def classify(growth: float, margin: float | None) -> Trend | None:
    if margin is None:
        return None
    if growth > 0 and margin > 0:
        return "improving"
    if growth < 0 and margin < 0:
        return "weakening"
    return "mixed"


def disclosure_day(row: Filing) -> date:
    # Standardized feeds may only establish the first local observation.
    return row.filed if row.filedKnown or not row.observed else row.observed.astimezone(NEW_YORK).date()


class RollingAmounts(BaseModel):
    revenue: FiniteFloat
    operating: FiniteFloat | None
    cash: FiniteFloat | None
    capex: FiniteFloat | None


class RollingTerm(RollingAmounts):
    purchaseBasis: PurchaseBasis | None
    subtract: bool
    period: Literal["quarter", "annual", "ytd"]
    start: date | None
    end: date
    available: date
    observed: UtcDatetime | None
    filedKnown: bool
    reference: str
    url: str | None
    baseUrl: str | None


class RollingWindow(RollingAmounts):
    terms: list[RollingTerm]


class RollingEvidence(BaseModel):
    current: RollingWindow
    prior: RollingWindow


class RollingMetrics(BaseModel):
    method: Method
    purchaseBasis: PurchaseBasis | None
    comparisonAfter: date
    trend: Trend | None
    growthPct: FiniteFloat
    marginChangePp: FiniteFloat | None
    operatingChange: FiniteFloat | None
    cashChange: FiniteFloat | None
    cashMarginChangePp: FiniteFloat | None


def _term(row: Filing, *, ytd: bool = False, subtract: bool = False) -> RollingTerm:
    proof = row.secCash if ytd else None
    reported = row.secYtd if ytd else None
    source = proof.cumulative if proof else (reported or row)
    basis = proof.purchaseBasis if proof else ("productivePurchases" if source.productivePurchases is not None else "capex")
    charge = source.capex if proof or basis == "capex" else source.productivePurchases
    return RollingTerm(
        purchaseBasis=basis if charge is not None else None,
        subtract=subtract, period="ytd" if ytd else row.period, start=proof.start if proof else source.start,
        end=row.end, available=disclosure_day(row), observed=row.observed, filedKnown=row.filedKnown,
        reference=row.reference, url=row.url, baseUrl=row.baseUrl,
        revenue=source.revenue, operating=source.operating, cash=source.cash, capex=charge,
    )


def _total(terms: list[RollingTerm], name: str) -> Decimal | None:
    total = Decimal(0)
    for term in terms:
        value = getattr(term, name)
        if value is None:
            return None
        total += Decimal(str(value)) * (-1 if term.subtract else 1)
    return total


def _window(terms: list[RollingTerm]) -> RollingWindow | None:
    revenue = _total(terms, "revenue")
    capex = _total(terms, "capex")
    if revenue is None or revenue <= 0:
        return None
    # A negative sum for a gross purchase outflow signals an inconsistent
    # roll-forward. Withhold that field without discarding the income statement.
    if capex is not None and capex < 0:
        capex = None
    return RollingWindow(terms=terms, revenue=revenue, operating=_total(terms, "operating"),
                         cash=_total(terms, "cash"), capex=capex)


def _quarters(rows: list[Filing], current: Filing, prior: Filing) -> tuple[list[RollingTerm], list[RollingTerm]] | None:
    # Rows are in most recent version order. Never reach through a missing
    # quarter to take the next available one, or splice two revenue bases.
    if current.source == "issuer" and not current._issuer_continuous:
        return None
    unique = {}
    for row in rows:
        if row.period == "quarter":
            unique.setdefault(row.end, row)
    seq = list(unique.values())[:8]
    if len(seq) != 8 or seq[0] is not current or seq[4] is not prior:
        return None
    for later, earlier in itertools.pairwise(seq):
        if not 75 <= (later.end - earlier.end).days <= 105:
            return None
        if later.start and later.start != earlier.end + timedelta(days=1):
            return None
    for newer, older in zip(seq[:4], seq[4:]):
        if comparable(seq, newer) is not older:
            return None
    if seq[-1].start and not 350 <= (prior.end - seq[-1].start).days + 1 <= 380:
        return None
    return [_term(r) for r in seq[:4]], [_term(r) for r in seq[4:]]


def _sec_terms(rows: list[Filing], annuals: dict[date, Filing], current: Filing,
               prior: Filing) -> tuple[list[RollingTerm], list[RollingTerm]] | None:
    # Year end + current YTD - prior YTD. Q1 is itself a YTD amount. Only
    # accept Q2/Q3 cumulative columns tied to that 10-Q and the same fiscal start.
    if not current.url or current.url != prior.url or not current.start or not prior.start:
        return None
    latest, last = _term(current, ytd=True), _term(prior, ytd=True, subtract=True)
    year = annuals.get(latest.start - timedelta(days=1))
    previous = annuals.get(last.start - timedelta(days=1))
    if (not year or not previous or not year.start or not previous.start
            or year.start != last.start or not year.url or year.url != previous.url
            or comparable(list(annuals.values()), year) is not previous):
        return None
    # Obtain the third YTD from the preceding year's 10-Q. The shared
    # comparative column must reconcile; a restatement invalidates the splice.
    repeat = next((r for r in rows if r.period == "quarter" and r.end == prior.end
                   and r.url and r.url != prior.url and r.filed <= year.end), None)
    if not repeat:
        return None
    oldest = comparable([r for r in rows if r.url == repeat.url], repeat)
    if not oldest or not oldest.start:
        return None
    quarters = {r.secCash.quarter if r.secCash else r.secYtd.quarter if r.secYtd else 1
                for r in (current, prior, repeat, oldest)}
    if len(quarters) != 1:
        return None
    again, first = _term(repeat, ytd=True), _term(oldest, ytd=True, subtract=True)
    if first.start != previous.start or again.start != last.start or last.revenue != again.revenue:
        return None
    # Keep the independent revenue and profit comparison when only a cash
    # field was restated. Never splice a revised figure into either window.
    for field in ("operating", "cash", "capex"):
        if getattr(last, field) != getattr(again, field):
            setattr(last, field, None)
            setattr(again, field, None)
    days = [(t.end - t.start).days for t in (latest, last, first)]
    if max(days) - min(days) > 7:
        return None
    return [_term(year), latest, last], [_term(previous), again, first]


def _margin(value: Decimal, revenue: Decimal, prior: Decimal, base: Decimal) -> Decimal:
    return (value * base - prior * revenue) * 100 / (base * revenue)


def rolling_years(candidates: list[Filing], current: Filing, prior: Filing
                  ) -> tuple[RollingMetrics, RollingEvidence] | None:
    """Use the same endpoints as the single-period comparison, or abstain."""
    rows = [row for row in candidates if row.source == current.source and row.revenueBasis == current.revenueBasis]
    annuals = {}
    for row in rows:
        if row.period == "annual":
            annuals.setdefault(row.end, row)
    method: Method
    if current.end in annuals and prior.end in annuals:
        year, previous = annuals[current.end], annuals[prior.end]
        if (comparable(list(annuals.values()), year) is not previous
                or current.source == "sec" and (not year.url or year.url != previous.url)
                or year.start and year.start != previous.end + timedelta(days=1)):
            return None
        method, terms = "annual", ([_term(year)], [_term(previous)])
    elif current.period == "annual":
        return None
    elif current.source == "sec":
        method, terms = "rollForward", _sec_terms(rows, annuals, current, prior)
    else:
        method, terms = "quarters", _quarters(rows, current, prior)
    if not terms:
        return None
    bases = {term.purchaseBasis for side in terms for term in side if term.purchaseBasis}
    if len(bases) > 1:
        for side in terms:
            for term in side:
                term.capex = term.purchaseBasis = None
    a, b = (_window(side) for side in terms)
    if not a or not b:
        return None
    revenue, base = Decimal(str(a.revenue)), Decimal(str(b.revenue))
    growth = (revenue - base) * 100 / base
    difference = change = cash_change = cash_margin = None
    if a.operating is not None and b.operating is not None:
        profit, previous_profit = Decimal(str(a.operating)), Decimal(str(b.operating))
        difference = _margin(profit, revenue, previous_profit, base)
        change = profit - previous_profit
    if a.cash is not None and a.capex is not None and b.cash is not None and b.capex is not None:
        cash = Decimal(str(a.cash)) - Decimal(str(a.capex))
        previous_cash = Decimal(str(b.cash)) - Decimal(str(b.capex))
        cash_change = cash - previous_cash
        cash_margin = _margin(cash, revenue, previous_cash, base)
    if any(n is not None and not isfinite(n) for n in (growth, difference, change, cash_change, cash_margin)):
        return None
    return RollingMetrics(
        method=method, purchaseBasis=next(iter(bases)) if len(bases) == 1 else None,
        comparisonAfter=max(disclosure_day(current), disclosure_day(prior),
                            max(term.available for side in terms for term in side)),
        trend=classify(growth, difference), growthPct=growth, marginChangePp=difference,
        operatingChange=change, cashChange=cash_change, cashMarginChangePp=cash_margin,
    ), RollingEvidence(current=a, prior=b)
