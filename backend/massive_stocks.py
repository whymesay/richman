import sqlite3
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from math import isfinite
from os import getenv
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Self

from exchange_calendars import get_calendar
from pydantic import ValidationError
from urllib3.exceptions import HTTPError

from .market import (
    DISPLAY_SESSIONS, HISTORY_SESSIONS, NEW_YORK, NEWS_WINDOW, EquityCatalog, WILDER_PERIOD,
    MarketData, ProviderIndicator, ProviderIndicators, last_completed_equity_session, latest_news,
)
from .massive_client import REQUEST_WINDOW, MassiveAccessDenied, MassiveRateLimited, MassiveUnavailable, indicator_values, massive_client
from .news_content import capture_market
from .models import DailyBar, Instrument, News, SourceMeta
from .stock_cache import CacheKey, CachedFeed, IndicatorPoint, StockCache


SOURCE = "massive"
NEWS_TTL = timedelta(hours=1)
FEED_ERRORS = (MassiveUnavailable, HTTPError, OSError, TypeError, ValueError, OverflowError)
STOCK_REQUEST_LIMIT = 5
PERMISSION_BLOCK_SECONDS = 6 * 60 * 60
INDICATOR_WINDOWS: tuple[tuple[ProviderIndicator, int], ...] = (("sma50", 50), ("sma20", 20), ("rsi14", WILDER_PERIOD))


def _source_meta(fetched_at: datetime | None, through: datetime | None, current: bool) -> SourceMeta:
    if through is not None:
        status = "fresh" if current else "stale"
    else:
        status = "empty" if current else "unavailable"
    return SourceMeta(source=SOURCE, fetchedAt=fetched_at, through=through, status=status)


