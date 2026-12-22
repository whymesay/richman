from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from math import isfinite
from threading import Lock
from typing import Self

import ccxt
from massive import RESTClient
from urllib3.exceptions import HTTPError

from .demo import DEMO_FETCHED_AT, DEMO_SOURCE, sample_history
from .intraday import SessionCache, SessionData, crypto_session
from .market import HISTORY_SESSIONS, MarketData
from .massive_client import MassiveAccessDenied, MassiveRateLimited, MassiveUnavailable, massive_client
from .models import DailyBar, Instrument, IntradaySeries, SourceMeta
from .quote_vendors import FEED_ERRORS, VENUES, AlphaVantage, PriceRow, yahoo_prices
from .vendor_config import demo_data_enabled, vendor_order


DAY = timedelta(days=1)
DAY_MS = 86_400_000
MINUTE_MS = 60_000
HISTORY_DAYS = 365
RETRY_DELAY = timedelta(minutes=1)
PERMISSION_BLOCK = timedelta(hours=6)
CRYPTO_INSTRUMENTS = tuple(
    Instrument(
        id=f"CRYPTO:{base}-{quote}", symbol=f"{base}/{quote}", name=f"{name} / {quote}",
        mic=None, currency=quote, timezone="UTC", assetClass="crypto", base=base, quote=quote,
    )
    for quote in ("USD", "USDT") for base, name in (("BTC", "Bitcoin"), ("ETH", "Ether"))
)
INSTRUMENTS_BY_ID = {instrument.id: instrument for instrument in CRYPTO_INSTRUMENTS}
VENDORS_BY_QUOTE = {"USD": ("yfinance", "alpha_vantage", "massive", "coinbase"), "USDT": ("okx", "binance")}
CRYPTO_VENDORS = (*VENDORS_BY_QUOTE["USD"], *VENDORS_BY_QUOTE["USDT"])

Candle = Sequence[int | float | None]


@dataclass(frozen=True)
class CryptoSource:
    name: str
    venue: str
    load: Callable[[Instrument, date, date], Iterable[Candle]]
    minute_close: Callable[[Instrument, datetime], float | None] | None = None
    intraday: Callable[[Instrument, datetime], Iterable[Candle]] | None = None


@dataclass(frozen=True)
class _History:
    source: CryptoSource
    fetched_at: datetime
    bars: list[DailyBar]

    @property
    def latest(self) -> date:
        return self.bars[-1].sessionDate


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, UTC)


def _millis(day: date) -> int:
    return int(_midnight(day).timestamp()) * 1000


def _vendor_candles(
    load: Callable[[Instrument, date, date], Iterable[PriceRow]], instrument: Instrument, start: date, end: date,
) -> Iterator[Candle]:
    for day, open_, high, low, close, volume in load(instrument, start, end):
        yield _millis(day), open_, high, low, close, volume


def _massive_candles(sdk: RESTClient, instrument: Instrument, start: date, end: date) -> Iterator[Candle]:
    pair = f"X:{instrument.base}{instrument.quote}"
    for bar in sdk.list_aggs(pair, 1, "day", start, end - DAY, adjusted=False, sort="desc", limit=1000):
        yield (bar.timestamp, bar.open, bar.high, bar.low, bar.close, bar.volume)


def _exchange_candles(
    exchange: ccxt.Exchange, page_size: int, params: dict, instrument: Instrument, start: date, end: date,
) -> Iterator[Candle]:
    while start < end:
        page_end = min(start + timedelta(days=page_size), end)
        yield from exchange.fetch_ohlcv(
            instrument.symbol, "1d", since=_millis(start), limit=(page_end - start).days,
            params={**params, "until": _millis(page_end) - 1},
        )
        start = page_end


def _exchange_minute_close(exchange: ccxt.Exchange, instrument: Instrument, boundary: datetime) -> float | None:
    end = int(boundary.timestamp()) * 1000
    start = end - MINUTE_MS
    for candle in exchange.fetch_ohlcv(instrument.symbol, "1m", since=start, limit=1, params={"until": end}):
        if len(candle) >= 5 and candle[0] == start:
            close = candle[4]
            if type(close) in (int, float) and isfinite(close) and close > 0:
                return float(close)
    return None


