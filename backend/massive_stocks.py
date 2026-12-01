import sqlite3
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from os import getenv
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Self
from zoneinfo import ZoneInfo

from exchange_calendars import get_calendar
from pydantic import ValidationError
from urllib3.exceptions import HTTPError

from .market import HISTORY_SESSIONS, NEWS_WINDOW, US_EQUITY_INSTRUMENTS, MarketData, latest_news
from .massive_client import REQUEST_WINDOW, MassiveAccessDenied, MassiveRateLimited, MassiveUnavailable, massive_client
from .models import DailyBar, Instrument, News, SourceMeta
from .stock_cache import CacheKey, CachedFeed, StockCache


SOURCE = "massive"
NEW_YORK = ZoneInfo("America/New_York")
NEWS_TTL = timedelta(hours=1)


def _source_meta(fetched_at: datetime | None, through: datetime | None, current: bool) -> SourceMeta:
    if through is not None:
        status = "fresh" if current else "stale"
    else:
        status = "empty" if current else "unavailable"
    return SourceMeta(source=SOURCE, fetchedAt=fetched_at, through=through, status=status)


class MassiveUsEquityProvider:
    def __init__(
        self, api_key: str, cache_path: Path, *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        ticks: Callable[[], float] = monotonic,
    ) -> None:
        self._clock = clock
        self._ticks = ticks
        self._calendar = get_calendar("XNYS")
        self._cache = StockCache(cache_path, api_key)
        self._sdk = massive_client(api_key, ticks)
        self._instruments = {instrument.id: instrument for instrument in US_EQUITY_INSTRUMENTS}
        self._lock = Lock()
        self._retry_after: dict[CacheKey, float] = {}
        self._blocked_until: dict[str, float] = {}

    @classmethod
    def from_env(cls) -> Self | None:
        api_key = getenv("MASSIVE_API_KEY", "").strip()
        if not api_key:
            return None
        path = getenv("RICHMAN_MASSIVE_CACHE") or str(Path.home() / ".cache/richman/massive-stocks.sqlite3")
        return cls(api_key, Path(path).expanduser())

    def instruments(self) -> tuple[Instrument, ...]:
        return US_EQUITY_INSTRUMENTS

    def _available_session(self, now: datetime) -> date:
        prior_day = now.astimezone(NEW_YORK).date() - timedelta(days=1)
        return self._calendar.date_to_session(prior_day.isoformat(), direction="previous").date()

    def _bars_current(self, cache: CachedFeed[DailyBar], expected: date) -> bool:
        if cache.rows:
            return cache.rows[-1].sessionDate == expected
        return self._available_session(cache.fetched_at) == expected

    def _load_bars(self, symbol: str, expected: date) -> list[DailyBar]:
        start = expected - timedelta(days=540)
        sessions = {session.date() for session in self._calendar.sessions_in_range(start.isoformat(), expected.isoformat())}
        bars: dict[date, DailyBar] = {}
        for item in self._sdk.list_aggs(symbol, 1, "day", start, expected, adjusted=True, sort="desc", limit=1000):
            session = datetime.fromtimestamp(item.timestamp / 1000, NEW_YORK).date()
            if session not in sessions or session in bars or item.otc:
                continue
            bars[session] = DailyBar(
                sessionDate=session, open=item.open, high=item.high, low=item.low, close=item.close, volume=item.volume,
            )
            if len(bars) == HISTORY_SESSIONS:
                break
        return [bars[session] for session in sorted(bars)]

    def _load_news(self, symbol: str, now: datetime) -> list[News]:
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
                    yield news

        return latest_news(articles(), now)

    def _refresh[T: (DailyBar, News)](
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
            self._blocked_until[kind] = self._ticks() + REQUEST_WINDOW
            return None
        except (MassiveUnavailable, HTTPError, OSError, TypeError, ValueError, OverflowError):
            self._retry_after[key] = self._ticks() + REQUEST_WINDOW
            return cached
        self._cache.replace(db, key, updated)
        if not current(updated):
            self._retry_after[key] = self._ticks() + REQUEST_WINDOW
        return updated

    def snapshot(self, instrument_id: str) -> MarketData:
        symbol = self._instruments[instrument_id].symbol
        with self._lock, self._cache.connect() as db:
            now = self._clock().astimezone(UTC)
            expected = self._available_session(now)

            def news_current(feed: CachedFeed[News]) -> bool:
                return now - feed.fetched_at < NEWS_TTL

            try:
                market = self._refresh(
                    db, (instrument_id, "bars"), DailyBar, now,
                    lambda feed: self._bars_current(feed, expected), lambda: self._load_bars(symbol, expected),
                )
                news = self._refresh(
                    db, (instrument_id, "news"), News, now, news_current, lambda: self._load_news(symbol, now),
                )
            except MassiveAccessDenied:
                self._cache.clear(db)
                retry_at = self._ticks() + REQUEST_WINDOW
                self._blocked_until = {"bars": retry_at, "news": retry_at}
                market = news = None

            bars = market.rows if market is not None else []
            articles = latest_news(sorted(news.rows, key=lambda item: item.publishedAt, reverse=True), now) if news else []
            market_through = self._calendar.session_close(bars[-1].sessionDate.isoformat()).to_pydatetime() if bars else None
            return MarketData(
                bars=bars,
                news=articles,
                market_meta=_source_meta(
                    market.fetched_at if market else None, market_through,
                    market is not None and self._bars_current(market, expected),
                ),
                news_meta=_source_meta(
                    news.fetched_at if news else None, articles[0].publishedAt if articles else None,
                    news is not None and news_current(news),
                ),
            )
