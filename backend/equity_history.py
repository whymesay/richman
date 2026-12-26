"""A separate, single-vendor daily series for multi-year equity research.

An explicitly requested update replaces the whole history, including corporate
actions. A price-bar archive is never pieced together across split adjustments.
"""

import csv
import re
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from math import isfinite
from pathlib import Path
from sqlite3 import Connection
from typing import Literal, Self

from exchange_calendars import get_calendar
from pydantic import BaseModel, Field, ValidationError, model_validator

from .demo import DEMO_LAST_CLOSE, demo_bars, sample_history
from .market import US_EQUITY_INSTRUMENTS, current_price_session
from .models import DailyBar, Instrument, UtcDatetime

START = date(2011, 1, 1)
FIRST_EVALUATION = date(2014, 1, 2)
RECENT = date(2022, 1, 1)


@lru_cache(maxsize=4)
def sessions(year: int) -> tuple[date, ...]:
    if year < START.year:
        return ()
    market = get_calendar("XNYS", start=START.isoformat(), end=f"{year}-12-31")
    return tuple(market.sessions.date)


class HistoryBar(DailyBar):
    split: float = Field(ge=0, le=1e5, description="New shares per old share, zero on ordinary days.")

    @model_validator(mode="after")
    def check_prices(self) -> Self:
        if (not 1e-10 <= self.low <= self.open <= self.high <= 1e10
                or not self.low <= self.close <= self.high or 0 < self.split < 1e-5):
            raise ValueError("equity_history_bar")
        return self


class EquityHistory(BaseModel):
    instrumentId: str
    source: Literal["yfinance", "demo"]
    fetchedAt: UtcDatetime
    bars: list[HistoryBar] = Field(min_length=1, max_length=12500)

    @model_validator(mode="after")
    def check_days(self) -> Self:
        end = current_price_session("equity", self.fetchedAt, completed_equity=True)
        possible = set(sessions(end.year))
        before = date.min
        for bar in self.bars:
            if not before < bar.sessionDate <= end or bar.sessionDate not in possible:
                raise ValueError("equity_history_date")
            before = bar.sessionDate
        return self

    @property
    def through(self) -> date:
        return self.bars[-1].sessionDate


def read_csv(file: Path, instrument: str, now: datetime) -> EquityHistory:
    """Read a yfinance auto_adjust=False, actions=True export. Never use Adj Close."""
    bars = []
    with file.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            bars.append(HistoryBar(
                sessionDate=date.fromisoformat(row["Date"][:10]), open=row["Open"], high=row["High"],
                low=row["Low"], close=row["Close"], volume=row["Volume"] or None, split=row["Stock Splits"],
            ))
    return EquityHistory(instrumentId=instrument, source="yfinance", fetchedAt=now, bars=bars)


def download(item: Instrument, now: datetime) -> EquityHistory:
    import yfinance
    symbol = item.symbol.replace(".", "-")
    if (item.assetClass != "equity" or item.currency != "USD"
            or not re.fullmatch(r"[A-Z][A-Z0-9-]{0,15}", symbol)):
        raise ValueError("equity_history_symbol")
    day = current_price_session("equity", now, completed_equity=True)
    ticker = yfinance.Ticker(symbol)
    frame = ticker.history(start=START.isoformat(), end=(day + timedelta(days=1)).isoformat(), interval="1d",
                           auto_adjust=False, actions=True, timeout=15)
    if frame.empty or "Stock Splits" not in frame or "Close" not in frame:
        raise ValueError("equity_history_empty")
    meta = ticker.history_metadata
    if (meta.get("currency") != "USD" or meta.get("symbol") != symbol
            or meta.get("exchangeTimezoneName") != "America/New_York"):
        raise ValueError("equity_history_identity")
    bars = [HistoryBar(sessionDate=index.date(), open=opening, high=high, low=low, close=close,
                       volume=volume if isfinite(volume) else None, split=split)
            for index, opening, high, low, close, volume, split in
            frame[["Open", "High", "Low", "Close", "Volume", "Stock Splits"]].itertuples(name=None)]
    history = EquityHistory(instrumentId=item.id, source="yfinance", fetchedAt=now, bars=bars)
    if len(bars) < 50 or history.through != day:
        raise ValueError("equity_history_incomplete")
    return history


def unpack(instrument: str, version: str, data: bytes) -> EquityHistory | None:
    if not isinstance(data, bytes) or sha256(data).hexdigest() != version:
        return None
    try:
        history = EquityHistory.model_validate_json(data)
    except ValidationError:
        return None
    return history if history.instrumentId == instrument and history.source == "yfinance" else None


def save_history(db: Connection, history: EquityHistory) -> None:
    if history.source != "yfinance":
        raise ValueError("equity_history_source")
    data = history.model_dump_json().encode()
    previous = db.execute("SELECT through, fetched, version, data FROM company_price_history WHERE instrument=?",
                          (history.instrumentId,)).fetchone()
    if previous:
        if previous[0] > history.through.isoformat() or previous[1] > history.fetchedAt.isoformat():
            return
        old = unpack(history.instrumentId, previous[2], previous[3])
        if old and not {b.sessionDate for b in old.bars}.issubset(b.sessionDate for b in history.bars):
            raise ValueError("equity_history_truncated")
    db.execute("INSERT OR REPLACE INTO company_price_history VALUES(?,?,?,?,?)", (
        history.instrumentId, history.through.isoformat(), history.fetchedAt.astimezone(UTC).isoformat(),
        sha256(data).hexdigest(), data,
    ))


@lru_cache(maxsize=24)
def sample(instrument: str) -> EquityHistory | None:
    """Extend only the synthetic warm-up. Keep every displayed demo candle unchanged."""
    for seed, item in enumerate(US_EQUITY_INSTRUMENTS):
        if item.id == instrument:
            actual = demo_bars(seed)
            before = [d for d in sessions(actual[0].sessionDate.year)
                      if date(2022, 1, 1) <= d < actual[0].sessionDate]
            first = actual[0].open
            older = sample_history(before, seed + 50, first, round(first * 1.002, 2))
            return EquityHistory(
                instrumentId=instrument, source="demo", fetchedAt=DEMO_LAST_CLOSE + timedelta(hours=1),
                bars=[HistoryBar(**dict(bar), split=0) for bar in (*older, *actual)],
            )
    return None
