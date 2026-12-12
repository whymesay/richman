"""Paired, historical adjusted event outcomes. Never used for pre-release features."""
from __future__ import annotations

import asyncio
import csv
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from io import StringIO
from typing import TYPE_CHECKING, Literal

from exchange_calendars import get_calendar
from httpx import AsyncClient, HTTPError
from pydantic import BaseModel, FiniteFloat
from starlette.concurrency import run_in_threadpool

from .market import NEW_YORK
from .research_macro_events import CpiSourceStatus, Release

if TYPE_CHECKING:
    from .research_store import ResearchStore


_CLOSE = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,12})?")
_KIBOT_URL = "https://api.kibot.com/"
_SYMBOLS = ("SOXX", "QQQ")
_MAX_BYTES = 128 * 1024
_CACHE_TTL = timedelta(hours=24)

CpiHorizon = Literal[0, 1, 5]
_HORIZONS: tuple[CpiHorizon, ...] = (0, 1, 5)


class CpiWindowReturn(BaseModel):
    horizon: CpiHorizon
    soxxReturnRatio: FiniteFloat
    qqqReturnRatio: FiniteFloat
    excessReturnRatio: FiniteFloat


class CpiWindow(BaseModel):
    horizon: CpiHorizon
    baseDate: date
    targetDate: date
    status: Literal["pending", "missing_quote", "ready"]
    reason: str | None
    quoteEvidence: list[str]


class PriceResult(BaseModel):
    sessionDates: list[date]
    returns: list[CpiWindowReturn]
    windows: list[CpiWindow]


async def _kibot_closes(
    client: AsyncClient, symbol: str, start: date, end: date, sessions: set[date],
) -> dict[date, Decimal] | None:
    # Kibot defaults to split- and cash-dividend-adjusted data.
    params = {"action": "history", "symbol": symbol, "interval": "daily", "user": "guest", "password": "guest",
              "startdate": start.strftime("%m/%d/%Y"), "enddate": end.strftime("%m/%d/%Y")}
    try:
        content = bytearray()
        async with asyncio.timeout(20), client.stream("GET", _KIBOT_URL, params=params) as response:
            response.raise_for_status()
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                return None
            async for chunk in response.aiter_bytes():
                if len(content) + len(chunk) > _MAX_BYTES:
                    return None
                content.extend(chunk)
        body = content.decode("utf-8-sig").strip()
        # Kibot also reports API errors in HTTP 200 response bodies.
        if body.startswith("405 Data Not Found"):
            return {}
        closes = {}
        for row in csv.reader(StringIO(body), strict=True):
            if len(row) != 6 or not _CLOSE.fullmatch(row[4]):
                return None
            session = datetime.strptime(row[0], "%m/%d/%Y").date()
            close = Decimal(row[4])
            if not start <= session <= end or session in closes or close <= 0:
                return None
            # Guest daily exports can contain Sunday trading rows. Quarantine
            # those in-range dates, never treat them as XNAS session closes.
            if session in sessions:
                closes[session] = close
        return closes or None
    except (HTTPError, TimeoutError, ValueError, csv.Error):
        return None


@dataclass(frozen=True)
class _Batch:
    fetched_at: datetime
    closes: dict[date, Decimal]


def _calendar_windows(
    times: dict[str, datetime], cutoff: datetime,
) -> tuple[dict[str, list[date]], dict[date, datetime], set[date]]:
    local = {key: instant.astimezone(NEW_YORK).date() for key, instant in times.items()}
    calendar = get_calendar("XNAS", start=min(local.values()) - timedelta(days=15),
                            end=max(local.values()) + timedelta(days=24))
    windows, required = {}, set()
    for key, day in local.items():
        d0 = calendar.date_to_session(day, direction="next")
        if times[key] >= calendar.session_close(d0):
            d0 = calendar.next_session(d0)
        dates = [s.date() for s in calendar.sessions_window(calendar.previous_session(d0), 7)]
        windows[key] = dates
        # Only the paired endpoints of mature outcomes need quotes.
        for horizon in _HORIZONS:
            target = dates[horizon + 1]
            if calendar.session_close(target) <= cutoff:
                required.update((dates[0], target))
    closes = {day.date(): instant.to_pydatetime() for day, instant in calendar.closes.items() if instant <= cutoff}
    return windows, closes, required


def _cached(store: ResearchStore) -> dict[str, _Batch]:
    with store.connect() as db:
        rows = db.execute("SELECT symbol, fetched_at, data FROM cpi_quote_batch").fetchall()
    return {
        symbol: _Batch(datetime.fromisoformat(fetched), {
            date.fromisoformat(day): Decimal(value) for day, value in json.loads(data).items()
        }) for symbol, fetched, data in rows
    }


