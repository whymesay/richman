"""On-demand, bounded public evidence for the research desk. No model access here."""

import csv
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from email.utils import format_datetime, parsedate_to_datetime
from functools import partial
from hashlib import sha256
from io import StringIO
from itertools import pairwise
import json
from math import isfinite
from os import getenv
import re
from typing import Literal, NamedTuple
from uuid import uuid4
from xml.etree import ElementTree as ET

from pydantic import BaseModel, FiniteFloat, PrivateAttr, computed_field

from .market import NEW_YORK
from .models import UtcDatetime
from .research_apple_cash import reconcile as apple_cash
from .research_apple import apple_periods, apple_url
from .research_balance import Balance, Pair, optional_balance, valid_periods
from .research_cftc import CFTC_API, CFTC_QUERY, CFTC_SOURCE, CONTRACTS, FuturesSeries, PositionWindow, adjacent_reports, parse_positions
from .research_etf import URL as ETF_URL, EtfQuarter, etf_rows, parse_etf
from .research_fomc import FOMC_URL, MeetingWindow, PolicyDecision, parse_decision, statement_days, statement_url
from .research_micron import ARCHIVE as MICRON_ARCHIVE, DIRECTORY, CashColumn, HalfCash, PriorQuarter, latest_release, parse_micron, release_period
from .research_microsoft import Quarter, latest_quarter, parse_statements
from . import research_nvidia as nvidia
from .research_months import MonthlyLevel, calendar_months, verified_months
from .research_metering import data_meter_ok
from .research_limits import INITIAL, InvalidLimits, ceiling, read_limits
from .research_rates import TreasuryDay
from .research_share_rows import ShareRow
from .research_reserves import URL as RESERVE_URL, ReserveWeek, parse_weeks, reserve_rows
from .research_tic import TIC_URL, TicMonth, parse_tic, valid_history as valid_tic_history
from .research_sources import (
    MacroPoint, _client, _fetch as _fetch_document, _iso_date,
    _sec_archive, _sec_companies, _valid_sec_agent,
)


_fetch = partial(_fetch_document, allow_gzip=True)


PUBLIC_SCHEMA = """
CREATE TABLE IF NOT EXISTS public_budget_limits (
    id INTEGER PRIMARY KEY CHECK(id=1),
    settings TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS public_request_usage (
    day TEXT NOT NULL,
    source_key TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    body_bytes INTEGER NOT NULL,
    PRIMARY KEY (day, source_key)
);
CREATE TABLE IF NOT EXISTS public_request_hold (
    token TEXT PRIMARY KEY,
    day TEXT NOT NULL,
    expires TEXT NOT NULL,
    remaining INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS public_source_pause (
    provider TEXT PRIMARY KEY,
    retry_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS public_research_feed (
    source_key TEXT PRIMARY KEY,
    attempted TEXT NOT NULL,
    next_attempt TEXT NOT NULL,
    state TEXT NOT NULL,
    fetched TEXT,
    data TEXT
);
"""
TREASURY_URL = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
_TENORS = {"BC_3MONTH": "3 个月", "BC_2YEAR": "2 年", "BC_5YEAR": "5 年", "BC_10YEAR": "10 年", "BC_30YEAR": "30 年"}
_CONCEPTS = {
    "RevenueFromContractWithCustomerExcludingAssessedTax": "营业收入",
    "Revenues": "营业收入",
    "GrossProfit": "毛利润",
    "OperatingIncomeLoss": "营业利润",
    "NetIncomeLoss": "净利润",
    "NetCashProvidedByUsedInOperatingActivities": "经营现金流",
    "PaymentsToAcquirePropertyPlantAndEquipment": "购置固定资产支出",
}
FeedState = Literal["empty", "refreshing", "ok", "unavailable"]


class PublicUsage(BaseModel):
    _revision: str = PrivateAttr(default=INITIAL)
    ledgerValid: bool = True
    dailyLimit: int
    requestsToday: int
    sourceRequestsToday: int
    pendingRequests: int = 0
    monthlyLimit: int | None = None
    requestsThisMonth: int = 0
    pendingThisMonth: int = 0
    bodyBytesToday: int
    minRequests: int = 0
    maxRequests: int = 0

    @computed_field
    @property
    def remaining(self) -> int:
        if not self.ledgerValid:
            return 0
        available = self.dailyLimit - self.requestsToday - self.pendingRequests
        if self.monthlyLimit is not None:
            available = min(available, self.monthlyLimit - self.requestsThisMonth - self.pendingThisMonth)
        return max(0, available)


def download_range(source: str) -> tuple[int, int]:
    """Requests for a complete refresh, excluding failed or interrupted attempts."""
    if source in ("micron_ir", "funding", "chips"):
        return 2, 2  # paired documents
    if source in ("microsoft_ir", "apple_ir", "nvidia_ir"):
        return 1, 2  # previous quarter only if the current quarter is unavailable
    return 1, 1


def _request_limit() -> int:
    raw = getenv("RICHMAN_PUBLIC_REQUESTS_PER_DAY", "24").strip()
    return int(raw) if re.fullmatch(r"[0-9]{1,4}", raw) and int(raw) <= 1000 else 0


def _month_request_limit() -> int | None:
    raw = getenv("RICHMAN_PUBLIC_REQUESTS_PER_MONTH")
    if raw is None:
        return None
    value = raw.strip()
    return int(value) if re.fullmatch(r"[0-9]{1,5}", value) and int(value) <= 31000 else 0


def _usage_snapshot(db, source_key: str, now: datetime, *, legacy: bool = False) -> PublicUsage:
    """Shared by preview and debit. The caller holds a read or immediate transaction."""
    now = now.astimezone(UTC)
    day, first = now.date().isoformat(), now.date().replace(day=1).isoformat()
    try:
        policy = read_limits(db)
    except InvalidLimits:
        policy = None
    if policy is None or not data_meter_ok(db, now.date().replace(day=1)):
        return PublicUsage(ledgerValid=False, dailyLimit=0, monthlyLimit=0,
                           requestsToday=0, sourceRequestsToday=0, bodyBytesToday=0)
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")} if legacy else set()
    pending = pending_month = used = used_month = source = size = 0
    if not legacy or "public_request_hold" in tables:
        pending, pending_month = db.execute("""
            SELECT COALESCE(sum(remaining) FILTER (WHERE day=?),0), COALESCE(sum(remaining),0)
            FROM public_request_hold WHERE day BETWEEN ? AND ? AND expires>?
        """, (day, first, day, now.isoformat())).fetchone()
    if not legacy or "public_request_usage" in tables:
        used, used_month, source, size = db.execute("""
            SELECT COALESCE(sum(attempts) FILTER (WHERE day=?),0), COALESCE(sum(attempts),0),
                   COALESCE(sum(attempts) FILTER (WHERE day=? AND source_key=?),0),
                   COALESCE(sum(body_bytes) FILTER (WHERE day=?),0)
            FROM public_request_usage WHERE day BETWEEN ? AND ?
        """, (day, day, source_key, day, first, day)).fetchone()
    low, high = download_range(source_key)
    result = PublicUsage(dailyLimit=ceiling(_request_limit(), policy.limits.dailyRequests),
                         monthlyLimit=ceiling(_month_request_limit(), policy.limits.monthlyRequests),
                         requestsToday=used, sourceRequestsToday=source, requestsThisMonth=used_month,
                         pendingThisMonth=pending_month, bodyBytesToday=size, pendingRequests=pending,
                         minRequests=low, maxRequests=high)
    result._revision = policy.revision
    return result


def public_usage(store, source_key: str, now: datetime) -> PublicUsage:
    with store.connect() as db:
        db.execute("BEGIN")
        return _usage_snapshot(db, source_key, now, legacy=store.read_only)


class _QuotaReached(Exception):
    pass


class _Unchanged(Exception):
    """A previously parsed issuer document is still current."""


class DocumentValidator(BaseModel):
    url: str
    etag: str | None
    modified: str | None

    @classmethod
    def validated(cls, url, tag, modified):
        if not isinstance(tag, str) or not re.fullmatch(r'(?:W/)?"[!#-~]{1,250}"', tag):
            tag = None
        if modified:
            try:
                if len(modified) != 29 or format_datetime(parsedate_to_datetime(modified), usegmt=True) != modified:
                    modified = None
            except (TypeError, ValueError, OverflowError):
                modified = None
        if tag or modified:
            return cls(url=url, etag=tag, modified=modified or None)
        return None

    @classmethod
    def from_response(cls, response):
        return cls.validated(str(response.request.url), response.headers.get("ETag"),
                             response.headers.get("Last-Modified"))

    def confirms(self, response) -> bool:
        request = response.request
        if str(request.url) != self.url:
            return False
        if self.etag:
            # If-None-Match uses weak comparison and takes precedence over dates.
            return (request.headers.get("If-None-Match") == self.etag
                    and response.headers.get("ETag", self.etag).removeprefix("W/") == self.etag.removeprefix("W/"))
        return bool(self.modified and request.headers.get("If-Modified-Since") == self.modified
                    and response.headers.get("Last-Modified", self.modified) == self.modified)


