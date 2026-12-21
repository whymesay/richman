from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from json import dumps
from math import isfinite
from sqlite3 import Connection
from threading import Lock
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field, computed_field

from .credentials import CredentialProvider
from .market import NEW_YORK
from .models import Instrument, UtcDatetime
from .research_earnings_free import ALPHA_EARNINGS, FINNHUB_EARNINGS, collect_alpha_earnings, collect_finnhub_earnings
from .research_earnings_issuer import ISSUER_EARNINGS_INSTRUMENTS, collect_issuer_earnings
from .research_earnings_source import MASSIVE_EARNINGS, EarningsRecord, collect_earnings
from .research_earnings_study import EarningsSurpriseEvent
from .provider_permissions import PermissionGate

if TYPE_CHECKING:
    from .research_store import ResearchStore


EARNINGS_SCHEMA = """
CREATE TABLE IF NOT EXISTS earnings_record (
    id TEXT PRIMARY KEY, instrument_id TEXT NOT NULL, report_date TEXT NOT NULL,
    visible INTEGER NOT NULL, data TEXT NOT NULL, result_seen INTEGER NOT NULL,
    actual_observed TEXT, actual_data TEXT
);
CREATE INDEX IF NOT EXISTS earnings_record_date ON earnings_record(report_date, instrument_id);
CREATE TABLE IF NOT EXISTS earnings_estimate (
    id TEXT NOT NULL REFERENCES earnings_record(id), observed TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY (id, observed)
);
CREATE TABLE IF NOT EXISTS earnings_early_eps (
    id TEXT NOT NULL REFERENCES earnings_record(id), eps REAL NOT NULL,
    PRIMARY KEY (id, eps)
);
CREATE TABLE IF NOT EXISTS earnings_revenue (
    id TEXT NOT NULL REFERENCES earnings_record(id), release TEXT NOT NULL,
    observed TEXT NOT NULL, amount REAL NOT NULL, PRIMARY KEY (id, release)
);
CREATE TABLE IF NOT EXISTS earnings_collection (
    source TEXT PRIMARY KEY, checked TEXT NOT NULL, status TEXT NOT NULL
);
"""

EarningsStatus = Literal["not_configured", "ok", "access_denied", "rate_limited", "unavailable", "demo"]
EarningsSource = Literal["issuer", "alpha_vantage:earnings", "finnhub:earnings", "massive:benzinga"]
_RECENT_DAYS = 14
_UPCOMING_DAYS = 45
_ALPHA_REFRESH_INTERVAL = timedelta(hours=2)


class EarningsEstimate(BaseModel):
    capturedAt: UtcDatetime
    eps: float | None
    revenue: float | None


def _change_pct(new: float | None, base: float | None) -> float | None:
    if new is None or not base:
        return None
    change = (new - base) / abs(base) * 100
    return change if isfinite(change) else None


class EarningsComparison(BaseModel):
    epsSurprisePct: float | None
    revenueSurprisePct: float | None
    epsRevisionPct: float | None
    revenueRevisionPct: float | None


class EarningsCalendarRow(EarningsRecord):
    actualAvailableAt: UtcDatetime | None
    estimate: EarningsEstimate | None
    estimateHistory: list[EarningsEstimate]

    @computed_field
    @property
    def comparison(self) -> EarningsComparison:
        # Use only matched snapshots, never the vendor's mutable current estimate.
        latest = self.estimate
        first = self.estimateHistory[-1] if len(self.estimateHistory) > 1 else None
        comparable = bool(self.confirmed and self.currency and self.fiscalYear and self.fiscalPeriod)
        eps = latest.eps if latest and comparable and self.epsMethod else None
        revenue = latest.revenue if latest and comparable else None
        return EarningsComparison(
            epsSurprisePct=_change_pct(self.actualEps if self.actualAvailableAt else None, eps),
            revenueSurprisePct=_change_pct(self.actualRevenue, revenue),
            epsRevisionPct=_change_pct(eps, first.eps if first else None),
            revenueRevisionPct=_change_pct(revenue, first.revenue if first else None),
        )


class EarningsSourceCheck(BaseModel):
    source: EarningsSource
    checkedAt: UtcDatetime | None
    status: EarningsStatus


class EarningsCalendar(BaseModel):
    status: EarningsStatus
    checkedAt: UtcDatetime | None
    rows: list[EarningsCalendarRow]
    sources: list[EarningsSourceCheck] = Field(default_factory=list)


def _east_day(at: datetime) -> date:
    return at.astimezone(NEW_YORK).date()


def _stamp(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="microseconds")


