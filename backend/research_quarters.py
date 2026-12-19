"""Issuer quarter comparisons from separate releases. Never part of a paid prompt."""

from datetime import UTC, date, datetime, timedelta
from typing import Literal

from pydantic import BaseModel

from .models import UtcDatetime
from . import research_nvidia as nvidia
from .research_apple_cash import AppleCash, reconcile
from .research_micron import ARCHIVE as MICRON_ARCHIVE
from .research_profit import ISSUERS, bridge_facts
from .research_public import (
    HISTORY_SOURCES, FeedBatch, PublicBatch, PublicFact,
    quarter_anchor, quarter_document, quarter_key, snapshot_feed,
)

Issuer = Literal["XNAS:AAPL", "XNAS:MSFT", "XNAS:NVDA", "XNAS:MU"]


class Income(BaseModel):
    end: date
    revenue: int
    gross: int
    operating: int
    net: int


class CashAmounts(BaseModel):
    operatingCash: int
    purchases: int
    principal: int | None
    freeCash: int


class CashPair(BaseModel):
    basis: Literal["direct", "difference", "nvidia"]
    baseUrl: str | None
    current: CashAmounts
    prior: CashAmounts


class Comparison(BaseModel):
    period: date
    imported: bool | None = False
    extracted: bool = False
    url: str
    filed: date | None
    collectedAt: UtcDatetime
    current: Income
    prior: Income
    cash: CashPair | None = None


class QuarterGap(BaseModel):
    period: date
    url: str | None
    status: Literal["ready", "cooldown", "disabled", "quota", "invalid", "unlisted"]
    nextAttempt: UtcDatetime | None


class QuarterSeries(BaseModel):
    instrument: Issuer
    anchor: date | None
    rows: list[Comparison]
    gaps: list[QuarterGap]
    continuous: bool
    remaining: int
    annualConflict: bool = False


class RollingStatement(BaseModel):
    current: Income
    prior: Income
    cash: CashPair | None
    ends: list[date]
    priorEnds: list[date]
    imported: int
    unknownOrigins: int


def _sum_income(rows: list[Comparison], column: str) -> Income:
    quarters = [getattr(row, column) for row in rows]
    return Income(end=quarters[0].end, **{k: sum(getattr(q, k) for q in quarters)
                                          for k in ("revenue", "gross", "operating", "net")})


def rolling_statement(series: QuarterSeries) -> RollingStatement | None:
    """Project public amounts only. No portfolio query, prompt or paid reading."""
    if not series.continuous or not _continuous(series.rows) or series.annualConflict:
        return None
    pairs = [r.cash for r in series.rows if r.cash]
    cash = None
    company = series.instrument == "XNAS:NVDA"
    if len(pairs) == 4 and all((pair.basis == "nvidia") == company for pair in pairs):
        def total(column):
            items = [getattr(pair, column) for pair in pairs]
            return CashAmounts(operatingCash=sum(c.operatingCash for c in items),
                               purchases=sum(c.purchases for c in items),
                               principal=sum(c.principal for c in items) if company else None,
                               freeCash=sum(c.freeCash for c in items))

        basis = "difference" if any(pair.basis == "difference" for pair in pairs) else pairs[0].basis
        cash = CashPair(basis=basis, baseUrl=None, current=total("current"), prior=total("prior"))
    return RollingStatement(current=_sum_income(series.rows, "current"), prior=_sum_income(series.rows, "prior"),
                            cash=cash, ends=[r.current.end for r in series.rows], priorEnds=[r.prior.end for r in series.rows],
                            imported=sum(r.imported is True for r in series.rows),
                            unknownOrigins=sum(r.imported is None for r in series.rows))


def _apple_annual_conflict(rows: list[Comparison], facts: list[PublicFact]) -> bool:
    # Compare only an Apple fiscal year ending in Q4, never a moving window.
    labels = ("营业收入", "毛利润", "营业利润", "净利润")
    for column in ("current", "prior"):
        total = _sum_income(rows, column)
        annual = [f for f in facts if f.date == total.end and f.label in labels and f.unit == "USD"
                  and f.basis == "苹果公告 · 全年 · 未审计"]
        if not annual:
            continue
        expected = dict(zip(labels, (total.revenue, total.gross, total.operating, total.net)))
        if len(annual) != len(labels) or {f.label: f.value for f in annual} != expected:
            return True
    return False


