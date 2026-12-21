import csv
import json
import re
from datetime import date
from io import StringIO
from time import monotonic

import httpx

from .models import Instrument
from .provider_permissions import PermissionGate, response_retry_after
from .research_earnings_source import EarningsRecord, EarningsSourceStatus, _price, _symbol_ids
from .research_sources import _client, _iso_date


ALPHA_EARNINGS = "alpha_vantage:earnings"
FINNHUB_EARNINGS = "finnhub:earnings"
_ALPHA_URL = "https://www.alphavantage.co/query"
_ALPHA_DOCS = "https://www.alphavantage.co/documentation/#earnings-calendar"
_FINNHUB_URL = "https://finnhub.io/api/v1/calendar/earnings"
_FINNHUB_DOCS = "https://finnhub.io/docs/api/earnings-calendar"
_ALPHA_COLUMNS = {"symbol", "reportDate", "fiscalDateEnding", "estimate", "currency"}
# USD listing currency alone does not establish the issuer's reporting currency.
_USD_REPORTERS = {"XNAS:AVGO", "XNAS:MU"}
_MAX_BYTES = 4 * 1024 * 1024
_MAX_ROWS = 25_000
_MAX_FINNHUB_SYMBOLS = 20
_RESPONSE_DEADLINE = 12


def _download(
    client: httpx.Client, url: str, params: dict[str, str], *, headers: dict[str, str] | None = None,
    capability: str | None = None, permissions: PermissionGate | None = None,
) -> tuple[bytes | None, EarningsSourceStatus]:
    if permissions is not None and capability is not None and not permissions.allowed(capability):
        status = permissions.blocked_status(capability)
        return None, "rate_limited" if status == 429 else "access_denied"
    deadline = monotonic() + _RESPONSE_DEADLINE
    try:
        with client.stream("GET", url, params=params, headers=headers) as response:
            if response.status_code in (401, 403, 451):
                if permissions is not None and capability is not None:
                    permissions.block(capability, response.status_code, retry_after=response_retry_after(response))
                return None, "access_denied"
            if response.status_code == 429:
                if permissions is not None and capability is not None:
                    permissions.block(capability, response.status_code, retry_after=response_retry_after(response))
                return None, "rate_limited"
            response.raise_for_status()
            if (response.headers.get("Content-Encoding", "identity").lower() != "identity"
                    or int(response.headers.get("Content-Length", "0")) > _MAX_BYTES):
                return None, "unavailable"
            payload = bytearray()
            for chunk in response.iter_bytes(chunk_size=65_536):
                if len(payload) + len(chunk) > _MAX_BYTES or monotonic() > deadline:
                    return None, "unavailable"
                payload.extend(chunk)
            return bytes(payload), "ok"
    except (httpx.HTTPError, ValueError, OSError):
        return None, "unavailable"


def _problem(payload: object) -> EarningsSourceStatus:
    if isinstance(payload, dict):
        message = " ".join(str(payload.get(key, "")) for key in ("Information", "Note", "Error Message", "error")).lower()
        if any(word in message for word in ("rate limit", "call frequency", "requests per", "too many requests")):
            return "rate_limited"
        if any(word in message for word in ("api key", "premium endpoint", "subscription", "permission")):
            return "access_denied"
    return "unavailable"


def _alpha_eps(value: str | None) -> float | None:
    try:
        return _price(float(value)) if value else None
    except ValueError:
        return None


def _deduplicate(records: list[EarningsRecord]) -> list[EarningsRecord]:
    by_id: dict[str, EarningsRecord | None] = {}
    for record in records:
        if record.id not in by_id:
            by_id[record.id] = record
        elif by_id[record.id] != record:
            by_id[record.id] = None
    return sorted((record for record in by_id.values() if record is not None),
                  key=lambda row: (row.date, row.symbol, row.id))