def _provider(source: str) -> str:
    if source in ("grid", "dom"):
        return "grid"
    if source in ("h41", "fred"):
        return "fred"
    if source in ("treasury", "tips"):
        return "treasury"
    if source in ("etf", "iorb") or source.startswith("decision:"):
        return "fomc"
    return source.split(":")[0]


def _retry_at(value: str, now: datetime) -> datetime:
    """Treat a delay or an HTTP-date as a hold on new downloads, never on cached reads."""
    now = now.astimezone(UTC)
    minimum = now + timedelta(minutes=15)
    try:
        if re.fullmatch(r"[0-9]{1,10}", value):
            stamp = now + timedelta(seconds=int(value))
        else:
            stamp = parsedate_to_datetime(value)
            if stamp.tzinfo is None:
                return minimum
            stamp = stamp.astimezone(UTC)
        return max(minimum, min(stamp, now + timedelta(days=7)))
    except (ValueError, OverflowError, TypeError, IndexError):
        return minimum


def _pauses(db, now: datetime) -> dict[str, datetime]:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='public_source_pause'").fetchone():
        return {}
    result = {}
    for provider, value in db.execute("SELECT provider,retry_at FROM public_source_pause"):
        try:
            until = datetime.fromisoformat(value)
            if until.tzinfo and now < until <= now + timedelta(days=7):
                result[provider] = until
        except (ValueError, TypeError):
            continue
    return result


class _Meter:
    """Debit each individual HTTP attempt, including secondary requests, before network I/O."""
    def __init__(self, store, source_key: str, now: datetime, validator: DocumentValidator | None = None,
                 *, single_document: bool = False, on_request=None):
        self.store = store
        self.source = source_key
        self.provider = _provider(source_key)
        self.now = now
        self.day = now.astimezone(UTC).date().isoformat()
        self.responses = []
        self.attempts = 0
        self.reserve_maximum = False
        self.token = uuid4().hex
        self.single_document = single_document
        self.on_request = on_request
        self.validator = validator and DocumentValidator.validated(validator.url, validator.etag, validator.modified)

    def before_request(self, request):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if self.provider in _pauses(db, self.now):
                raise _QuotaReached
            low, high = download_range(self.source)
            if self.attempts >= (1 if self.single_document else high):
                raise _QuotaReached
            required = 1 if self.attempts or self.single_document else high if self.reserve_maximum else low
            # Atomically turn a held follow-up into a real attempt. Other providers
            # cannot consume the last slot between an issuer directory and its release.
            now = self.now.astimezone(UTC)
            db.execute("DELETE FROM public_request_hold WHERE expires<=? OR token=?", (now.isoformat(), self.token))
            if _usage_snapshot(db, self.source, now).remaining < required:
                raise _QuotaReached
            if self.on_request:
                self.on_request(db)
            if required > 1:
                db.execute("INSERT INTO public_request_hold(token,day,expires,remaining) VALUES(?,?,?,?)",
                           (self.token, self.day, (now + timedelta(minutes=2)).isoformat(), required - 1))
            db.execute("""
                INSERT INTO public_request_usage(day,source_key,attempts,body_bytes) VALUES(?,?,1,0)
                ON CONFLICT(day,source_key) DO UPDATE SET attempts=attempts+1
            """, (self.day, self.source))
        self.attempts += 1
        if self.validator and str(request.url) == self.validator.url:
            if self.validator.etag:
                request.headers["If-None-Match"] = self.validator.etag
            if self.validator.modified:
                request.headers["If-Modified-Since"] = self.validator.modified

    def after_response(self, response):
        self.responses.append(response)
        if response.status_code in (429, 503):
            until = _retry_at(response.headers.get("Retry-After", "").strip(), self.now)
            with self.store.connect() as db:
                db.execute("""
                    INSERT INTO public_source_pause(provider, retry_at) VALUES(?,?)
                    ON CONFLICT(provider) DO UPDATE SET retry_at=max(retry_at, excluded.retry_at)
                """, (self.provider, until.isoformat()))
            # Do not try the previous quarter on a throttled issuer.
            raise _QuotaReached
        if response.status_code == 304 and self.validator and self.validator.confirms(response):
            raise _Unchanged

    def save_bytes(self, db):
        db.execute("DELETE FROM public_request_hold WHERE token=?", (self.token,))
        size = sum(response.num_bytes_downloaded for response in self.responses)
        if size:
            db.execute("UPDATE public_request_usage SET body_bytes=body_bytes+? WHERE day=? AND source_key=?",
                       (size, self.day, self.source))


class PublicFact(BaseModel):
    label: str
    value: FiniteFloat
    unit: str
    date: date
    start: date | None = None
    filed: date | None = None
    source: str
    url: str | None
    basis: str


class PublicSnapshot(BaseModel):
    fetchedAt: UtcDatetime
    facts: list[PublicFact]


class RealYieldDay(BaseModel):
    sessionDate: date
    realPct: FiniteFloat


class PublicBatch(BaseModel):
    fingerprint: str
    historicalImport: bool | None = False
    historicalExtract: bool = False
    facts: list[PublicFact]
    previous: PublicSnapshot | None = None
    balance: Pair | None = None
    revenueRange: tuple[FiniteFloat, FiniteFloat] | None = None
    balanceChecked: bool = False
    shares: tuple[ShareRow, ShareRow] | None = None
    sharesChecked: bool = False
    micronPrior: PriorQuarter | None = None
    micronCash: tuple[CashColumn, CashColumn] | None = None
    micronHalf: tuple[HalfCash, HalfCash] | None = None
    appleBase: PublicSnapshot | None = None
    appleBaseImported: bool | None = None
    appleRollAt: UtcDatetime | None = None
    previousBalance: PublicSnapshot | None = None
    months: list[MonthlyLevel] | None = None
    reserves: list[ReserveWeek] | None = None
    etf: list[EtfQuarter] | None = None
    rates: list[TreasuryDay] | None = None
    tips: list[RealYieldDay] | None = None
    meetings: list[date] | None = None
    decision: PolicyDecision | None = None
    positions: list[FuturesSeries] | None = None
    flows: list[TicMonth] | None = None
    validator: DocumentValidator | None = None


class FeedView(BaseModel):
    providerPaused: bool = False
    state: FeedState
    fetchedAt: UtcDatetime | None
    checkedAt: UtcDatetime | None
    nextAttempt: UtcDatetime | None
    batch: PublicBatch | None


class SourceOverview(BaseModel):
    state: FeedState
    latestDates: list[date]
    fetchedAt: UtcDatetime | None
    checkedAt: UtcDatetime | None
    nextAttempt: UtcDatetime | None
    minRequests: int
    maxRequests: int
    requestsToday: int
    bodyBytesToday: int


def treasury_url(year: int) -> str:
    return f"{TREASURY_URL}?data=daily_treasury_yield_curve&field_tdr_date_value={year}"


def tips_url(year: int) -> str:
    return f"{TREASURY_URL}?data=daily_treasury_real_yield_curve&field_tdr_date_value={year}"


def fomc_calendar(body: bytes, cutoff: date) -> PublicBatch:
    return PublicBatch(fingerprint=sha256(body).hexdigest(), facts=[], meetings=statement_days(body, cutoff))


def decision_key(day: date) -> str:
    return f"decision:{day:%Y%m%d}"


def load_decisions(store, windows: list[MeetingWindow], now: datetime, *, allow_refresh=False, reads=None) -> None:
    for window in windows[:3]:
        day = window.statementDate
        if day >= now.astimezone(NEW_YORK).date():
            continue
        feed = cached_feed(store, decision_key(day), reads=reads)
        if feed.batch and feed.fetchedAt and feed.fetchedAt <= now and feed.batch.decision:
            if feed.batch.decision.dateOfStatement == day:
                window.decision = feed.batch.decision
                continue
        if feed.nextAttempt and feed.nextAttempt > now:
            window.decisionRetryAt = feed.nextAttempt
        elif allow_refresh:
            window.decisionRefreshable = True