def _exchange_source(name: str) -> CryptoSource:
    exchange_type, venue, page_size, params = {
        "coinbase": (ccxt.coinbaseexchange, "Coinbase Exchange", 299, {}),
        "binance": (ccxt.binance, "Binance Spot", 365, {"timeZone": "0"}),
        "okx": (ccxt.okx, "OKX Spot", 200, {"bar": "1Dutc"}),
    }[name]
    exchange = exchange_type({
        "enableRateLimit": True, "timeout": 5000,
        "options": {"defaultType": "spot", "fetchMarkets": {"types": ["spot"]}},
    })
    exchange.has["fetchCurrencies"] = False
    if name == "binance":
        exchange.urls["api"]["public"] = "https://data-api.binance.vision/api/v3"
    minute_close = partial(_exchange_minute_close, exchange) if name == "coinbase" else None
    def intraday(instrument: Instrument, now: datetime) -> Iterable[Candle]:
        # Include the bar ending at midnight for a same-venue UTC baseline.
        start = _millis(now.date()) - 5 * MINUTE_MS
        return exchange.fetch_ohlcv(instrument.symbol, "5m", since=start, limit=289,
                                    params={"until": int(now.timestamp() * 1000) - 1})

    return CryptoSource(name, venue, partial(_exchange_candles, exchange, page_size, params), minute_close, intraday)


def _normalize(candles: Iterable[Candle], start: date, end: date) -> list[DailyBar]:
    lower, upper = _millis(start), _millis(end)
    bars: dict[date, DailyBar] = {}
    for timestamp, open_, high, low, close, volume in candles:
        if not lower <= timestamp < upper or timestamp % DAY_MS:
            continue
        day = datetime.fromtimestamp(timestamp / 1000, UTC).date()
        bars[day] = DailyBar(sessionDate=day, open=open_, high=high, low=low, close=close, volume=volume)

    # A gap starts a new window so a daily change never spans multiple UTC days.
    recent: list[DailyBar] = []
    for day in sorted(bars, reverse=True):
        if recent and day + DAY != recent[-1].sessionDate:
            break
        recent.append(bars[day])
        if len(recent) == HISTORY_SESSIONS:
            break
    return recent[::-1]


def _demo_snapshot(instrument: Instrument) -> MarketData:
    scale, seed = (60_000, 151) if instrument.base == "BTC" else (3_000, 152)
    offset = 2 if instrument.quote == "USDT" else 1
    end = DEMO_FETCHED_AT.date()
    sessions = [end - timedelta(days=day) for day in range(HISTORY_SESSIONS, 0, -1)]
    close = scale + (HISTORY_SESSIONS - 1) * offset + 60
    bars = sample_history(sessions, seed, close, close - 10 - offset, crypto=True)
    return MarketData(
        bars=bars, news=[],
        market_meta=SourceMeta(source=DEMO_SOURCE, venue="Synthetic", fetchedAt=DEMO_FETCHED_AT,
                               through=_midnight(end), status="fresh"),
        news_meta=SourceMeta(source=DEMO_SOURCE, fetchedAt=None, through=None, status="empty"),
    )


