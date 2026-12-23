from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from os import environ
from pathlib import Path

from exchange_calendars import get_calendar
from pydantic import ValidationError

from .aihot import AIHotNews
from .alpaca_stocks import AlpacaUsEquityProvider, _coverage
from .alphapilot import equity_prices as alphapilot_prices
from .equity_session_cache import EquitySessionCache
from .intraday import CLOCK_SKEW, SessionCache, SessionData, extended_quote, yahoo_session
from .market import (
    EQUITY_BAR_DELAY, HISTORY_SESSIONS, LIVE_QUOTE_MAX_AGE, EquityCatalog, MarketData, MarketDataProvider,
    last_completed_equity_session, recent_news,
)
from .massive_stocks import MassiveUsEquityProvider
from .models import DailyBar, ExtendedQuote, Instrument, IntradaySeries, LatestQuote, News, SourceMeta
from .quote_vendors import FEED_ERRORS, VENUES, AlphaVantage, FeedLocks, Finnhub, PriceRow, yahoo_news, yahoo_prices
from .stock_cache import CachedFeed
from .vendor_config import vendor_order


EQUITY_VENDORS = ("yfinance", "alpha_vantage", "finnhub", "alpaca", "massive", "alphapilot")
NEWS_VENDORS = ("yfinance", "alpha_vantage", "finnhub", "aihot", "massive")
_UNAVAILABLE = SourceMeta(source="none", fetchedAt=None, through=None, status="unavailable")
_RETRY = timedelta(minutes=1)
_NEWS_TTL = timedelta(minutes=10)


type PriceLoader = Callable[[Instrument, date, date], Iterable[PriceRow]]
type NewsLoader = Callable[[Instrument, datetime], Iterable[News]]


class _RemoteEquity:
    def __init__(self, name: str, load: PriceLoader, catalog: EquityCatalog, credential: str = ""):
        self._name = name
        self._load = load
        self._catalog = catalog
        self._calendar = get_calendar("XNYS")
        self._history: dict[str, CachedFeed[DailyBar]] = {}
        self._retry_at: dict[str, datetime] = {}
        self._locks = FeedLocks()
        path = environ.get("RICHMAN_EQUITY_SESSION_CACHE", "").strip()
        try:
            self._cache = EquitySessionCache(Path(path).expanduser(), name, credential) if path else None
        except (RuntimeError, OSError):
            # A missing home directory must not prevent the vendor from starting.
            self._cache = None

    def _load_bars(self, instrument: Instrument, sessions: list[date]) -> list[DailyBar]:
        dates = set(sessions)
        bars = {}
        for day, open_, high, low, close, volume in self._load(instrument, sessions[0], sessions[-1] + timedelta(days=1)):
            if day not in dates:
                continue
            try:
                bars[day] = DailyBar(sessionDate=day, open=open_, high=high, low=low, close=close, volume=volume)
            except ValidationError:
                continue
        return [bars[day] for day in sessions if day in bars]

    def snapshot(self, instrument_id: str) -> MarketData:
        now = datetime.now(UTC)
        expected = last_completed_equity_session(self._calendar, now)
        with self._locks.for_key(instrument_id):
            cached = self._history.get(instrument_id)
            bars = cached.rows if cached else []
            if _coverage(bars) != (expected, HISTORY_SESSIONS) and now >= self._retry_at.get(instrument_id, now):
                instrument = self._catalog[instrument_id]
                sessions = list(self._calendar.sessions_window(expected.isoformat(), -HISTORY_SESSIONS).date)
                hit = None
                if self._cache:
                    ready = self._calendar.session_close(expected.isoformat()).to_pydatetime() + EQUITY_BAR_DELAY
                    hit = self._cache.read(instrument, sessions, ready, now)
                if hit:
                    cached = self._history[instrument_id] = hit
                    bars = hit.rows
                else:
                    self._retry_at[instrument_id] = now + _RETRY
                    try:
                        with self._locks.upstream:
                            updated = self._load_bars(instrument, sessions)
                    except FEED_ERRORS:
                        updated = None
                    if updated is not None and _coverage(updated) >= _coverage(bars):
                        cached = self._history[instrument_id] = CachedFeed(now, updated)
                        bars = updated
                        if self._cache:
                            self._cache.save(instrument, sessions, cached)
        last = bars[-1].sessionDate if bars else None
        through = self._calendar.session_close(last.isoformat()).to_pydatetime() if last else None
        if last is not None:
            status = "fresh" if last == expected else "stale"
        else:
            status = "empty" if cached and last_completed_equity_session(self._calendar, cached.fetched_at) == expected else "unavailable"
        return MarketData(bars=bars, news=(), news_meta=_UNAVAILABLE, market_meta=SourceMeta(
            source=self._name, venue=VENUES[self._name], fetchedAt=cached.fetched_at if cached else None,
            through=through, status=status,
        ))


