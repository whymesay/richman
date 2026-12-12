import re
from collections import defaultdict
from datetime import UTC, date, datetime, time
from itertools import batched, islice
from math import isfinite
from typing import Literal

from massive.rest.models.benzinga import BenzingaEarning
from pydantic import BaseModel, FiniteFloat
from urllib3.exceptions import HTTPError

from .massive_client import MassiveAccessDenied, MassiveRateLimited, MassiveUnavailable, massive_client
from .models import Instrument, UtcDatetime


MASSIVE_EARNINGS = "massive:benzinga"
MASSIVE_EARNINGS_DOCS = "https://massive.com/docs/rest/partners/benzinga/earnings"
type EarningsSourceStatus = Literal["ok", "access_denied", "rate_limited", "unavailable"]

_PAGE_SIZE = 250
_MAX_ROWS = 1000
_SYMBOL = re.compile(r"[A-Z][A-Z0-9.-]{0,15}")
_RECORD_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIME = re.compile(r"[0-9]{2}:[0-9]{2}:[0-9]{2}")
_CURRENCY = re.compile(r"[A-Z]{3}")
_PERIOD = re.compile(r"[A-Z0-9]{1,12}")
_NO_UPDATE = datetime.min.replace(tzinfo=UTC)


class EarningsRecord(BaseModel):
    id: str
    instrumentId: str
    symbol: str
    date: date
    scheduledTime: str | None = None
    confirmed: bool
    fiscalYear: int | None = None
    fiscalPeriod: str | None = None
    fiscalDateEnding: date | None = None
    currency: str | None = None
    epsMethod: str | None = None
    estimatedEps: FiniteFloat | None = None
    estimatedRevenue: FiniteFloat | None = None
    actualEps: FiniteFloat | None = None
    actualRevenue: FiniteFloat | None = None
    vendorUpdatedAt: UtcDatetime | None = None
    source: Literal["massive:benzinga", "alpha_vantage:earnings", "finnhub:earnings", "issuer", "demo"]
    sourceUrl: str | None = None
    confirmationUrl: str | None = None


def _symbol_ids(instruments: list[Instrument]) -> dict[str, str]:
    ids = defaultdict(set)
    for instrument in instruments:
        symbol = instrument.symbol.strip().upper()
        if instrument.assetClass == "equity" and instrument.currency == "USD" and _SYMBOL.fullmatch(symbol):
            ids[symbol].add(instrument.id)
    return {symbol: next(iter(matches)) for symbol, matches in ids.items() if len(matches) == 1}


def _price(value: object) -> float | None:
    if type(value) in (int, float):
        try:
            if isfinite(value):
                return float(value)
        except OverflowError:
            pass
    return None


def _vendor_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        timestamp = datetime.fromisoformat(value)
        return timestamp.astimezone(UTC) if timestamp.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _scheduled_time(value: object) -> str | None:
    if not isinstance(value, str) or not _TIME.fullmatch(value):
        return None
    try:
        time.fromisoformat(value)
        return value
    except ValueError:
        return None


def _normalize(row: BenzingaEarning, symbols: dict[str, str], start: date, end: date) -> EarningsRecord | None:
    symbol = row.ticker.strip().upper() if isinstance(row.ticker, str) else ""
    vendor_id = row.benzinga_id
    if (symbol not in symbols or not isinstance(vendor_id, str) or not _RECORD_ID.fullmatch(vendor_id)
            or not isinstance(row.date, str) or not _DATE.fullmatch(row.date)):
        return None
    try:
        day = date.fromisoformat(row.date)
    except ValueError:
        return None
    if not start <= day <= end:
        return None
    instrument_id = symbols[symbol]
    fiscal_year = row.fiscal_year
    period = row.fiscal_period.strip().upper() if isinstance(row.fiscal_period, str) else ""
    currency = row.currency.strip().upper() if isinstance(row.currency, str) else ""
    eps_method = row.eps_method.strip().lower() if isinstance(row.eps_method, str) else ""
    return EarningsRecord(
        id=f"{instrument_id}/{vendor_id}", instrumentId=instrument_id, symbol=symbol, date=day,
        scheduledTime=_scheduled_time(row.time), confirmed=row.date_status == "confirmed",
        fiscalYear=fiscal_year if type(fiscal_year) is int and 1 <= fiscal_year <= 9999 else None,
        fiscalPeriod=period if _PERIOD.fullmatch(period) else None, currency=currency if _CURRENCY.fullmatch(currency) else None,
        epsMethod=eps_method if eps_method in ("gaap", "adj", "ffo") else None,
        estimatedEps=_price(row.estimated_eps), estimatedRevenue=_price(row.estimated_revenue),
        actualEps=_price(row.actual_eps), actualRevenue=_price(row.actual_revenue), vendorUpdatedAt=_vendor_timestamp(row.last_updated),
        source=MASSIVE_EARNINGS, sourceUrl=MASSIVE_EARNINGS_DOCS,
    )


def collect_earnings(
    api_key: str, instruments: list[Instrument], start: date, end: date,
) -> tuple[list[EarningsRecord], EarningsSourceStatus]:
    symbols = _symbol_ids(instruments)
    if not symbols:
        return [], "ok"
    if not api_key.strip():
        return [], "access_denied"
    if start > end:
        return [], "unavailable"
    sdk = massive_client(api_key)
    records: dict[str, tuple[datetime, EarningsRecord | None]] = {}
    remaining = _MAX_ROWS
    try:
        for tickers in batched(sorted(symbols), 50):
            pages = sdk.list_benzinga_earnings(date_gte=start.isoformat(), date_lte=end.isoformat(),
                                              ticker_any_of=",".join(tickers), limit=_PAGE_SIZE, sort="date.asc")
            for raw in islice(pages, remaining + 1):
                if remaining == 0:
                    return [], "unavailable"
                remaining -= 1
                row = _normalize(raw, symbols, start, end)
                if row is None:
                    continue
                timestamp = row.vendorUpdatedAt or _NO_UPDATE
                previous = records.get(row.id)
                if previous is None or timestamp > previous[0]:
                    records[row.id] = timestamp, row
                elif timestamp == previous[0] and row != previous[1]:
                    records[row.id] = timestamp, None
    except MassiveAccessDenied:
        return [], "access_denied"
    except MassiveRateLimited:
        return [], "rate_limited"
    except (MassiveUnavailable, HTTPError, OSError, TypeError, ValueError, AttributeError, OverflowError):
        return [], "unavailable"
    finally:
        sdk.client.clear()
    valid = [row for _, row in records.values() if row is not None]
    return sorted(valid, key=lambda row: (row.date, row.scheduledTime or "24:00:00", row.symbol, row.id)), "ok"