def decision_facts(decision: PolicyDecision) -> list[PublicFact]:
    day = decision.dateOfStatement
    return [PublicFact(label=label, value=value, unit=unit, date=day, source="federal_reserve",
                       url=statement_url(day), basis="FOMC 声明 · 委员会决定")
            for label, value, unit in (("联邦基金目标区间下限", decision.lowerBp / 100, "%"),
                                       ("联邦基金目标区间上限", decision.upperBp / 100, "%"),
                                       ("联邦基金目标区间调整幅度", decision.changeBp, "bp"))]


def policy_facts(windows: list[MeetingWindow]) -> list[PublicFact]:
    facts = []
    for event in windows[:3]:
        if event.decision:
            facts.extend(decision_facts(event.decision))
        for horizon, point in (("当日", event.sameDay), ("之后第 5 次完整观测", event.afterFive)):
            if not point:
                continue
            for label, amount in (("2 年期收益率", point.twoYearBp), ("10 年期收益率", point.tenYearBp),
                                  ("10 年减 2 年利差", point.spreadBp)):
                facts.append(PublicFact(
                    label=label + "变化", value=amount, unit="bp", date=point.through, start=event.baseDate,
                    filed=event.statementDate, url=treasury_url(point.through.year), source="treasury_fomc",
                    basis=f"FOMC 声明{horizon}相对声明日前一观测，含其他事件影响",
                ))
    return facts


def _treasury_xml(body: bytes, cutoff: date, title: str, tenors) -> dict[date, dict[str, Decimal]]:
    if len(body) > 1_048_576 or b"<!DOCTYPE" in body.upper():
        raise ValueError("invalid_curve")
    root = ET.fromstring(body)
    if root.findtext("{*}title") != title:
        raise ValueError("invalid_curve")
    rates = {}
    for row in root.findall("{*}entry/{*}content/{*}properties"):
        day = _iso_date(row.findtext("{*}NEW_DATE", "")[:10])
        if not day or day.year != cutoff.year or day > cutoff:
            continue
        if any(len(row.findall("{*}" + name)) > 1 for name in ("NEW_DATE", *tenors)):
            raise ValueError("ambiguous_curve")
        try:
            curve = {term: Decimal(row.findtext(f"{{*}}{term}", "")) for term in tenors}
        except InvalidOperation:
            continue
        if not all(rate.is_finite() and -20 <= rate <= 100 for rate in curve.values()):
            continue
        if day in rates and rates[day] != curve:
            raise ValueError("conflicting_curve")
        rates[day] = curve
    if not rates:
        raise ValueError("empty_curve")
    return rates


def real_curve(body: bytes, cutoff: date) -> PublicBatch:
    rates = _treasury_xml(body, cutoff, "DailyTreasuryRealYieldCurveRateData", ("TC_10YEAR",))
    history = [RealYieldDay(sessionDate=day, realPct=rates[day]["TC_10YEAR"]) for day in sorted(rates)[-121:]]
    latest = history[-1]
    fact = PublicFact(label="10 年期实际收益率", unit="%", date=latest.sessionDate, value=latest.realPct,
                      source="treasury_tips", url=tips_url(cutoff.year), basis="TIPS 实际平价收益率")
    return PublicBatch(fingerprint=sha256(body).hexdigest(), facts=[fact], tips=history)


def treasury_curve(body: bytes, cutoff: date) -> PublicBatch:
    rates = _treasury_xml(body, cutoff, "DailyTreasuryYieldCurveRateData", _TENORS)
    ordered = sorted(rates)
    current = ordered[-1]
    latest = rates[current]
    facts = []

    def add(label, value, unit, basis, start=None):
        facts.append(PublicFact(label=label, value=value, unit=unit, date=current, start=start,
                                source="treasury", url=treasury_url(cutoff.year), basis=basis))

    for term, name in _TENORS.items():
        add(f"美国{name}期国债收益率", latest[term], "%", "名义平价收益率")
    spread = latest["BC_10YEAR"] - latest["BC_2YEAR"]
    add("美债期限利差", spread * 100, "bp", "10 年减 2 年")
    history = [TreasuryDay(sessionDate=day, threeMonthPct=rates[day]["BC_3MONTH"], twoYearPct=rates[day]["BC_2YEAR"],
                           fiveYearPct=rates[day]["BC_5YEAR"], tenYearPct=rates[day]["BC_10YEAR"],
                           thirtyYearPct=rates[day]["BC_30YEAR"])
               for day in ordered[-121:]]
    return PublicBatch(fingerprint=sha256(body).hexdigest(), facts=facts + curve_changes(history), rates=history)


def curve_changes(history: list[TreasuryDay]) -> list[PublicFact]:
    """Use five consecutive intervals, possibly spanning two annual Treasury feeds."""
    window = history[-6:]
    if len(window) < 6 or not all(1 <= (b.sessionDate - a.sessionDate).days <= 5 for a, b in pairwise(window)):
        return []
    first, last = window[0], window[-1]
    short = (Decimal(str(last.twoYearPct)) - Decimal(str(first.twoYearPct))) * 100
    long = (Decimal(str(last.tenYearPct)) - Decimal(str(first.tenYearPct))) * 100
    basis = "近 5 次完整观测间隔"
    return [PublicFact(label=label, value=amount, date=last.sessionDate, start=first.sessionDate, unit="bp",
                       source="treasury", url=treasury_url(last.sessionDate.year), basis=note)
            for label, amount, note in (("2 年期收益率变动", short, basis), ("10 年期收益率变动", long, basis),
                                       ("期限利差变动", long - short, "10 年减 2 年，" + basis))]


def statement_facts(values: dict, start: date | None, end: date, filed: date | None, source: str,
                    url: str, basis: str) -> list[PublicFact]:
    result = []

    def add(label, number, unit):
        if isfinite(number):
            result.append(PublicFact(label=label, value=number, unit=unit, start=start, date=end, filed=filed,
                                     source=source, url=url, basis=basis))

    for label, value in values.items():
        if value is not None:
            add(label, value, "USD")
    revenue = values.get("营业收入")
    if revenue and revenue > 0:
        for label, ratio in (("毛利润", "毛利率"), ("营业利润", "营业利润率"), ("净利润", "净利率")):
            if values.get(label) is not None:
                add(ratio, round(values[label] / revenue * 100, 4), "%")
    cash, capex = values.get("经营现金流"), values.get("购置固定资产支出")
    if cash is not None and capex is not None and capex >= 0:
        add("自由现金流（经营现金流减购置固定资产支出）", cash - capex, "USD")
    return result


def valid_statement_math(facts: list[PublicFact]) -> bool:
    """Rebuild all supplied local calculations from the same release and period."""
    derived = {"毛利率", "营业利润率", "净利率", "自由现金流（经营现金流减购置固定资产支出）"}
    groups = {}
    for fact in facts:
        period = (fact.start, fact.date, fact.filed, fact.source, fact.url, fact.basis)
        groups.setdefault(period, {})[fact.label] = fact
    for period, rows in groups.items():
        if not derived.intersection(rows):
            continue
        inputs = {k: f.value for k, f in rows.items() if f.unit == "USD" and k not in derived}
        expected = {f.label: f for f in statement_facts(inputs, *period)}
        if any(rows[k] != expected.get(k) for k in derived.intersection(rows)):
            return False
    return True


_BALANCE_NAMES = {"microsoft_ir": "微软", "apple_ir": "苹果", "micron_ir": "美光", "nvidia_ir": "英伟达"}
_BALANCE_FIELDS = ("cash", "receivables", "inventories", "currentAssets", "currentLiabilities",
                   "assets", "liabilities", "equity")
_COMBINED = "现金、现金等价物及有价证券"


def _balance_block(balance: Balance, context: PublicFact) -> list[PublicFact]:
    source = context.source
    labels = (_COMBINED if balance.includesSecurities else "现金及现金等价物",
              "应收款项" if source == "micron_ir" else "应收账款净额", "存货", "流动资产合计", "流动负债合计",
              "资产总计", "负债合计", "权益合计")
    amounts = [(label, getattr(balance, field), "USD") for label, field in zip(labels, _BALANCE_FIELDS)]
    amounts.extend((
        ("营运资金", balance.currentAssets - balance.currentLiabilities, "USD"),
        ("流动比率", round(balance.currentAssets / balance.currentLiabilities, 4), "倍"),
        ("负债占资产比重", round(balance.liabilities / balance.assets * 100, 4), "%"),
        ("应收与存货占流动资产比重", round((balance.receivables + balance.inventories) / balance.currentAssets * 100, 4), "%"),
    ))
    return [PublicFact(label=label, value=value, unit=unit, date=balance.asOf, source=source,
                       filed=context.filed, url=context.url, basis=_BALANCE_NAMES[source] + "公告 · 期末余额 · 未审计")
            for label, value, unit in amounts]