class CryptoMarketProvider:
    def __init__(
        self, sources: Iterable[CryptoSource] = (), *, order: tuple[str, ...] = (),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        enabled = {source.name: source for source in sources}
        self._sources = {
            quote: tuple(enabled[name] for name in (order or supported) if name in supported and name in enabled)
            for quote, supported in VENDORS_BY_QUOTE.items()
        }
        self._demo = {
            inst.id: _demo_snapshot(inst) for inst in CRYPTO_INSTRUMENTS if not order and not self._sources[inst.currency]
        } if demo_data_enabled() else {}
        self._clock = clock
        self._sessions = SessionCache(self._intraday, clock=clock)
        self._history: dict[tuple[str, str], _History] = {}
        self._retry_at: dict[tuple[str, str], datetime] = {}
        self._denied_until: dict[str, datetime] = {}
        # All operations sharing a CCXT client must respect the same rate limiter.
        self._locks = {name: Lock() for name in enabled}

    @classmethod
    def from_env(cls, *, massive_key: str = "", alpha_key: str = "", order: tuple[str, ...] = ()) -> Self:
        order = order or vendor_order("RICHMAN_CRYPTO_VENDORS", CRYPTO_VENDORS)
        sources = [_exchange_source(name) for name in order if name in ("coinbase", "binance", "okx")]
        if "yfinance" in order:
            sources.append(CryptoSource("yfinance", VENUES["yfinance"], partial(_vendor_candles, yahoo_prices)))
        if "alpha_vantage" in order and (key := alpha_key.strip()):
            sources.append(CryptoSource("alpha_vantage", VENUES["alpha_vantage"],
                                        partial(_vendor_candles, AlphaVantage(key).crypto_prices)))
        if "massive" in order and (key := massive_key.strip()):
            sources.append(CryptoSource("massive", "Massive aggregate", partial(_massive_candles, massive_client(key))))
        return cls(sources, order=order)

    def instruments(self) -> tuple[Instrument, ...]:
        return CRYPTO_INSTRUMENTS

    def has_demo_data(self, instrument_id: str) -> bool:
        return instrument_id in self._demo

    def intraday_series(self, instrument: Instrument) -> IntradaySeries | None:
        # Skip both yesterday's cached chart and exchange calls until the
        # first five-minute candle of the new UTC day has closed.
        now = self._clock().astimezone(UTC)
        if now.hour == 0 and now.minute < 5:
            return None
        series = self._sessions.get(instrument).series
        # An in-flight response may itself cross midnight.
        return series if series and series.sessionDate == self._clock().astimezone(UTC).date() else None

    def _intraday(self, instrument: Instrument, now: datetime) -> SessionData:
        now = now.astimezone(UTC)
        for source in self._sources[instrument.currency]:
            with self._locks[source.name]:
                if not source.intraday or now < self._denied_until.get(source.name, now):
                    continue
                try:
                    series = crypto_session(instrument, source.name, now, source.intraday(instrument, now))
                except (ccxt.BaseError, HTTPError, *FEED_ERRORS):
                    continue
                if series:
                    return SessionData(series=series)
        return SessionData()

    def _series(self, instrument: Instrument, source: CryptoSource, now: datetime) -> _History | None:
        key = (instrument.id, source.name)
        cached = self._history.get(key)
        if source.name in self._denied_until and now < self._denied_until[source.name]:
            return None
        end = now.date()
        if cached is not None and cached.latest == end - DAY and len(cached.bars) == HISTORY_SESSIONS:
            return cached
        if key in self._retry_at and now < self._retry_at[key]:
            return cached

        start = end - timedelta(days=HISTORY_DAYS)
        try:
            bars = _normalize(source.load(instrument, start, end), start, end)
        except (MassiveAccessDenied, ccxt.AuthenticationError):
            self._disallow(source.name, now)
            return None
        except ccxt.BaseError as error:
            response = getattr(error.__context__, "response", None)
            if getattr(response, "status_code", None) in (401, 403, 451):
                self._disallow(source.name, now)
                return None
            bars = []
        except (MassiveRateLimited, MassiveUnavailable, HTTPError, *FEED_ERRORS):
            bars = []

        self._retry_at[key] = now + RETRY_DELAY
        if bars and (cached is None or (bars[-1].sessionDate, len(bars)) >= (cached.latest, len(cached.bars))):
            cached = self._history[key] = _History(source, now, bars)
        return cached

    def _disallow(self, name: str, now: datetime) -> None:
        for instrument in CRYPTO_INSTRUMENTS:
            self._history.pop((instrument.id, name), None)
        self._denied_until[name] = now + PERMISSION_BLOCK

    def minute_closes(self, instrument_id: str, start: datetime, end: datetime) -> tuple[str, float, float] | None:
        if instrument_id != "CRYPTO:BTC-USD" or start.utcoffset() is None or end.utcoffset() is None:
            return None
        start, end = start.astimezone(UTC), end.astimezone(UTC)
        if start >= end or any(at.second or at.microsecond for at in (start, end)):
            return None
        instrument = INSTRUMENTS_BY_ID[instrument_id]
        now = self._clock().astimezone(UTC)
        if end > now:
            return None
        for source in self._sources[instrument.currency]:
            with self._locks[source.name]:
                lookup = source.minute_close
                if lookup is None or now < self._denied_until.get(source.name, now):
                    continue
                try:
                    first = lookup(instrument, start)
                    if first is None:
                        continue
                    last = lookup(instrument, end)
                except (ccxt.BaseError, HTTPError, *FEED_ERRORS):
                    continue
                if last is not None:
                    return source.name, first, last
        return None

    def snapshot_from(self, instrument_id: str, vendor: str) -> MarketData | None:
        data = self.snapshot(instrument_id, vendor=vendor)
        return data if data.market_meta.source == vendor else None

    def snapshot(self, instrument_id: str, *, vendor: str | None = None) -> MarketData:
        if vendor in (None, "demo") and instrument_id in self._demo:
            return self._demo[instrument_id]
        instrument = INSTRUMENTS_BY_ID[instrument_id]
        sources = tuple(source for source in self._sources[instrument.currency] if vendor is None or source.name == vendor)
        now = self._clock().astimezone(UTC)
        expected = now.date() - DAY
        best = None
        for candidate in sources:
            with self._locks[candidate.name]:
                history = self._series(instrument, candidate, now)
            if history is None:
                continue
            if history.latest == expected and len(history.bars) == HISTORY_SESSIONS:
                best = history
                break
            if best is None or (history.latest, len(history.bars)) > (best.latest, len(best.bars)):
                best = history
        source = best.source if best else next(iter(sources), None)
        status = "unavailable" if best is None else "fresh" if best.latest == expected else "stale"
        return MarketData(
            bars=best.bars if best else [], news=[],
            market_meta=SourceMeta(
                source=source.name if source else "none", venue=source.venue if source else None,
                fetchedAt=best.fetched_at if best else None,
                through=_midnight(best.latest + DAY) if best else None, status=status,
            ),
            news_meta=SourceMeta(source="none", fetchedAt=None, through=None, status="empty"),
        )