def collect_alpha_earnings(
    api_key: str, instruments: list[Instrument], start: date, end: date,
    *, permissions: PermissionGate | None = None,
) -> tuple[list[EarningsRecord], EarningsSourceStatus]:
    symbols = _symbol_ids(instruments)
    if not symbols:
        return [], "ok"
    if not api_key.strip():
        return [], "access_denied"
    if start > end:
        return [], "unavailable"
    with _client() as client:
        capability = "earnings"
        body, status = _download(client, _ALPHA_URL, {
            "function": "EARNINGS_CALENDAR", "horizon": "3month", "apikey": api_key,
        }, capability=capability, permissions=permissions)
    if body is None:
        return [], status
    records = []
    try:
        text = body.decode("utf-8-sig")
        if text.lstrip().startswith(("{", "[")):
            status = _problem(json.loads(text))
            if permissions is not None and status in ("access_denied", "rate_limited"):
                permissions.block(capability, 403 if status == "access_denied" else 429)
            return [], status
        reader = csv.DictReader(StringIO(text), strict=True)
        if not reader.fieldnames or not _ALPHA_COLUMNS.issubset(reader.fieldnames):
            return [], "unavailable"
        valid_calendar = False
        for index, item in enumerate(reader, 1):
            if index > _MAX_ROWS:
                return [], "unavailable"
            symbol = (item["symbol"] or "").strip().upper()
            day = _iso_date(item["reportDate"])
            fiscal_end = _iso_date(item["fiscalDateEnding"])
            if not symbol or day is None or fiscal_end is None or fiscal_end > day:
                continue
            valid_calendar = True
            instrument_id = symbols.get(symbol)
            if instrument_id is None or not start <= day <= end:
                continue
            currency = (item["currency"] or "").strip().upper()
            records.append(EarningsRecord(
                id=f"{ALPHA_EARNINGS}/{instrument_id}/{fiscal_end}", instrumentId=instrument_id, symbol=symbol,
                date=day, confirmed=False, fiscalDateEnding=fiscal_end,
                currency=currency if re.fullmatch(r"[A-Z]{3}", currency) else None,
                estimatedEps=_alpha_eps(item["estimate"]), source=ALPHA_EARNINGS, sourceUrl=_ALPHA_DOCS,
            ))
        if reader.line_num > 1 and not valid_calendar:
            return [], "unavailable"
    except (csv.Error, ValueError, RecursionError):
        return [], "unavailable"
    return _deduplicate(records), "ok"


def _finnhub_record(raw: object, symbol: str, instrument_id: str, start: date, end: date) -> EarningsRecord | None:
    if not isinstance(raw, dict) or raw.get("symbol") != symbol:
        return None
    day = _iso_date(raw.get("date"))
    year, quarter = raw.get("year"), raw.get("quarter")
    if (day is None or not start <= day <= end or type(year) is not int or not 1 <= year <= 9999
            or type(quarter) is not int or not 1 <= quarter <= 4):
        return None
    return EarningsRecord(
        id=f"{FINNHUB_EARNINGS}/{instrument_id}/{year}/Q{quarter}", instrumentId=instrument_id, symbol=symbol,
        date=day, confirmed=False, fiscalYear=year, fiscalPeriod=f"Q{quarter}",
        currency="USD" if instrument_id in _USD_REPORTERS else None, epsMethod="adj",
        estimatedEps=_price(raw.get("epsEstimate")), estimatedRevenue=_price(raw.get("revenueEstimate")),
        actualEps=_price(raw.get("epsActual")), actualRevenue=_price(raw.get("revenueActual")),
        source=FINNHUB_EARNINGS, sourceUrl=_FINNHUB_DOCS,
    )


def collect_finnhub_earnings(
    api_key: str, instruments: list[Instrument], start: date, end: date,
    *, permissions: PermissionGate | None = None,
) -> tuple[list[EarningsRecord], EarningsSourceStatus]:
    symbols = _symbol_ids(instruments)
    if not symbols:
        return [], "ok"
    if not api_key.strip():
        return [], "access_denied"
    if start > end or len(symbols) > _MAX_FINNHUB_SYMBOLS:
        return [], "unavailable"
    records = []
    with _client() as client:
        for symbol, instrument_id in sorted(symbols.items()):
            body, status = _download(
                client, _FINNHUB_URL, {"symbol": symbol, "from": start.isoformat(), "to": end.isoformat()},
                headers={"X-Finnhub-Token": api_key}, capability="earnings", permissions=permissions,
            )
            if body is None:
                return [], status
            try:
                payload = json.loads(body)
            except (ValueError, RecursionError):
                return [], "unavailable"
            raw = payload.get("earningsCalendar") if isinstance(payload, dict) else None
            if not isinstance(raw, list):
                return [], _problem(payload)
            if len(raw) > _MAX_ROWS:
                return [], "unavailable"
            normalized = [row for item in raw if (row := _finnhub_record(item, symbol, instrument_id, start, end)) is not None]
            if raw and not normalized:
                return [], "unavailable"
            records.extend(normalized)
    return _deduplicate(records), "ok"