def balance_facts(batch: PublicBatch) -> list[PublicFact]:
    if not batch.balance or not batch.facts:
        return []
    anchor = batch.facts[0]
    current, prior = batch.balance
    if (anchor.source not in _BALANCE_NAMES or anchor.date != current.asOf
            or not valid_periods(current.asOf, prior.asOf)
            or any(x.includesSecurities for x in batch.balance) and anchor.source != "nvidia_ir"
            or current.includesSecurities != prior.includesSecurities):
        return []
    return _balance_block(current, anchor) + _balance_block(prior, anchor)


def valid_balance(facts: list[PublicFact]) -> bool:
    if len(facts) != 24 or facts[0].source not in _BALANCE_NAMES:
        return False
    try:
        pair = []
        for offset in (0, 12):
            block = facts[offset:offset + 8]
            values = {key: fact.value for key, fact in zip(_BALANCE_FIELDS, block)}
            if any(value % 1_000_000 for value in values.values()):
                return False
            pair.append(Balance(asOf=block[0].date, includesSecurities=block[0].label == _COMBINED, **values))
        return balance_facts(PublicBatch(facts=[facts[0]], balance=tuple(pair), fingerprint="")) == facts
    except ValueError:
        return False


def _issuer_batch(body: bytes, facts: list[PublicFact], shares: list[ShareRow]) -> PublicBatch:
    balance = optional_balance(body, facts[0].source, facts[0].date)
    return PublicBatch(fingerprint=sha256(body).hexdigest(), facts=facts, balance=balance, balanceChecked=True,
                       shares=tuple(shares) if len(shares) == 2 else None, sharesChecked=True)


def microsoft_report(body: bytes, quarter: Quarter, cutoff: date) -> PublicBatch:
    shares = []
    published, statements = parse_statements(body, quarter, cutoff, shares=shares)
    facts = []
    for offset, values in enumerate(statements):
        year = quarter.end.year - offset
        facts.extend(statement_facts(values, quarter.start.replace(year=year), quarter.end.replace(year=year),
                                     published, "microsoft_ir", quarter.url, "微软公告 · 单季 · 未审计"))
    return _issuer_batch(body, facts, shares)


def apple_report(body: bytes, quarter: Quarter, cutoff: date) -> PublicBatch:
    facts = []
    shares = []
    for period in apple_periods(body, quarter.end, cutoff, shares=shares):
        facts.extend(statement_facts(period.values, None, period.end, None, "apple_ir",
                                     apple_url(quarter.end), period.basis))
    return _issuer_batch(body, facts, shares)


def micron_facts(url: str, published: date, periods) -> list[PublicFact]:
    facts = []
    for end, values, adjusted in periods:
        facts.extend(statement_facts(values, None, end, published, "micron_ir", url, "美光公告 · 单季 · 未审计"))
        facts.append(PublicFact(label="公司调整后自由现金流", value=adjusted, unit="USD", date=end,
                                filed=published, source="micron_ir", url=url, basis="美光公告 · 单季 · 非 GAAP · 净资本开支"))
    return facts


def micron_report(body: bytes, url: str, cutoff: date) -> PublicBatch:
    shares = []
    comparison = []
    bridge, half = [], []
    published, periods = parse_micron(body, url, cutoff, shares=shares, comparison=comparison,
                                     bridge=bridge, half=half)
    batch = _issuer_batch(body, micron_facts(url, published, periods), shares)
    from .company_forecast import issuer_range
    batch.revenueRange = issuer_range(body, url, "micron_ir", release_period(url)[1])
    batch.micronPrior = comparison[0] if comparison else None
    batch.micronCash = tuple(bridge) if len(bridge) == 2 else None
    batch.micronHalf = tuple(half) if len(half) == 2 else None
    return batch


def nvidia_report(body: bytes, quarter: nvidia.NvidiaQuarter, cutoff: date) -> PublicBatch:
    shares = []
    published, periods = nvidia.parse_nvidia(body, quarter, cutoff, shares=shares)
    facts = []
    for end, values, free in periods:
        facts.extend(statement_facts(values, None, end, published, "nvidia_ir", quarter.url, nvidia.GAAP))
        facts.append(PublicFact(label=nvidia.FREE, value=free, unit="USD", date=end, filed=published,
                                source="nvidia_ir", url=quarter.url, basis=nvidia.NON_GAAP))
    from .company_forecast import issuer_range
    batch = _issuer_batch(body, facts, shares)
    batch.revenueRange = issuer_range(body, quarter.url, "nvidia_ir", quarter.nominal_end)
    return batch


class _FilingPeriod(NamedTuple):
    horizon: str
    end: date
    filed: date
    accession: str
    start: date
    form: str

    def comparable(self, earlier) -> bool:
        start_gap = (self.start - earlier.start).days
        end_gap = (self.end - earlier.end).days
        return (self.horizon == earlier.horizon and 350 <= start_gap <= 380 and 350 <= end_gap <= 380
                and abs(start_gap - end_gap) <= 7)


def _filing_horizon(form: str, period, days: int) -> str | None:
    if form.startswith("10-K"):
        return "全年" if 350 <= days <= 380 else None
    if 77 <= days <= 105:
        return "单季"
    if period == "Q2" and 168 <= days <= 196:
        return "财年累计 6 个月"
    if period == "Q3" and 259 <= days <= 287:
        return "财年累计 9 个月"
    return None


def _filing_comparisons(filings: dict[_FilingPeriod, dict]) -> list[_FilingPeriod]:
    def select(keys):
        if not keys:
            return None
        # Select the newest disclosure first, including amendments. Never add
        # fields from the original filing to a partial restatement.
        latest = max((k.end, k.filed, k.accession) for k in keys)
        periods = [k for k in keys if (k.end, k.filed, k.accession) == latest]
        coverage = {k: sum(value is not None for value in filings[k].values()) for k in periods}
        best = [k for k in periods if coverage[k] and coverage[k] == max(coverage.values())]
        return best[0] if len(best) == 1 else None

    chosen = []
    quarter_end = max((k.end for k in filings if k.horizon == "单季"), default=None)
    for horizon in ("单季", "财年累计 6 个月", "财年累计 9 个月", "全年"):
        keys = [k for k in filings if k.horizon == horizon]
        latest = select(keys)
        if not latest or (horizon.startswith("财年累计") and latest.end != quarter_end):
            continue
        chosen.append(latest)
        matches = [k for k in keys if latest.comparable(k)]
        # Use the comparative column as presented by the issuer when available.
        prior = select([k for k in matches if k.accession == latest.accession] or matches)
        if prior:
            chosen.append(prior)
    return chosen


def company_facts(body: bytes, cik: str, cutoff: date) -> PublicBatch:
    """Pair only USD durations from the same primary filing, accession and period."""
    payload = json.loads(body)
    if not isinstance(payload, dict) or str(payload.get("cik")).zfill(10) != cik:
        raise ValueError("issuer_mismatch")
    facts = payload.get("facts")
    gaap = facts.get("us-gaap") if isinstance(facts, dict) else None
    if not isinstance(gaap, dict):
        raise ValueError("missing_gaap")
    filings = {}
    for concept, label in _CONCEPTS.items():
        item = gaap.get(concept)
        units = item.get("units") if isinstance(item, dict) else None
        rows = units.get("USD") if isinstance(units, dict) else None
        if not isinstance(rows, list):
            continue
        for row in rows[:20000]:
            if not isinstance(row, dict):
                continue
            form, accession, value = row.get("form"), row.get("accn"), row.get("val")
            if (form not in ("10-K", "10-Q", "10-K/A", "10-Q/A")
                    or not isinstance(accession, str) or not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession)
                    or type(value) not in (float, int) or not -1e18 < value < 1e18):
                continue
            start, end, filed = (_iso_date(row.get(key)) for key in ("start", "end", "filed"))
            if not start or not end or not filed or not start < end <= filed <= cutoff:
                continue
            duration = (end - start).days + 1
            horizon = _filing_horizon(form, row.get("fp"), duration)
            if not horizon:
                continue
            key = _FilingPeriod(horizon, end, filed, accession, start, form)
            fields = filings.setdefault(key, {})
            # A conflict cannot be resolved by choosing the last JSON row.
            if label in fields and fields[label] != value:
                fields[label] = None
            else:
                fields[label] = value
    result = []
    for key in _filing_comparisons(filings):
        basis = f"{key.form} · {key.horizon}"
        url = f"{_sec_archive(cik, key.accession)}{key.accession}-index.htm"
        result.extend(statement_facts(filings[key], key.start, key.end, key.filed, "sec_edgar", url, basis))
    if not result:
        raise ValueError("empty_filing")
    return PublicBatch(fingerprint=sha256(body).hexdigest(), facts=result)