def _save_attempt(
    store: ResearchStore, symbol: str, batch: _Batch | None, previous: _Batch | None, attempted_at: datetime,
    session_closes: dict[date, datetime], required: set[date],
) -> None:
    source = f"kibot:{symbol}"
    if batch is None:
        old = store.cpi_state(source)
        state = old or CpiSourceStatus(source=source, status="unavailable", fetchedAt=None, through=None,
                                       venue="拆股与分红复权")
        state.status = "stale" if previous and previous.closes else "unavailable"
        state.lastAttemptAt = attempted_at
        state.errorCode = "kibot_fetch_failed"
        state.missingSessions = len(required - previous.closes.keys()) if previous else None
    else:
        # Replace a symbol's whole response. Mixing batches would mix adjustment bases.
        data = json.dumps({day.isoformat(): str(value) for day, value in batch.closes.items()})
        with store.connect() as db:
            db.execute("""
                INSERT INTO cpi_quote_batch(symbol, fetched_at, data) VALUES (?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET fetched_at=excluded.fetched_at, data=excluded.data
            """, (symbol, batch.fetched_at.astimezone(UTC).isoformat(timespec="microseconds"), data))
        missing = len(required - batch.closes.keys())
        state = CpiSourceStatus(
            source=source, venue="拆股与分红复权", fetchedAt=batch.fetched_at, lastAttemptAt=attempted_at,
            status="empty" if not batch.closes else "stale" if missing else "fresh",
            through=session_closes[max(batch.closes)] if batch.closes else None, missingSessions=missing,
            coverageStart=min(batch.closes).isoformat() if batch.closes else None,
            coverageEnd=max(batch.closes).isoformat() if batch.closes else None,
        )
    store.save_cpi_state(state)


async def _quotes(
    store: ResearchStore, session_closes: dict[date, datetime], required: set[date],
    clock: Callable[[], datetime], offline: bool,
) -> dict[str, _Batch]:
    batches = await run_in_threadpool(_cached, store)
    if offline:
        return batches
    now = clock()
    needed = [symbol for symbol in _SYMBOLS if symbol not in batches
              or not timedelta() <= now - batches[symbol].fetched_at < _CACHE_TTL
              or not required.issubset(batches[symbol].closes)]
    if not needed:
        return batches
    start, end = min(required), max(required)
    sessions = {day for day in session_closes if start <= day <= end}
    async with AsyncClient(timeout=12, headers={"Accept": "text/csv,text/plain", "Accept-Encoding": "identity"}) as client:
        async def fetch(symbol: str):
            closes = await _kibot_closes(client, symbol, start, end, sessions)
            return closes, clock()

        results = await asyncio.gather(*(fetch(symbol) for symbol in needed))
    for symbol, (closes, fetched) in zip(needed, results, strict=True):
        batch = _Batch(fetched, closes) if closes is not None else None
        await run_in_threadpool(_save_attempt, store, symbol, batch, batches.get(symbol), fetched, session_closes, required)
        if batch is not None:
            batches[symbol] = batch
    return batches


def _outcomes(dates: list[date], session_closes: dict[date, datetime], batches: dict[str, _Batch]) -> PriceResult:
    windows, returns = [], []
    base = dates[0]
    for horizon in _HORIZONS:
        target = dates[horizon + 1]
        evidence = []
        if target not in session_closes:
            status = "pending"
        elif any(symbol not in batches or not {base, target}.issubset(batches[symbol].closes) for symbol in _SYMBOLS):
            status = "missing_quote"
        else:
            status = "ready"
            moves = []
            for symbol in _SYMBOLS:
                prices = batches[symbol].closes
                moves.append(prices[target] / prices[base] - 1)
                # Hash only the two observed prices, independently of later sessions.
                payload = f"{base}:{prices[base]}|{target}:{prices[target]}"
                evidence.append(f"kibot:{symbol}:adjusted:{sha256(payload.encode()).hexdigest()}")
            soxx, qqq = moves
            returns.append(CpiWindowReturn(horizon=horizon, soxxReturnRatio=soxx,
                                           qqqReturnRatio=qqq, excessReturnRatio=soxx - qqq))
        windows.append(CpiWindow(horizon=horizon, baseDate=base, targetDate=target, status=status,
                                 reason=None if status == "ready" else status, quoteEvidence=evidence))
    return PriceResult(sessionDates=dates, windows=windows, returns=returns)


async def study_prices(
    releases: list[Release], cutoff: datetime, store: ResearchStore, clock: Callable[[], datetime], *, offline: bool,
) -> dict[str, PriceResult]:
    times = {r.id: r.released_at for r in releases if r.released_at is not None and r.released_at <= cutoff}
    if not times:
        return {}
    windows, closes, required = await run_in_threadpool(_calendar_windows, times, cutoff)
    batches = await _quotes(store, closes, required, clock, offline) if required else {}
    return {key: _outcomes(dates, closes, batches) for key, dates in windows.items()}