def _basis(row: EarningsRecord) -> tuple[str, int | None, str | None, str | None, str | None, date | None]:
    return row.instrumentId, row.fiscalYear, row.fiscalPeriod, row.epsMethod, row.currency, row.fiscalDateEnding


def _release(row: EarningsRecord) -> str:
    return dumps((row.date, *_basis(row)), default=str, separators=(",", ":"))


def _estimate_changed(old: EarningsRecord, new: EarningsRecord) -> bool:
    return (_basis(old), old.date, old.estimatedEps, old.estimatedRevenue) != (
        _basis(new), new.date, new.estimatedEps, new.estimatedRevenue,
    )


def _actual_is_dated(row: EarningsRecord, now: datetime) -> bool:
    if row.source == FINNHUB_EARNINGS:
        return row.confirmed and row.confirmationUrl is not None and row.date <= _east_day(now)
    updated = row.vendorUpdatedAt
    return row.confirmed and updated is not None and updated <= now and _east_day(updated) >= row.date


def _confirm_estimates(rows: list[EarningsRecord], confirmations: list[EarningsRecord]) -> list[EarningsRecord]:
    company_days = {(row.instrumentId, row.date): row for row in confirmations if row.confirmed and row.confirmationUrl}
    confirmed = []
    for row in rows:
        issuer = company_days.get((row.instrumentId, row.date))
        if issuer is None or (issuer.fiscalPeriod and row.fiscalPeriod and issuer.fiscalPeriod != row.fiscalPeriod):
            continue
        if issuer.fiscalYear and row.fiscalYear and issuer.fiscalYear != row.fiscalYear:
            continue
        confirmed.append(row.model_copy(update={
            "confirmed": True, "confirmationUrl": issuer.confirmationUrl,
            "scheduledTime": issuer.scheduledTime, "fiscalPeriod": row.fiscalPeriod or issuer.fiscalPeriod,
            "fiscalYear": row.fiscalYear or issuer.fiscalYear,
        }))
    return confirmed


def _calendar_row(
    row: EarningsRecord, actual: EarningsRecord | None, actual_at: datetime | None,
    estimates: list[tuple[datetime, EarningsRecord]], now: datetime,
    first_revenue: tuple[str, float] | None = None,
) -> EarningsCalendarRow:
    if actual is not None and (row.date != actual.date or _basis(row) != _basis(actual)):
        actual, actual_at = None, None
    history = [EarningsEstimate(capturedAt=at, eps=estimate.estimatedEps, revenue=estimate.estimatedRevenue)
               for at, estimate in estimates if _basis(estimate) == _basis(row)
               and at <= now and _east_day(at) < row.date and (actual_at is None or at < actual_at)]
    data = row.model_dump(exclude={"actualEps", "actualRevenue"})
    # Older archives only have the EPS snapshot and the latest provider row.
    revenue = actual.actualRevenue if actual else None
    if first_revenue is not None:
        observed, amount = first_revenue
        received = datetime.fromisoformat(observed)
        if received <= now and (revenue is None or actual_at is None or received < actual_at):
            revenue = amount
    elif revenue is None and _actual_is_dated(row, now):
        revenue = row.actualRevenue
    return EarningsCalendarRow(**data, actualEps=actual.actualEps if actual else None,
                               actualRevenue=revenue, actualAvailableAt=actual_at,
                               estimate=history[0] if history else None, estimateHistory=history)