class _EquityVendors:
    def __init__(
        self, order: tuple[str, ...], reads: dict[str, Callable[[str], MarketData]],
        alpaca: AlpacaUsEquityProvider | None, default_news: MassiveUsEquityProvider | None,
        finnhub: Finnhub | None, catalog: EquityCatalog,
    ):
        self._names = order
        self._catalog = catalog
        self._reads = {name: reads[name] for name in order if name in reads}
        self._default_news = default_news
        self._calendar = get_calendar("XNYS")
        self.intraday_price = alpaca.intraday_price if alpaca else None
        self._finnhub = finnhub
        self._yahoo = SessionCache(yahoo_session) if "yfinance" in order else None

    def intraday_series(self, instrument: Instrument) -> IntradaySeries | None:
        return self._yahoo.get(instrument).series if self._yahoo else None

    def cached_session(self, instrument: Instrument) -> SessionData:
        return self._yahoo.peek(instrument) if self._yahoo else SessionData()

    def extended_quote(self, instrument: Instrument) -> ExtendedQuote | None:
        if not self._yahoo:
            return None
        data = self._yahoo.get(instrument)
        return extended_quote(data, datetime.now(UTC))

    def latest_quote(self, instrument: Instrument) -> LatestQuote | None:
        latest = None
        now = datetime.now(UTC)
        for name in self._names:
            if name == "finnhub" and self._finnhub:
                price = self._finnhub.latest_quote(instrument)
            elif name == "yfinance" and self._yahoo:
                price = self._yahoo.get(instrument).quote
            else:
                continue
            if price is None or price.asOf > now + CLOCK_SKEW:
                continue
            if latest is None or latest.asOf < price.asOf:
                latest = price
            if now - price.asOf <= LIVE_QUOTE_MAX_AGE:
                break
        return latest

    def instruments(self) -> tuple[Instrument, ...]:
        return self._catalog.instruments()

    def snapshot_from(self, instrument_id: str, vendor: str) -> MarketData | None:
        load = self._reads.get(vendor)
        return load(instrument_id) if load is not None else None

    def snapshot(self, instrument_id: str, *, include_news: bool = True) -> MarketData:
        best = None
        news = None
        for name, load in self._reads.items():
            if include_news and name == "massive" and self._default_news is not None:
                news = result = self._default_news.snapshot(instrument_id)
            else:
                result = load(instrument_id)
            if best is None or _coverage(result.bars) > _coverage(best.bars):
                best = result
            if result.market_meta.status == "fresh" and len(result.bars) == HISTORY_SESSIONS:
                recent = self._calendar.sessions_window(result.bars[-1].sessionDate.isoformat(), -HISTORY_SESSIONS)
                if result.bars[0].sessionDate == recent[0].date():
                    best = result
                    break
        if best is None:
            best = MarketData((), (), _UNAVAILABLE.model_copy(update={"source": self._names[0]}), _UNAVAILABLE)
        if include_news and self._default_news is not None:
            if news is None:
                news = self._default_news.snapshot(instrument_id, include_bars=False)
            best = replace(best, news=news.news, news_meta=news.news_meta)
        return best


def price_snapshot(feed: MarketDataProvider, instrument_id: str) -> MarketData:
    if isinstance(feed, (AlpacaUsEquityProvider, MassiveUsEquityProvider, _EquityVendors)):
        return feed.snapshot(instrument_id, include_news=False)
    return feed.snapshot(instrument_id)