def monthly_facts(series: str, rows: list[MacroPoint], cutoff: date) -> list[PublicFact]:
    """Use calendar month offsets, never the preceding non-missing observation."""
    is_cpi = series == "CPIAUCSL"
    if not is_cpi and series != "UNRATE":
        raise ValueError("unsupported_series")
    points = {}
    for row in rows:
        if row.date.day != 1 or not row.date <= row.vintageDate <= cutoff:
            continue
        if not (0 < row.value < 100000 if is_cpi else 0 <= row.value <= 100):
            continue
        if row.date in points and points[row.date] != row:
            raise ValueError("conflicting_month")
        points[row.date] = row
    if not points:
        return []
    current = max(points)
    last = points[current]
    result = []

    def add(label, value, unit, start=None):
        result.append(PublicFact(
            label=label, value=value, date=current, start=start, unit=unit, source=f"fred:{series}",
            url=f"https://fred.stlouisfed.org/series/{series}", basis="季调 · 观测月，非首发口径",
        ))

    if is_cpi:
        add("美国 CPI（季调）", last.value, "指数点")
    else:
        add("美国失业率", last.value, "%")
    for lag, name in ((1, "环比"), (3, "近三个月"), (12, "同比")):
        year, month = divmod(current.year * 12 + current.month - 1 - lag, 12)
        if year < 1:
            continue
        start = date(year, month + 1, 1)
        prior = points.get(start)
        if not prior or prior.vintageDate != last.vintageDate:
            continue
        if is_cpi:
            change = (last.value / prior.value - 1) * 100
            if isfinite(change):
                add(f"美国 CPI {name}变化", round(change, 4), "%", start)
        else:
            add(f"美国失业率{name}变化", round(last.value - prior.value, 4), "个百分点", start)
    return result


FRED_MONTHLY_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=CPIAUCSL,UNRATE"


def etf_report(body: bytes, cutoff: date) -> PublicBatch:
    updated, history = parse_etf(body, cutoff)
    return PublicBatch(fingerprint=sha256(body).hexdigest(), etf=history,
                       facts=[PublicFact(**item) for item in etf_rows(updated, history)])


def reserve_csv(body: bytes, through: date) -> PublicBatch:
    weeks = parse_weeks(body, through)
    return PublicBatch(fingerprint=sha256(body).hexdigest(), reserves=weeks,
                       facts=[PublicFact(**row) for row in reserve_rows(weeks)])


def monthly_csv(body: bytes, today: date) -> PublicBatch:
    """Current-vintage series. The fetch day is not a historical release date."""
    rows = csv.reader(StringIO(body.decode("utf-8-sig")))
    if next(rows, None) != ["observation_date", "CPIAUCSL", "UNRATE"]:
        raise ValueError("unexpected_series")
    columns = {"CPIAUCSL": [], "UNRATE": []}
    for row in rows:
        if len(row) != 3 or not (day := _iso_date(row[0])) or day.day != 1:
            raise ValueError("invalid_month")
        if day >= today.replace(day=1):
            continue
        for series, cell in zip(columns, row[1:]):
            if cell in ("", "."):
                continue
            value = float(cell)
            if not (0 < value < 100000 if series == "CPIAUCSL" else 0 <= value <= 100):
                raise ValueError("invalid_observation")
            columns[series].append(MacroPoint(date=day, vintageDate=today, value=value))
    if not all(columns.values()):
        raise ValueError("incomplete_series")
    facts = [fact for series, points in columns.items() for fact in monthly_facts(series, points, today)]
    return PublicBatch(fingerprint=sha256(body).hexdigest(), facts=facts, months=calendar_months(columns))


def futures_positions(body: bytes, today: date) -> PublicBatch:
    positions = parse_positions(body, today)
    return PublicBatch(fingerprint=sha256(body).hexdigest(), facts=_position_facts(positions), positions=positions)


def _position_facts(positions: list[FuturesSeries]) -> list[PublicFact]:
    facts = []
    for series in positions:
        latest = series.observations[-1]
        prior = series.observations[-2]

        def add(label, number, unit, basis, start=None):
            facts.append(PublicFact(
                label=f"{series.name} · {label}", value=number, unit=unit, date=latest.date, start=start,
                source=f"cftc:{series.contractCode}", url=CFTC_SOURCE, basis=f"TFF 仅期货 · {basis}",
            ))

        add("未平仓量", latest.openInterest, "张", "全部参与者")
        for field, name in (("managers", "资管机构"), ("leveraged", "杠杆资金")):
            value = getattr(latest, field)
            add(f"{name}净持仓", value, "张", "多头减空头")
            add(f"{name}净持仓占比", round(value / latest.openInterest * 100, 4), "%", "净仓除以未平仓量")
            if adjacent_reports(prior.date, latest.date):
                add(f"{name}净持仓变化", value - getattr(prior, field), "张", "相对上期", prior.date)
    return facts


def position_rate_facts(windows: list[PositionWindow], as_of: date | None) -> list[PublicFact]:
    """Never substitute a stale interval when the latest cannot be paired."""
    facts = []
    for row in windows[:3]:
        if row.tenYearBp is None or row.end != as_of:
            break
        facts.append(PublicFact(
            label="10 年期收益率变化", value=row.tenYearBp, unit="bp", start=row.start, date=row.end,
            source="treasury", url=treasury_url(row.end.year), basis="CFTC 持仓截面间名义平价收益率变化",
        ))
        for label, value, unit in (
            ("未平仓量变化", row.openInterestChange, "张"),
            ("资管机构净持仓变化", row.managersChange, "张"),
            ("资管机构净持仓占比变化", row.managersSharePp, "个百分点"),
            ("杠杆资金净持仓变化", row.leveragedChange, "张"),
            ("杠杆资金净持仓占比变化", row.leveragedSharePp, "个百分点"),
        ):
            facts.append(PublicFact(
                label=label, value=value, unit=unit, date=row.end, start=row.start, source="cftc:043602",
                url=CFTC_SOURCE, basis="美国 10 年期国债期货 · TFF 仅期货 · 净仓占比按各期未平仓量计算",
            ))
        as_of = row.start
    return facts


def international_flows(body: bytes, today: date) -> PublicBatch:
    history = parse_tic(body, today)
    return PublicBatch(fingerprint=sha256(body).hexdigest(), facts=_flow_facts(history), flows=history)


def _flow_facts(history: list[TicMonth]) -> list[PublicFact]:
    latest = history[0]
    facts = []
    for index, item in enumerate(latest.categories):
        def add(label, value, basis, start=None):
            facts.append(PublicFact(label=f"{item.name} · {label}", value=value, unit="百万美元",
                                    date=latest.month, start=start, source="treasury_tic", url=TIC_URL, basis=basis))

        add("境外净买入", item.netPurchases, "当月交易额，负值为净卖出")
        add("持仓余额", item.holdings, "月末存量")
        add("估值变化", item.valuationChange, "当月估值变动，非交易")
        if len(history) >= 3:
            add("近三月境外净买入", sum(row.categories[index].netPurchases for row in history[:3]),
                "三个连续自然月净买入合计", history[2].month)
    return facts