def comparison(instrument: str, period: date, facts: list[PublicFact], collected: datetime) -> Comparison | None:
    source = ISSUERS[instrument]
    if source not in HISTORY_SOURCES or quarter_anchor(source, facts) != period:
        return None
    if not bridge_facts(instrument, facts, collected.astimezone(UTC).date()):
        return None
    rows = [f for f in facts if "单季" in f.basis and "非 GAAP" not in f.basis]
    if len({(f.url, f.filed, f.basis) for f in rows}) != 1:
        return None
    dates = sorted({f.date for f in rows}, reverse=True)
    if len(dates) != 2:
        return None
    income = []
    fields = ("营业收入", "毛利润", "营业利润", "净利润")
    for day in dates:
        terms = [f for f in rows if f.date == day and f.label in fields]
        items = {f.label: f.value for f in terms}
        if (len(terms) != 4 or set(items) != set(fields) or len({f.start for f in terms}) != 1 or
                any(f.unit != "USD" or not f.value.is_integer() or abs(f.value) > 10**15 for f in terms)):
            return None
        income.append(Income(end=day, revenue=items[fields[0]], gross=items[fields[1]],
                             operating=items[fields[2]], net=items[fields[3]]))
    return Comparison(period=period, url=rows[0].url, filed=rows[0].filed, collectedAt=collected,
                      current=income[0], prior=income[1])


def _cash_pair(row: Comparison, facts: list[PublicFact], base: list[PublicFact] | None,
               cutoff: date) -> CashPair | None:
    source = facts[0].source
    if source == "apple_ir" and row.period.month != 12:
        delta = base and reconcile(facts, base, cutoff)
        if not delta or delta.current.end != row.current.end or delta.comparator.end != row.prior.end:
            return None
        current, prior = (CashAmounts(operatingCash=d.operatingCash, purchases=d.capex,
                                      principal=None, freeCash=d.freeCash)
                          for d in (delta.current, delta.comparator))
        return CashPair(basis="difference", baseUrl=delta.previousUrl, current=current, prior=prior)

    company = source == "nvidia_ir"
    labels = (("经营现金流", nvidia.PURCHASES, nvidia.PRINCIPAL, nvidia.FREE) if company else
              ("经营现金流", "购置固定资产支出", "自由现金流（经营现金流减购置固定资产支出）"))
    values = []
    for period in (row.current, row.prior):
        revenue = next(f for f in facts if f.date == period.end and f.label == "营业收入"
                       and "单季" in f.basis and "非 GAAP" not in f.basis)
        terms = [f for f in facts if f.date == period.end and f.label in labels and "单季" in f.basis]
        if (len(terms) != len(labels) or {f.label for f in terms} != set(labels)
                or any(f.unit != "USD" or abs(f.value) > 10**15 or not f.value.is_integer()
                       or f.filed != row.filed or f.start != revenue.start
                       or f.basis != (nvidia.NON_GAAP if f.label == nvidia.FREE else revenue.basis) for f in terms)):
            return None
        amounts = {f.label: int(f.value) for f in terms}
        cash, purchases, free = (amounts[labels[i]] for i in (0, 1, -1))
        principal = amounts.get(nvidia.PRINCIPAL)
        if min(purchases, principal or 0) < 0 or cash - purchases - (principal or 0) != free:
            return None
        values.append(CashAmounts(operatingCash=cash, purchases=purchases, principal=principal, freeCash=free))
    return CashPair(basis="nvidia" if company else "direct", baseUrl=None, current=values[0], prior=values[1])


def prior_ends(end: date, count: int = 3):
    # The nominal date locates a release. The issuer's actual close can differ.
    for _ in range(count):
        previous = end.replace(day=1) - timedelta(days=1)
        previous = previous.replace(day=1) - timedelta(days=1)
        end = previous.replace(day=1) - timedelta(days=1)
        yield end