class EarningsArchive:
    def __init__(
        self, store: "ResearchStore", credential: Callable[[CredentialProvider], str], instruments: Callable[[], list[Instrument]],
        clock: Callable[[], datetime], *, demo: bool,
    ) -> None:
        self.store = store
        self.credential = credential
        self.instruments = instruments
        self.clock = clock
        self.demo = demo
        self._refresh_lock = Lock()
        self._permissions = {"finnhub": PermissionGate(), "alpha_vantage": PermissionGate()}
        self._permission_keys: dict[str, str] = {}

    def _permission_gate(self, provider: str, key: str) -> PermissionGate:
        if self._permission_keys.get(provider) != key:
            self._permission_keys[provider] = key
            self._permissions[provider] = PermissionGate()
        return self._permissions[provider]

    def refresh(self) -> None:
        if self.demo:
            return
        with self._refresh_lock:
            now = self.clock()
            today = _east_day(now)
            start, end = today - timedelta(days=_RECENT_DAYS), today + timedelta(days=_UPCOMING_DAYS)
            instruments = self.instruments()
            issuer_targets = [item for item in instruments if item.id in ISSUER_EARNINGS_INSTRUMENTS]
            confirmations, verified_ids = collect_issuer_earnings(issuer_targets, start, end, now) if issuer_targets else ([], set())
            if issuer_targets:
                issuer_status = "ok" if len(verified_ids) == len(issuer_targets) else "unavailable"
                self._save("issuer", confirmations, issuer_status, self.clock(), start, end, sorted(verified_ids))

            free_keys = self.credential("finnhub"), self.credential("alpha_vantage")
            if any(free_keys) and issuer_targets:
                self._refresh_estimates(free_keys, issuer_targets, confirmations, verified_ids, start, end, now)
            elif api_key := self.credential("massive"):
                records, status = collect_earnings(api_key, instruments, start, end)
                if self.credential("massive") == api_key:
                    self._save(MASSIVE_EARNINGS, records, status, self.clock(), start, end, [item.id for item in instruments])

    def _refresh_estimates(
        self, keys: tuple[str, str], issuer_targets: list[Instrument], confirmed: list[EarningsRecord], verified_ids: set[str],
        start: date, end: date, now: datetime,
    ) -> None:
        eligible = [item for item in issuer_targets if item.id in verified_ids]
        dated = {row.instrumentId for row in confirmed}
        tickers = [item for item in eligible if item.id in dated]
        finnhub_key, alpha_key = keys
        if finnhub_key:
            records, status = (collect_finnhub_earnings(
                finnhub_key, tickers, start, end, permissions=self._permission_gate("finnhub", finnhub_key),
            ) if eligible else ([], "unavailable"))
            if self.credential("finnhub") == finnhub_key:
                self._save(FINNHUB_EARNINGS, _confirm_estimates(records, confirmed), status, self.clock(), start, end, sorted(verified_ids))
        if alpha_key and self._alpha_due(now):
            records, status = (collect_alpha_earnings(
                alpha_key, tickers, start, end, permissions=self._permission_gate("alpha_vantage", alpha_key),
            ) if eligible else ([], "unavailable"))
            if self.credential("alpha_vantage") == alpha_key:
                self._save(ALPHA_EARNINGS, _confirm_estimates(records, confirmed), status, self.clock(), start, end, sorted(verified_ids))

    def _alpha_due(self, now: datetime) -> bool:
        with self.store.connect() as db:
            row = db.execute("SELECT checked FROM earnings_collection WHERE source = ?", (ALPHA_EARNINGS,)).fetchone()
        return row is None or now - datetime.fromisoformat(row[0]) >= _ALPHA_REFRESH_INTERVAL

    def _save(
        self, source: EarningsSource, records: list[EarningsRecord], status: EarningsStatus, at: datetime, start: date, end: date,
        instruments: list[str],
    ) -> None:
        observed = _stamp(at)
        today = _east_day(at)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            checked = db.execute("SELECT checked FROM earnings_collection WHERE source = ?", (source,)).fetchone()
            if checked is not None and checked[0] >= observed:
                return
            db.execute("INSERT INTO earnings_collection VALUES (?, ?, ?) ON CONFLICT(source) DO UPDATE SET checked=excluded.checked, status=excluded.status",
                       (source, observed, status))
            if (status != "ok" and source != "issuer") or not instruments:
                return
            for row in records:
                self._save_record(db, row, at, today, observed)
            placeholders = ",".join("?" for _ in instruments)
            present = ",".join("?" for _ in records) or "NULL"
            # Reconcile complete snapshots. A temporary upstream error keeps calendar rows intact.
            reconcile_from = max(start, today) if source in ("issuer", ALPHA_EARNINGS) else start
            db.execute(f"""
                UPDATE earnings_record SET visible = 0
                WHERE report_date BETWEEN ? AND ? AND instrument_id IN ({placeholders})
                  AND json_extract(data, '$.source') = ?
                  AND actual_observed IS NULL AND (? = 0 OR id NOT IN ({present}))
            """, (reconcile_from.isoformat(), end.isoformat(), *instruments, source, len(records), *(row.id for row in records)))

    def _save_record(self, db: Connection, row: EarningsRecord, at: datetime, today: date, observed: str) -> None:
        data = row.model_dump_json()
        prior = db.execute("SELECT data, result_seen, actual_observed FROM earnings_record WHERE id = ?", (row.id,)).fetchone()
        if prior is not None:
            previous = EarningsRecord.model_validate_json(prior[0])
            updated = previous.vendorUpdatedAt
            if updated is not None and (row.vendorUpdatedAt is None or row.vendorUpdatedAt < updated
                                        or (row.vendorUpdatedAt == updated and row != previous)):
                return
            # Preserve each unqualified Finnhub value before replacing the latest row, including on upgrade.
            if previous.source == FINNHUB_EARNINGS and previous.actualEps is not None and prior[2] is None:
                db.execute("INSERT OR IGNORE INTO earnings_early_eps VALUES (?, ?)", (row.id, previous.actualEps))
        dated = _actual_is_dated(row, at)
        actual = row.actualEps is not None and dated
        if actual and row.source == FINNHUB_EARNINGS:
            actual = db.execute("SELECT 1 FROM earnings_early_eps WHERE id = ? AND eps = ?",
                                (row.id, row.actualEps)).fetchone() is None
        result_seen = row.actualEps is not None or row.actualRevenue is not None or bool(prior and prior[1])
        db.execute("""
            INSERT INTO earnings_record VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET report_date=excluded.report_date,
                visible=excluded.visible, data=excluded.data, result_seen=excluded.result_seen,
                actual_observed=COALESCE(earnings_record.actual_observed, excluded.actual_observed),
                actual_data=COALESCE(earnings_record.actual_data, excluded.actual_data)
        """, (row.id, row.instrumentId, row.date.isoformat(), row.confirmed, data, result_seen,
              observed if actual else None, data if actual else None))
        if dated and row.actualRevenue is not None:
            db.execute("INSERT OR IGNORE INTO earnings_revenue VALUES (?, ?, ?, ?)",
                       (row.id, _release(row), observed, row.actualRevenue))
        if (not row.confirmed or row.date <= today or result_seen
                or (row.vendorUpdatedAt is not None and row.vendorUpdatedAt > at)):
            return
        last = db.execute("SELECT data FROM earnings_estimate WHERE id = ? ORDER BY observed DESC LIMIT 1", (row.id,)).fetchone()
        if last is None and row.estimatedEps is None and row.estimatedRevenue is None:
            return
        if last is None or _estimate_changed(EarningsRecord.model_validate_json(last[0]), row):
            db.execute("INSERT INTO earnings_estimate VALUES (?, ?, ?)", (row.id, observed, data))

    def calendar(self, start: date | None = None, end: date | None = None, instrument: str | None = None) -> EarningsCalendar:
        now = self.clock()
        today = _east_day(now)
        if start is None and end is None:
            start, end = today - timedelta(days=_RECENT_DAYS), today + timedelta(days=_UPCOMING_DAYS)
        if self.demo:
            rows = [row for row in _demo_rows(now) if (start is None or start <= row.date) and (end is None or row.date <= end)
                    and (instrument is None or row.instrumentId == instrument)]
            return EarningsCalendar(status="demo", checkedAt=now, rows=rows)
        with self.store.connect() as db:
            db.execute("BEGIN")
            checks = {source: (datetime.fromisoformat(at), status)
                      for source, at, status in db.execute("SELECT source, checked, status FROM earnings_collection")}
            rows = self._read_rows(db, instrument, start, end, now, calendar=True)
        company_days = {(row.instrumentId, row.date) for row in rows if row.source == "issuer"}
        rows = [row for row in rows if row.source not in (FINNHUB_EARNINGS, ALPHA_EARNINGS)
                or row.actualAvailableAt is not None or (row.instrumentId, row.date) in company_days]
        quoted_days = {(row.instrumentId, row.date) for row in rows if row.source in (FINNHUB_EARNINGS, ALPHA_EARNINGS)}
        rows = [row for row in rows if row.source != "issuer" or (row.instrumentId, row.date) not in quoted_days]

        issuer_enabled = any(item.id in ISSUER_EARNINGS_INSTRUMENTS for item in self.instruments())
        finn_enabled = issuer_enabled and bool(self.credential("finnhub"))
        alpha_enabled = issuer_enabled and bool(self.credential("alpha_vantage"))
        enabled = {
            FINNHUB_EARNINGS: finn_enabled, ALPHA_EARNINGS: alpha_enabled,
            MASSIVE_EARNINGS: not (finn_enabled or alpha_enabled) and bool(self.credential("massive")),
            "issuer": issuer_enabled,
        }
        sources = []
        for source, active in enabled.items():
            checked_at, status = checks.get(source, (None, "unavailable"))
            sources.append(EarningsSourceCheck(source=source, checkedAt=checked_at, status=status if active else "not_configured"))
        primary = next((item for item in sources if enabled[item.source]), None)
        return EarningsCalendar(status=primary.status if primary else "not_configured",
                                checkedAt=primary.checkedAt if primary else None, rows=rows, sources=sources)

    def _read_rows(
        self, db: Connection, instrument: str | None, start: date | None, end: date | None, now: datetime, *, calendar: bool,
    ) -> list[EarningsCalendarRow]:
        date_field = "report_date" if calendar else "json_extract(actual_data, '$.date')"
        visibility = "visible = 1" if calendar else "actual_observed IS NOT NULL AND actual_observed <= ?"
        first, last = start.isoformat() if start else None, end.isoformat() if end else None
        filters = (instrument, instrument, first, first, last, last)
        records = db.execute(f"""
            SELECT id, data, actual_data, actual_observed FROM earnings_record
            WHERE {visibility} AND (? IS NULL OR instrument_id = ?)
              AND (? IS NULL OR {date_field} >= ?) AND (? IS NULL OR {date_field} <= ?)
            ORDER BY {date_field}, instrument_id, id
        """, filters if calendar else (_stamp(now), *filters))
        rows = []
        for record_id, data, actual, observed in records:
            actual_at = datetime.fromisoformat(observed) if observed else None
            known_actual = EarningsRecord.model_validate_json(actual) if actual_at and actual_at <= now else None
            row = known_actual if not calendar and known_actual else EarningsRecord.model_validate_json(data)
            estimates = [(datetime.fromisoformat(at), EarningsRecord.model_validate_json(value)) for at, value in db.execute(
                "SELECT observed, data FROM earnings_estimate WHERE id = ? AND observed <= ? ORDER BY observed DESC",
                (record_id, _stamp(now)),
            )]
            revenue = db.execute("SELECT observed, amount FROM earnings_revenue WHERE id = ? AND release = ?",
                                 (record_id, _release(row))).fetchone() if calendar else None
            rows.append(_calendar_row(row, known_actual, actual_at if known_actual else None, estimates, now, revenue))
        return rows

    def study_events(self, instrument: str) -> list[EarningsSurpriseEvent]:
        now = self.clock()
        if self.demo:
            rows = [row for row in _demo_rows(now) if row.instrumentId == instrument]
        else:
            with self.store.connect() as db:
                db.execute("BEGIN")
                rows = self._read_rows(db, instrument, None, None, now, calendar=False)
        events = []
        for row in rows:
            if row.actualEps is None or row.actualAvailableAt is None or row.fiscalPeriod not in ("Q1", "Q2", "Q3", "Q4"):
                continue
            estimate = row.estimate if row.fiscalYear is not None and row.epsMethod and row.currency else None
            events.append(EarningsSurpriseEvent(
                id=row.id, instrumentId=row.instrumentId, reportDate=row.date, actualAvailableAt=row.actualAvailableAt,
                actualEps=row.actualEps, estimateEps=estimate.eps if estimate else None,
                estimateCapturedAt=estimate.capturedAt if estimate else None, fiscalYear=row.fiscalYear,
                fiscalPeriod=row.fiscalPeriod, epsMethod=row.epsMethod, currency=row.currency,
                actualSourceUrl=row.sourceUrl, estimateSourceUrl=row.sourceUrl if estimate else None, demo=self.demo,
            ))
        return events