def _matches_history(batch: PublicBatch, cutoff: date) -> bool:
    """Check the compact evidence against the same stored observations used for charts."""
    facts = batch.facts
    if not facts:
        return True  # history-only archives
    if batch.months is not None:
        if not verified_months(batch.months, facts, cutoff):
            return False
        rebuilt = []
        for series, field in (("CPIAUCSL", "cpi"), ("UNRATE", "unemployment")):
            column = [MacroPoint(date=p.month, vintageDate=cutoff, value=getattr(p, field))
                      for p in batch.months if getattr(p, field) is not None]
            rebuilt.extend(monthly_facts(series, column, cutoff))
        if rebuilt != facts:
            return False
    if batch.rates is not None:
        rates = batch.rates
        if not rates or any(a.sessionDate >= b.sessionDate for a, b in pairwise(rates)):
            return False
        last = rates[-1]
        levels = [f for f in facts if not f.start]
        if last.sessionDate > cutoff or any(f.date != last.sessionDate for f in levels):
            return False
        values = {f.label: f.value for f in levels}
        spread = (Decimal(str(last.tenYearPct)) - Decimal(str(last.twoYearPct))) * 100
        observed = (last.threeMonthPct, last.twoYearPct, last.fiveYearPct, last.tenYearPct, last.thirtyYearPct)
        if (len(levels) != len(_TENORS) + 1 or len(values) != len(levels)
                or any(values.get(f"美国{name}期国债收益率") != rate
                       for name, rate in zip(_TENORS.values(), observed) if rate is not None)
                or values.get("美债期限利差") != float(spread)
                or [f for f in facts if f.start] != curve_changes(rates)):
            return False
    if batch.tips is not None:
        tips = batch.tips
        if (not tips or any(a.sessionDate >= b.sessionDate for a, b in pairwise(tips))
                or tips[-1].sessionDate > cutoff or len(facts) != 1
                or facts[0].date != tips[-1].sessionDate or facts[0].value != tips[-1].realPct):
            return False
    if batch.positions is not None:
        series = batch.positions
        if {s.contractCode: s.name for s in series} != {k: v[1] for k, v in CONTRACTS.items()} or len(series) != len(CONTRACTS):
            return False
        days = [p.date for p in series[0].observations]
        if (len(days) < 2 or days != sorted(set(days)) or days[-1] > cutoff
                or any([p.date for p in s.observations] != days for s in series)
                or any(max(abs(p.managers), abs(p.leveraged), abs(p.managers + p.leveraged)) > p.openInterest
                       for s in series for p in s.observations) or facts != _position_facts(series)):
            return False
    if batch.flows is not None:
        if not valid_tic_history(batch.flows, cutoff) or facts != _flow_facts(batch.flows):
            return False
    if batch.reserves is not None:
        weeks = batch.reserves
        if (not 5 <= len(weeks) <= 53 or weeks[-1].asOf > cutoff
                or any(b.asOf - a.asOf != timedelta(days=7) for a, b in pairwise(weeks))
                or facts != [PublicFact(**r) for r in reserve_rows(weeks)]):
            return False
    if batch.etf is not None:
        updated = facts[0].filed
        if (not updated or updated > cutoff or len(batch.etf) < 5
                or facts != [PublicFact(**r) for r in etf_rows(updated, batch.etf)]):
            return False
    return True


def checked_history(batch: PublicBatch, cutoff: date) -> bool:
    try:
        return _matches_history(batch, cutoff)
    except (ArithmeticError, ValueError, IndexError, KeyError):
        return False


def company_map(config) -> dict[str, str]:
    companies, invalid = _sec_companies(config.get("RICHMAN_SEC_CIKS", ""))
    return {} if invalid else {symbol: cik for cik, symbols in companies.items() for symbol in symbols}


HISTORY_SOURCES = ("microsoft_ir", "apple_ir", "nvidia_ir", "micron_ir")


def quarter_key(source: str, end: date) -> str:
    return f"{source}:quarter:{end:%Y%m%d}"


def quarter_document(source: str, end: date):
    """Resolve a nominal calendar end only to a supported official filing."""
    if source not in HISTORY_SOURCES:
        raise ValueError("unsupported_source")
    if source == "micron_ir":
        url = MICRON_ARCHIVE.get(end)
        if not url:
            raise ValueError("unlisted_quarter")
        return url, url, micron_report
    if source == "nvidia_ir":
        quarter = nvidia.latest_nvidia_quarter(end)
        if quarter.nominal_end != end:
            raise ValueError("invalid_quarter")
        return quarter.url, quarter, nvidia_report
    quarter = latest_quarter(end + timedelta(days=1))
    if quarter.end != end:
        raise ValueError("invalid_quarter")
    if source == "apple_ir":
        return apple_url(end), quarter, apple_report
    return quarter.url, quarter, microsoft_report


def quarter_anchor(source: str, facts: list[PublicFact]) -> date | None:
    if not facts or source not in HISTORY_SOURCES:
        return None
    last = max(f.date for f in facts)
    if not 1990 <= last.year < 9999:
        return None
    if source == "micron_ir":
        try:
            published, nominal, _ = release_period(facts[0].url)
        except ValueError:
            return None
        if (abs((last - nominal).days) <= 10 and 0 < (published - last).days <= 90
                and all(f.source == source and f.filed == published and f.url == facts[0].url for f in facts)):
            return nominal
        return None
    probe = last + timedelta(days=14)
    nominal = (nvidia.latest_nvidia_quarter(probe).nominal_end if source == "nvidia_ir"
               else latest_quarter(probe).end)
    if abs(nominal - last) > timedelta(days=10):
        return None
    url, _, _ = quarter_document(source, nominal)
    return nominal if all(f.source == source and f.url == url for f in facts) else None


def fetch_public(source_key: str, now: datetime, agent: str = "", *, meter: _Meter | None = None) -> PublicBatch | None:
    day = now.astimezone(NEW_YORK).date() - timedelta(days=1)
    with _client() as client:
        if meter:
            client.event_hooks["request"].append(meter.before_request)
            client.event_hooks["response"].append(meter.after_response)
        if re.fullmatch(r"(microsoft_ir|apple_ir|nvidia_ir|micron_ir):quarter:[0-9]{8}", source_key):
            source = _provider(source_key)
            end = date.fromisoformat(source_key[-8:])
            if not 1990 <= end.year or end >= day:
                raise ValueError("invalid_quarter")
            url, quarter, parse = quarter_document(source, end)
            apple = source == "apple_ir"
            result = _fetch(client, url, lambda body: parse(body, quarter, day),
                            timeout=25 if apple else 15, max_bytes=(4 if apple else 2) * 1024 * 1024)
            return result if result and quarter_anchor(source, result.facts) == end else None
        if source_key == "fomc":
            return _fetch(client, FOMC_URL, lambda body: fomc_calendar(body, day), max_bytes=524288, timeout=15)
        if re.fullmatch(r"decision:[0-9]{8}", source_key):
            stamp = date.fromisoformat(source_key[9:])
            if stamp > day:
                raise ValueError("unreleased_fed_statement")
            return _fetch(client, statement_url(stamp), lambda body: PublicBatch(
                fingerprint=sha256(body).hexdigest(), facts=[], decision=parse_decision(body, stamp)
            ), max_bytes=262144, timeout=12)
        if source_key == "tic":
            return _fetch(client, TIC_URL, lambda body: international_flows(body, day),
                          max_bytes=2 * 1024 * 1024, timeout=25)
        if source_key == "cftc":
            return _fetch(client, CFTC_API, lambda body: futures_positions(body, day),
                          params=CFTC_QUERY, max_bytes=65536, timeout=15)
        if source_key == "etf":
            return _fetch(client, ETF_URL, lambda body: etf_report(body, day), max_bytes=524288, timeout=15)
        if source_key == "h41":
            return _fetch(client, RESERVE_URL, lambda body: reserve_csv(body, day), max_bytes=262144, timeout=18)
        if source_key == "fred":
            return _fetch(client, FRED_MONTHLY_URL, lambda body: monthly_csv(body, now.astimezone(NEW_YORK).date()),
                          max_bytes=128 * 1024, timeout=15)
        if source_key == "tips":
            return _fetch(client, tips_url(day.year), lambda body: real_curve(body, day), timeout=12)
        if source_key == "treasury":
            return _fetch(client, treasury_url(day.year), lambda body: treasury_curve(body, day), timeout=12)
        if source_key == "micron_ir":
            release = _fetch(client, DIRECTORY, lambda body: latest_release(body, day), max_bytes=524288, timeout=15)
            if not release:
                return None
            return _fetch(client, release, lambda body: micron_report(body, release, day),
                          max_bytes=2097152, timeout=15)
        if source_key == "nvidia_ir":
            quarter = nvidia.latest_nvidia_quarter(day)
            for _ in range(2):
                result = _fetch(client, quarter.url, lambda body: nvidia_report(body, quarter, day),
                                timeout=15, max_bytes=2 * 1024 * 1024)
                if result:
                    return result
                quarter = nvidia.latest_nvidia_quarter(quarter.nominal_end - timedelta(days=1))
            return None
        if source_key in ("microsoft_ir", "apple_ir"):
            apple = source_key == "apple_ir"
            parser = apple_report if apple else microsoft_report
            quarter = latest_quarter(day)
            for _ in range(2):
                url = apple_url(quarter.end) if apple else quarter.url
                result = _fetch(client, url, lambda body: parser(body, quarter, day),
                                timeout=25 if apple else 15, max_bytes=(4 if apple else 2) * 1024 * 1024)
                if result:
                    return result
                quarter = Quarter(quarter.start - timedelta(days=1))
            return None
        if not re.fullmatch(r"sec:[0-9]{10}", source_key) or not agent or not _valid_sec_agent(agent):
            raise ValueError("sec_contact_required")
        cik = source_key[4:]
        return _fetch(client, f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json",
                      lambda body: company_facts(body, cik, day), headers={"User-Agent": agent},
                      max_bytes=16 * 1024 * 1024, timeout=20)