class MassiveUsEquityProvider:
    def __init__(
        self, api_key: str, cache_path: Path, *,
        catalog: EquityCatalog | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        ticks: Callable[[], float] = monotonic,
    ) -> None:
        self._clock = clock
        self._ticks = ticks
        self._calendar = get_calendar("XNYS")
        self._cache = StockCache(cache_path, api_key)
        self._sdk = massive_client(api_key, ticks, request_limit=STOCK_REQUEST_LIMIT)
        self._instruments = catalog or EquityCatalog()
        self._lock = Lock()
        self._retry_after: dict[CacheKey, float] = {}
        self._blocked_until: dict[str, float] = {}

    @classmethod
    def from_env(cls, api_key: str = "", *, catalog: EquityCatalog | None = None) -> Self | None:
        api_key = api_key.strip()
        if not api_key:
            return None
        path = getenv("RICHMAN_MASSIVE_CACHE") or str(Path.home() / ".cache/richman/massive-stocks.sqlite3")
        return cls(api_key, Path(path).expanduser(), catalog=catalog)

    def instruments(self) -> tuple[Instrument, ...]:
        return self._instruments.instruments()

    def _bars_current(self, cache: CachedFeed[DailyBar], expected: date) -> bool:
        if cache.rows:
            return cache.rows[-1].sessionDate == expected
        return last_completed_equity_session(self._calendar, cache.fetched_at) == expected

    def _load_bars(self, symbol: str, expected: date) -> list[DailyBar]:
        start = expected - timedelta(days=540)
        sessions = {session.date() for session in self._calendar.sessions_in_range(start.isoformat(), expected.isoformat())}
        bars: dict[date, DailyBar] = {}
        for item in self._sdk.list_aggs(symbol, 1, "day", start, expected, adjusted=True, sort="desc", limit=1000):
            if item.timestamp is None:
                continue
            session = datetime.fromtimestamp(item.timestamp / 1000, NEW_YORK).date()
            if session not in sessions or session in bars or item.otc:
                continue
            try:
                bars[session] = DailyBar(
                    sessionDate=session, open=item.open, high=item.high, low=item.low, close=item.close, volume=item.volume,
                )
            except ValidationError:
                continue
            if len(bars) == HISTORY_SESSIONS:
                break
        return [bars[session] for session in sorted(bars)]

    def _load_indicator(self, symbol: str, kind: ProviderIndicator, window: int, start: date, end: date) -> list[IndicatorPoint]:
        request = self._sdk.get_rsi if kind == "rsi14" else self._sdk.get_sma
        values = indicator_values(request(
            symbol, timespan="day", window=window, series_type="close", adjusted=True,
            timestamp_gte=start.isoformat(), timestamp_lte=end.isoformat(), order="desc", limit=1000, raw=True,
        ))
        points = {}
        for item in values:
            value = item.value
            if not isinstance(item.timestamp, int) or not isinstance(value, (int, float)) or not isfinite(value):
                continue
            if not (0 <= value <= 100 if kind == "rsi14" else value > 0):
                continue
            day = datetime.fromtimestamp(item.timestamp / 1000, NEW_YORK).date()
            if start <= day <= end:
                points[day] = IndicatorPoint(sessionDate=day, value=value)
        return [points[day] for day in sorted(points)]

    def _price_indicators(
        self, db: sqlite3.Connection, instrument_id: str, symbol: str, market: CachedFeed[DailyBar],
        expected: date, now: datetime,
    ) -> ProviderIndicators:
        values: dict[ProviderIndicator, dict[date, float]] = {}
        start = market.rows[max(0, len(market.rows) - DISPLAY_SESSIONS)].sessionDate
        for kind, window in INDICATOR_WINDOWS:
            if len(market.rows) < window + int(kind == "rsi14"):
                continue
            key = (instrument_id, kind)
            if market.rows[-1].sessionDate == expected:
                def current(feed: CachedFeed[IndicatorPoint]) -> bool:
                    return bool(feed.rows and feed.fetched_at >= market.fetched_at and feed.rows[-1].sessionDate == expected)

                feed = self._refresh(
                    db, key, IndicatorPoint, now, current,
                    lambda: self._load_indicator(symbol, kind, window, start, expected),
                )
            else:
                feed = self._cache.read(db, key, IndicatorPoint)
            if feed is not None and feed.fetched_at >= market.fetched_at:
                values[kind] = {point.sessionDate: point.value for point in feed.rows}
        return values

    def _load_news(self, instrument_id: str, now: datetime) -> list[News]:
        symbol = self._instruments[instrument_id].symbol

        def articles() -> Iterator[News]:
            for item in self._sdk.list_ticker_news(
                ticker=symbol, published_utc_gte=(now - NEWS_WINDOW).isoformat(), published_utc_lte=now.isoformat(),
                sort="published_utc", order="desc", limit=100,
            ):
                if (item.tickers and symbol not in item.tickers) or not item.publisher or not item.publisher.name:
                    continue
                if not item.id or not item.title or not item.article_url:
                    continue
                sentiment = next((insight.sentiment for insight in item.insights or () if insight.ticker == symbol), None)
                try:
                    news = News(
                        id=item.id, title=item.title, publisher=item.publisher.name, url=item.article_url,
                        publishedAt=item.published_utc,
                        providerSentiment=sentiment if sentiment in ("positive", "negative", "neutral") else None,
                    )
                except ValidationError:
                    continue
                if not isinstance(news.url, str):
                    capture_market(news, "massive", instrument_id, getattr(item, "description", ""), getattr(item, "author", ""))
                    yield news

        return latest_news(articles(), now)

    def _refresh[T: (DailyBar, News, IndicatorPoint)](
        self, db: sqlite3.Connection, key: CacheKey, model: type[T], now: datetime,
        current: Callable[[CachedFeed[T]], bool], load: Callable[[], list[T]],
    ) -> CachedFeed[T] | None:
        cached = self._cache.read(db, key, model)
        kind = key[1]
        tick = self._ticks()
        if tick < self._blocked_until.get(kind, float("-inf")):
            return None
        if (cached is not None and current(cached)) or tick < self._retry_after.get(key, float("-inf")):
            return cached
        try:
            updated = CachedFeed(now, load())
        except MassiveRateLimited:
            return cached
        except MassiveAccessDenied as error:
            if error.status == 401:
                raise
            self._cache.clear(db, kind)
            self._blocked_until[kind] = self._ticks() + PERMISSION_BLOCK_SECONDS
            return None
        except FEED_ERRORS:
            self._retry_after[key] = self._ticks() + REQUEST_WINDOW
            return cached
        if not current(updated):
            self._retry_after[key] = self._ticks() + REQUEST_WINDOW
            # An empty aggregate page can be transient just after the close.
            if kind == "bars" and not updated.rows and cached is not None and cached.rows:
                return cached
        self._cache.replace(db, key, updated)
        return updated

    def snapshot(self, instrument_id: str, *, include_bars: bool = True, include_news: bool = True) -> MarketData:
        symbol = self._instruments[instrument_id].symbol
        with self._lock, self._cache.connect() as db:
            now = self._clock().astimezone(UTC)
            expected = last_completed_equity_session(self._calendar, now) if include_bars else None

            def news_current(feed: CachedFeed[News]) -> bool:
                return now - feed.fetched_at < NEWS_TTL

            market = news = None
            provider_indicators: ProviderIndicators = {}
            try:
                if expected is not None:
                    market = self._refresh(
                        db, (instrument_id, "bars"), DailyBar, now,
                        lambda feed: bool(feed.rows) and self._bars_current(feed, expected),
                        lambda: self._load_bars(symbol, expected),
                    )
                if include_news:
                    news = self._refresh(
                        db, (instrument_id, "news"), News, now, news_current, lambda: self._load_news(instrument_id, now),
                    )
                if expected is not None and market and market.rows:
                    provider_indicators = self._price_indicators(db, instrument_id, symbol, market, expected, now)
            except MassiveAccessDenied:
                self._cache.clear(db)
                retry_at = self._ticks() + PERMISSION_BLOCK_SECONDS
                self._blocked_until = dict.fromkeys(("bars", "news", *(kind for kind, _ in INDICATOR_WINDOWS)), retry_at)
                market = news = None

            bars = market.rows if market is not None else []
            articles = latest_news(sorted(news.rows, key=lambda item: item.publishedAt, reverse=True), now) if news else []
            market_through = self._calendar.session_close(bars[-1].sessionDate.isoformat()).to_pydatetime() if bars else None
            return MarketData(
                bars=bars,
                news=articles,
                market_meta=_source_meta(
                    market.fetched_at if market else None, market_through,
                    market is not None and expected is not None and self._bars_current(market, expected),
                ),
                news_meta=_source_meta(
                    news.fetched_at if news else None, articles[0].publishedAt if articles else None,
                    news is not None and news_current(news),
                ),
                provider_indicators=provider_indicators,
            )