def apple_history_cash(store, current: PublicBatch, now: datetime, *, batch: FeedBatch | None = None) -> AppleCash | None:
    """Share the same prior release with the issuer cash panel, outside the prompt."""
    end = quarter_anchor("apple_ir", current.facts)
    if not end or end.month == 12:
        return None
    earlier = next(prior_ends(end, 1))
    key = quarter_key("apple_ir", earlier)
    if batch:
        _, stored = batch.get(store, key, now)
    else:
        with store.connect() as db:
            stored = snapshot_feed(db, key, now)
    if (stored.batch and stored.fetchedAt
            and comparison("XNAS:AAPL", earlier, stored.batch.facts, stored.fetchedAt)):
        return reconcile(current.facts, stored.batch.facts, now.date())
    for backup in (current.previous, current.appleBase):
        if (backup and backup.fetchedAt <= now
                and comparison("XNAS:AAPL", earlier, backup.facts, backup.fetchedAt)):
            return reconcile(current.facts, backup.facts, now.date())
    return None


def _continuous(rows: list[Comparison]) -> bool:
    if len(rows) != 4:
        return False
    for days in ([r.current.end for r in rows], [r.prior.end for r in rows]):
        if any(not 77 <= (a - b).days <= 105 for a, b in zip(days, days[1:])):
            return False
    return 77 <= (rows[-1].current.end - rows[0].prior.end).days <= 105


def quarter_series(store, instrument: Issuer, now: datetime, *, disabled=False,
                   batch: FeedBatch | None = None) -> QuarterSeries:
    source = ISSUERS[instrument]
    result = QuarterSeries(instrument=instrument, anchor=None, rows=[], gaps=[], continuous=False, remaining=0)
    if source not in HISTORY_SOURCES or (store.read_only and store.path and not store.path.is_file()):
        return result
    if batch is None:
        with store.connect() as db:
            db.execute("BEGIN")
            return quarter_series(store, instrument, now, disabled=disabled, batch=FeedBatch(store, db, now))
    result.remaining = batch.usage(source).remaining
    _, lead = batch.get(store, source, now)
    if not lead.batch or not lead.fetchedAt:
        return result
    end = quarter_anchor(source, lead.batch.facts)
    first = end and comparison(instrument, end, lead.batch.facts, lead.fetchedAt)
    if not first:
        return result
    result.anchor = end
    result.rows.append(first)
    pause = batch.pauses.get(source)
    facts_by_period = {end: lead.batch.facts}
    for period in prior_ends(end):
        _, record = batch.get(store, quarter_key(source, period), now)
        found = None
        if record.batch and record.fetchedAt:
            found = comparison(instrument, period, record.batch.facts, record.fetchedAt)
            if found:
                found.imported = record.batch.historicalImport
                found.extracted = record.batch.historicalExtract
                facts_by_period[period] = record.batch.facts
        for backup in (lead.batch.previous, lead.batch.appleBase):
            if not found and backup and backup.fetchedAt <= now:
                found = comparison(instrument, period, backup.facts, backup.fetchedAt)
                if found:
                    facts_by_period[period] = backup.facts
                    if backup is lead.batch.appleBase:
                        found.imported = lead.batch.appleBaseImported
        if found:
            result.rows.append(found)
            continue
        if source == "micron_ir" and period not in MICRON_ARCHIVE:
            result.gaps.append(QuarterGap(period=period, url=None, status="unlisted", nextAttempt=None))
            continue
        retry = max((stamp for stamp in (record.nextAttempt, pause) if stamp and stamp > now), default=None)
        if disabled or store.read_only or lead.state == "refreshing":
            state = "disabled"
        elif retry:
            state = "cooldown"
        elif result.remaining < 1:
            state = "quota"
        elif record.batch:
            state = "invalid"
        else:
            state = "ready"
        result.gaps.append(QuarterGap(period=period, url=quarter_document(source, period)[0],
                                      nextAttempt=retry, status=state))
    # The oldest quarter may need a fifth, already retained YTD release.
    # Never offer an extra download just for this calculation.
    for row in result.rows:
        earlier = next(prior_ends(row.period, 1))
        base = facts_by_period.get(earlier)
        if source == "apple_ir" and row.period.month != 12 and not base and not result.gaps:
            _, pre = batch.get(store, quarter_key(source, earlier), now)
            if pre.batch and pre.fetchedAt and comparison(instrument, earlier, pre.batch.facts, pre.fetchedAt):
                base = pre.batch.facts
        row.cash = _cash_pair(row, facts_by_period[row.period], base, now.date())
    result.continuous = _continuous(result.rows)
    if result.continuous and source == "apple_ir" and end.month == 9:
        result.annualConflict = _apple_annual_conflict(result.rows, lead.batch.facts)
        result.continuous = not result.annualConflict
    return result