_FEED_ROW = "SELECT state, fetched, attempted, next_attempt, data FROM public_research_feed WHERE source_key=?"


def _feed_view(row, now: datetime | None = None) -> FeedView:
    state, fetched, checked, retry, raw = row or ("empty", None, None, None, None)
    try:
        view = FeedView(state=state, fetchedAt=fetched, checkedAt=checked if state == "ok" else None,
                        nextAttempt=retry, batch=None)
    except ValueError:
        return FeedView(state="unavailable", fetchedAt=None, checkedAt=None, nextAttempt=None, batch=None)
    if raw:
        try:
            view.batch = PublicBatch.model_validate_json(raw)
        except (ValueError, RecursionError):
            pass
    if view.batch and view.fetchedAt and not checked_history(view.batch, view.fetchedAt.date()):
        view.batch = None
    if view.state == "refreshing" and now and view.nextAttempt and view.nextAttempt <= now:
        view.state = "unavailable"
    if ((view.batch is None or not view.fetchedAt) and view.state == "ok"
            or raw and (not view.batch or not view.fetchedAt)
            or now and any(stamp and stamp > now for stamp in (view.checkedAt, view.fetchedAt))):
        # A broken row must not make the whole public desk unreadable. Retain
        # the cooldown, but do not carry a validator into the repair request.
        view.state = "unavailable"
        view.batch = view.checkedAt = view.fetchedAt = None
    if view.state == "ok" and view.batch and view.checkedAt and view.batch.facts:
        # Only advance the standard success cooldown. Failed downloads, leases,
        # longer provider deferrals and explicit pauses are independent.
        from .research_radar_calendar import next_window
        feed = ("cftc" if view.batch.positions else "h41" if view.batch.reserves else
                "tic" if view.batch.flows else "etf" if view.batch.etf else None)
        cooldown = {"cftc": 24, "h41": 72, "tic": 72, "etf": 168}
        if feed and view.nextAttempt == view.checkedAt + timedelta(hours=cooldown[feed]):
            latest = max(f.date for f in view.batch.facts)
            if due := next_window(feed, view.checkedAt, latest):
                view.nextAttempt = min(view.nextAttempt, due)
    return view


def snapshot_feed(db, source_key: str, now: datetime) -> FeedView:
    """Inspect only a stored observation using the caller's SQLite read transaction."""
    return _feed_view(db.execute(_FEED_ROW, (source_key,)).fetchone(), now)