class NewsVendors:
    def __init__(
        self, order: tuple[str, ...], remote: dict[str, NewsLoader],
        massive: MassiveUsEquityProvider | None,
    ):
        self._order = order
        self._remote = remote
        self._massive = massive
        self._cache: dict[tuple[str, str], tuple[datetime, MarketData]] = {}
        self._locks = FeedLocks()

    def _read(self, name: str, instrument: Instrument, data: MarketData, aihot: AIHotNews | None) -> MarketData | None:
        if name == "massive" and self._massive is not None and instrument.assetClass == "equity":
            return self._massive.snapshot(instrument.id, include_bars=False)
        if name == "aihot" and aihot is not None and instrument.id in aihot.queries:
            return aihot.apply(instrument.id, data)
        if name == "finnhub" and instrument.assetClass != "equity":
            return None
        if (load := self._remote.get(name)) is None:
            return None
        key = (name, instrument.id)
        with self._locks.for_key(key):
            now = datetime.now(UTC)
            cached = self._cache.get(key)
            if cached is not None and now < cached[0]:
                return cached[1]
            try:
                with self._locks.upstream:
                    articles = tuple(load(instrument, now))
            except FEED_ERRORS:
                result = MarketData((), (), _UNAVAILABLE, _UNAVAILABLE.model_copy(update={"source": name}))
                delay = _RETRY
            else:
                meta = SourceMeta(source=name, fetchedAt=now, through=None, status="fresh" if articles else "empty")
                result = MarketData((), articles, _UNAVAILABLE, meta)
                delay = _NEWS_TTL
            self._cache[key] = (now + delay, result)
            return result

    def apply(self, instrument: Instrument, data: MarketData, aihot: AIHotNews | None) -> MarketData:
        best: tuple[Sequence[News], SourceMeta] = (), _UNAVAILABLE.model_copy(update={"source": self._order[0]})
        for name in self._order:
            result = self._read(name, instrument, data, aihot)
            if result is None:
                continue
            articles = recent_news(result)
            if articles and result.news_meta.status == "fresh":
                return replace(data, news=articles, news_meta=result.news_meta)
            if not best[0] and (articles or best[1].status == "unavailable" and result.news_meta.status != "unavailable"):
                best = articles, result.news_meta
        return replace(data, news=best[0], news_meta=best[1])


def equity_and_news_from_env(
    *, alpaca_key_id: str = "", alpaca_secret_key: str = "", massive_key: str = "", alpha_key: str = "",
    finnhub_key: str = "", equity_order: tuple[str, ...] = (), news_order: tuple[str, ...] = (),
    catalog: EquityCatalog | None = None,
) -> tuple[MarketDataProvider | None, NewsVendors | None]:
    catalog = catalog or EquityCatalog()
    equity_order = equity_order or vendor_order("RICHMAN_EQUITY_VENDORS", EQUITY_VENDORS)
    news_order = news_order or vendor_order("RICHMAN_NEWS_VENDORS", NEWS_VENDORS)
    massive = (
        MassiveUsEquityProvider.from_env(massive_key, catalog=catalog)
        if not equity_order or not news_order or "massive" in (*equity_order, *news_order) else None
    )
    key_id, secret_key = alpaca_key_id.strip(), alpaca_secret_key.strip()
    alpaca = (
        AlpacaUsEquityProvider(key_id, secret_key, massive if not equity_order else None, catalog=catalog)
        if key_id and secret_key and (not equity_order or "alpaca" in equity_order) else None
    )
    alpha_key = alpha_key.strip()
    alpha = AlphaVantage(alpha_key) if alpha_key and "alpha_vantage" in (*equity_order, *news_order) else None
    finnhub_key = finnhub_key.strip()
    finnhub = Finnhub(finnhub_key) if finnhub_key and "finnhub" in (*equity_order, *news_order) else None
    equity: MarketDataProvider | None = alpaca or massive
    if equity_order:
        prices = {}
        if alpaca is not None:
            prices["alpaca"] = alpaca.snapshot
        if massive is not None and "massive" in equity_order:
            prices["massive"] = partial(massive.snapshot, include_news=False)
        if "yfinance" in equity_order:
            prices["yfinance"] = _RemoteEquity("yfinance", yahoo_prices, catalog).snapshot
        if "alphapilot" in equity_order:
            prices["alphapilot"] = _RemoteEquity("alphapilot", alphapilot_prices, catalog).snapshot
        if alpha is not None and "alpha_vantage" in equity_order:
            prices["alpha_vantage"] = _RemoteEquity("alpha_vantage", alpha.equity_prices, catalog, alpha_key).snapshot
        if finnhub is not None and "finnhub" in equity_order:
            prices["finnhub"] = _RemoteEquity("finnhub", finnhub.equity_prices, catalog, finnhub_key).snapshot
        equity = _EquityVendors(equity_order, prices, alpaca, massive if not news_order else None,
                               finnhub if "finnhub" in equity_order else None, catalog)

    if not news_order:
        return equity, None
    remote: dict[str, NewsLoader] = {"yfinance": yahoo_news}
    if alpha is not None:
        remote["alpha_vantage"] = alpha.news
    if finnhub is not None and "finnhub" in news_order:
        remote["finnhub"] = finnhub.news
    return equity, NewsVendors(news_order, remote, massive)