def _demo_rows(now: datetime) -> list[EarningsCalendarRow]:
    rows = []
    today = _east_day(now)
    for period, day, eps in (("Q1", date(2026, 2, 3), 1.18), ("Q2", date(2026, 5, 5), 0.92),
                             ("Q3", date(2026, 8, 4), 1.06), ("Q4", date(2026, 11, 3), 0.84),
                             ("Q1", today + timedelta(days=9), None)):
        actual_at = datetime.combine(day, time(16, 25), NEW_YORK).astimezone(UTC) if eps is not None else None
        if actual_at and actual_at > now:
            continue
        capture = datetime.combine(day - timedelta(days=2), time(12), NEW_YORK).astimezone(UTC) if actual_at else now
        record = EarningsRecord(
            id=f"demo-earnings-aapl-{day}", instrumentId="XNAS:AAPL", symbol="AAPL", date=day, scheduledTime="16:15:00",
            confirmed=True, fiscalYear=2026 if eps is not None else 2027, fiscalPeriod=period, currency="USD", epsMethod="adj",
            estimatedEps=1.0, estimatedRevenue=100_000_000_000, actualEps=None, actualRevenue=None,
            vendorUpdatedAt=None, source="demo", sourceUrl=None,
        )
        actual = record.model_copy(update={
            "actualEps": eps, "actualRevenue": {"Q1": 106, "Q2": 102, "Q3": 99, "Q4": 96}[period] * 1_000_000_000,
        }) if actual_at else None
        earlier = record.model_copy(update={"estimatedEps": 0.98, "estimatedRevenue": 101_000_000_000})
        rows.append(_calendar_row(record, actual, actual_at, [(capture, record), (capture - timedelta(days=3), earlier)], now))
    return rows