class FeedBatch:
    """One read transaction's validated feeds. Never share across requests or writes."""

    def __init__(self, store, db, now: datetime):
        self.store = store
        self.db = db
        self.now = now
        self.pauses = _pauses(db, now)
        self.feeds = {}
        self._usage = None
        self.counts = {}
        self._has_feeds = not store.read_only or bool(db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='public_research_feed'").fetchone())

    def get(self, store, source_key: str, now: datetime):
        if store is not self.store or now != self.now or not self.db.in_transaction:
            raise ValueError("invalid_feed_snapshot")
        if source_key not in self.feeds:
            row = self.db.execute(_FEED_ROW, (source_key,)).fetchone() if self._has_feeds else None
            view = _feed_view(row, now)
            _apply_pause(view, self.pauses.get(_provider(source_key)))
            self.feeds[source_key] = row, view
        return self.feeds[source_key]

    def usage(self, source: str) -> PublicUsage:
        # MCP only projects public observations. It never needs to load usage.
        if self._usage is None:
            self._usage = _usage_snapshot(self.db, source, self.now, legacy=self.store.read_only)
            if self._usage.ledgerValid and self.db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='public_request_usage'").fetchone():
                day = self.now.astimezone(UTC).date().isoformat()
                self.counts = {key: (count, size) for key, count, size in self.db.execute(
                    "SELECT source_key, attempts, body_bytes FROM public_request_usage WHERE day=?", (day,))}
        usage = self._usage.model_copy()
        if usage.ledgerValid:
            usage.sourceRequestsToday = self.counts.get(source, (0, 0))[0]
            usage.minRequests, usage.maxRequests = download_range(source)
        return usage


def source_overviews(store, keys: list[str], now: datetime, *, batch: FeedBatch | None = None) -> dict[str, SourceOverview]:
    """Read the requested public feed clocks and usage in one SQLite snapshot."""
    if not keys:
        return {}
    if batch is None:
        with store.connect() as db:
            db.execute("BEGIN")
            return source_overviews(store, keys, now, batch=FeedBatch(store, db, now))
    views = {}
    batch.usage(keys[0])
    for key in keys:
        _, view = batch.get(store, key, now)
        count, size = batch.counts.get(key, (0, 0))
        low, high = download_range(key)
        latest = {}
        if data := view.batch:
            for fact in data.facts:
                latest[fact.source] = max(latest.get(fact.source, fact.date), fact.date)
            if data.meetings:
                latest["fomc"] = max(data.meetings)
        views[key] = SourceOverview(
            state=view.state, latestDates=sorted(set(latest.values())), fetchedAt=view.fetchedAt,
            checkedAt=view.checkedAt, nextAttempt=view.nextAttempt,
            minRequests=low, maxRequests=high, requestsToday=count, bodyBytesToday=size,
        )
    return views


class FeedReads:
    """Remember just the public rows that went into this packet, including missing ones."""
    def __init__(self, now: datetime, batch: FeedBatch | None = None):
        self.now = now
        self.batch = batch
        self.rows = {}
        self.refreshing = False

    def current(self, db) -> bool:
        # Caller holds the same SQLite write transaction as the cost reservation.
        return all(db.execute(_FEED_ROW, (key,)).fetchone() == row for key, row in self.rows.items())


def _apply_pause(view: FeedView, until: datetime | None):
    if until:
        view.providerPaused = True
        if view.nextAttempt is None or until > view.nextAttempt:
            view.nextAttempt = until


def cached_feed(store, source_key: str, *, reads: FeedReads | None = None) -> FeedView:
    if reads and reads.batch:
        row, view = reads.batch.get(store, source_key, reads.now)
    else:
        with store.connect() as db:
            db.execute("BEGIN")
            pauses = _pauses(db, reads.now if reads else datetime.now(UTC))
            if store.read_only and not db.execute("SELECT 1 FROM sqlite_master WHERE name='public_research_feed'").fetchone():
                row = None
            else:
                row = db.execute(_FEED_ROW, (source_key,)).fetchone()
        view = _feed_view(row, reads.now if reads else None)
        _apply_pause(view, pauses.get(_provider(source_key)))
    if reads:
        reads.rows[source_key] = row
        reads.refreshing |= view.state == "refreshing"
    return view


def _retain_quarter(db, source: str, current: date, snapshot: PublicSnapshot, fingerprint: str,
                    imported: bool | None) -> None:
    end = quarter_anchor(source, snapshot.facts)
    if end is None or end >= current:
        return
    stamp = snapshot.fetchedAt.isoformat()
    retained = PublicBatch(facts=snapshot.facts, fingerprint=fingerprint, historicalImport=imported)
    db.execute("""
        INSERT INTO public_research_feed(source_key,attempted,next_attempt,state,fetched,data)
        VALUES(?,?,?,'ok',?,?) ON CONFLICT(source_key) DO UPDATE SET
            state='ok',attempted=excluded.attempted,next_attempt=excluded.next_attempt,
            fetched=excluded.fetched,data=excluded.data
        WHERE public_research_feed.state='unavailable' AND public_research_feed.data IS NULL
    """, (quarter_key(source, end), stamp, stamp, stamp, retained.model_dump_json()))


def refresh_version(source: str, now: datetime, row, *, latest_only: bool = False, revision: str = INITIAL) -> str:
    """Bind manual confirmation to one public source, UTC budget day, request range and feed row."""
    state = [source, now.astimezone(UTC).date().isoformat(), download_range(source), row]
    if latest_only:
        state.append("latest-only")
    if revision != INITIAL:
        state.append(revision)
    return sha256(json.dumps(state, default=repr, separators=(",", ":")).encode()).hexdigest()


class SyncReceipt(BaseModel):
    outcome: Literal["verified", "unchanged", "failed", "superseded"]
    requests: int
    bodyBytes: int


def _retain_issuer(db, source_key, now, prior, batch):
    old = prior.batch
    end = quarter_anchor(source_key, old.facts)
    current = quarter_anchor(source_key, batch.facts)
    if source_key == "apple_ir" and end and current:
        # Apple PDFs contain fiscal dates, not a disclosure timestamp.
        # Date a change only if the terminal saw the immediately preceding
        # quarter recently. Rechecks and revisions cannot reset this clock.
        if end == current:
            batch.appleRollAt = old.appleRollAt
        elif (89 <= (current - end).days <= 92 and not old.historicalImport
              and not old.historicalExtract and not batch.historicalImport and not batch.historicalExtract
              and prior.fetchedAt <= (prior.checkedAt or prior.fetchedAt) < now
              and now - timedelta(days=10) <= (prior.checkedAt or prior.fetchedAt)
              and 0 <= (now.date() - current).days <= 75):
            batch.appleRollAt = now
    if end and current and end < current:
        # Retain the last filing for a completed quarter, independent
        # of the previous-sync comparison and any model response.
        _retain_quarter(db, source_key, current, PublicSnapshot(fetchedAt=prior.fetchedAt, facts=old.facts),
                        old.fingerprint, old.historicalImport)
        if source_key == "apple_ir" and old.appleBase and old.appleBase.fetchedAt <= now:
            _retain_quarter(db, source_key, current, old.appleBase, "", old.appleBaseImported)
    older = balance_facts(old)
    recent = balance_facts(batch)
    if recent and older and recent != older:
        batch.previousBalance = PublicSnapshot(fetchedAt=prior.fetchedAt, facts=older)
    elif recent and recent == older:
        batch.previousBalance = old.previousBalance


def refresh_feed(store, source_key: str, now: datetime, agent: str = "", *, anchor: date | None = None,
                 version: str | None = None, latest_only: bool = False, on_request=None) -> SyncReceipt | None:
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(_FEED_ROW, (source_key,)).fetchone()
        if version is not None:
            low, high = download_range(source_key)
            usage = _usage_snapshot(db, source_key, now)
            if version != refresh_version(source_key, now, row, latest_only=latest_only, revision=usage._revision):
                return
            remaining = usage.remaining
            if remaining < low or (remaining < high) != latest_only:
                return
        prior = _feed_view(row, now)
        if _provider(source_key) in _pauses(db, now) or (prior.nextAttempt and prior.nextAttempt > now):
            return
        old = prior.batch
        if ":quarter:" in source_key and old and old.facts:
            return
        if anchor is not None:
            source = _provider(source_key)
            lead = snapshot_feed(db, source, now)
            if (not lead.batch or lead.state == "refreshing" or quarter_anchor(source, lead.batch.facts) != anchor
                    or any(base and base.fetchedAt <= now and (end := quarter_anchor(source, base.facts))
                           and quarter_key(source, end) == source_key
                           for base in (lead.batch.previous, lead.batch.appleBase))):
                return
        if source_key.startswith("decision:") and old and old.decision:
            return
        db.execute("""
            INSERT INTO public_research_feed (source_key,attempted,next_attempt,state) VALUES (?,?,?,'refreshing')
            ON CONFLICT(source_key) DO UPDATE SET attempted=excluded.attempted,
              next_attempt=excluded.next_attempt,state=excluded.state
        """, (source_key, now.isoformat(), (now + timedelta(minutes=2)).isoformat()))
    # Only fixed issuer documents are eligible. Time-filtered data feeds can
    # yield different observations from identical bytes as the cutoff moves.
    issuer = source_key in {"apple_ir", "microsoft_ir", "micron_ir", "nvidia_ir"}
    usage_key = "fomc" if source_key.startswith("decision:") else source_key
    if ":quarter:" in source_key:
        usage_key = _provider(source_key)
    meter = _Meter(store, usage_key, now, old.validator if issuer and old and old.balanceChecked and old.sharesChecked else None,
                   single_document=latest_only or ":quarter:" in source_key, on_request=on_request)
    meter.reserve_maximum = version is not None or on_request is not None
    unchanged = False
    try:
        batch = fetch_public(source_key, now, agent, meter=meter)
        if batch and not checked_history(batch, now.date()):
            batch = None
        if issuer and batch and meter.responses:
            batch.validator = DocumentValidator.from_response(meter.responses[-1])
    except _Unchanged:
        unchanged = True
        batch = old
    except (ValueError, OSError, _QuotaReached):
        batch = None
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        meter.save_bytes(db)
        receipt = SyncReceipt(outcome="unchanged" if unchanged else "verified", requests=meter.attempts,
                              bodyBytes=sum(r.num_bytes_downloaded for r in meter.responses))
        # A newer claim may have replaced an expired attempt. Preserve its
        # snapshot and historical quarters, but always account for our own I/O.
        if not db.execute("SELECT 1 FROM public_research_feed WHERE source_key=? AND attempted=? AND state='refreshing'",
                          (source_key, now.isoformat())).fetchone():
            receipt.outcome = "superseded"
            return receipt
        if batch and old and not unchanged:
            if source_key == "tips" and old.tips and batch.tips:
                before = [r for r in old.tips if r.sessionDate.year < batch.tips[0].sessionDate.year]
                batch.tips = (before + batch.tips)[-121:]
            if source_key == "treasury" and old.rates and batch.rates:
                # The XML feed is year-specific. Retain only prior years, never
                # reinsert a same-year observation withdrawn by the publisher.
                before = [r for r in old.rates if r.sessionDate.year < batch.rates[0].sessionDate.year]
                partial_year = len(batch.rates) < 6
                batch.rates = (before + batch.rates)[-121:]
                if partial_year and before:
                    batch.facts = [f for f in batch.facts if not f.start] + curve_changes(batch.rates)
            newest = {f.source: f.date for f in batch.facts}
            for fact in batch.facts:
                newest[fact.source] = max(fact.date, newest[fact.source])
            if old.meetings and (not batch.meetings or batch.meetings[-1] < old.meetings[-1]
                                 or any(d >= batch.meetings[0] and d not in batch.meetings for d in old.meetings)):
                batch = None
            elif any(fact.source not in newest or newest[fact.source] < fact.date for fact in old.facts):
                batch = None
            elif old.facts == batch.facts:
                batch.previous = old.previous
            elif prior.fetchedAt:
                # Keep exactly one distinct predecessor independent of paid readings.
                batch.previous = PublicSnapshot(fetchedAt=prior.fetchedAt, facts=old.facts)
            if source_key == "apple_ir" and batch and prior.fetchedAt:
                # A later restatement must not overwrite the preceding cumulative period.
                for base in (PublicSnapshot(fetchedAt=prior.fetchedAt, facts=old.facts), old.appleBase, old.previous):
                    if base and base.fetchedAt <= now and apple_cash(batch.facts, base.facts, now.date()):
                        batch.appleBase = base
                        batch.appleBaseImported = old.appleBaseImported if base is old.appleBase else False
                        break
            if issuer and batch and prior.fetchedAt:
                _retain_issuer(db, source_key, now, prior, batch)
        hours = 6 if source_key in ("treasury", "tips") else 24
        if source_key in ("tic", "apple_ir", "nvidia_ir", "h41"):
            hours = 72
        if source_key == "etf":
            hours = 168
        if source_key == "nvidia_ir" and batch:
            target = nvidia.latest_nvidia_quarter(now.astimezone(NEW_YORK).date() - timedelta(days=1))
            if abs(max(f.date for f in batch.facts) - target.nominal_end) > timedelta(days=10):
                hours = 24
        if source_key == "apple_ir" and batch and abs(max(f.date for f in batch.facts) - latest_quarter(now.date()).end) > timedelta(days=10):
            hours = 24
        if source_key == "microsoft_ir" and batch and max(f.date for f in batch.facts) < latest_quarter(now.date()).end:
            hours = 12
        cooldown = timedelta(hours=hours) if batch else timedelta(minutes=15)
        replace = batch is not None and not unchanged
        db.execute("""
            UPDATE public_research_feed SET state=?, next_attempt=?, fetched=COALESCE(?,fetched), data=COALESCE(?,data)
            WHERE source_key=? AND attempted=?
        """, ("ok" if batch else "unavailable", (now + cooldown).isoformat(), now.isoformat() if replace else None,
              batch.model_dump_json() if replace else None, source_key, now.isoformat()))
        if batch is None:
            receipt.outcome = "failed"
        return receipt
