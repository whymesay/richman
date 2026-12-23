from collections.abc import Hashable, Iterator
from datetime import UTC, date, datetime, time
from hashlib import sha256
from math import isfinite
from threading import BoundedSemaphore, Lock
from time import monotonic
from typing import Any
from weakref import WeakValueDictionary

import httpx
import yfinance
from yfinance.data import YfData
from pydantic import HttpUrl
from yfinance.exceptions import YFException

from .market import NEWS_WINDOW
from .news_content import capture_market
from .models import Instrument, LatestQuote, News
from .provider_permissions import (
    PermissionGate, ProviderPermissionDenied, is_permission_message, is_rate_limit_message, permission_message,
    response_retry_after,
)


type PriceRow = tuple[date, float, float, float, float, float | None]
VENUES = {"yfinance": "Yahoo Finance", "alpha_vantage": "Alpha Vantage", "finnhub": "Finnhub",
          "alphapilot": "AlphaPilot"}
FEED_ERRORS = (YFException, httpx.HTTPError, OSError, AttributeError, KeyError, TypeError, ValueError, OverflowError)
TIMEOUT = 5.0
_QUOTE_TTL = 30


class FeedLocks:
    """Coalesce reads for one cache key and limit simultaneous upstream requests."""

    def __init__(self):
        self._guard = Lock()
        self._locks: WeakValueDictionary[Hashable, Lock] = WeakValueDictionary()
        self.upstream = BoundedSemaphore(4)

    def for_key(self, key: Hashable) -> Lock:
        with self._guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = self._locks[key] = Lock()
            return lock


def _yahoo_ticker(instrument: Instrument) -> str:
    return instrument.symbol.replace(".", "-") if instrument.assetClass == "equity" else f"{instrument.base}-USD"


def yahoo_prices(instrument: Instrument, start: date, end: date) -> Iterator[PriceRow]:
    frame = yfinance.Ticker(_yahoo_ticker(instrument)).history(
        start=start.isoformat(), end=end.isoformat(), interval="1d", auto_adjust=False, actions=False,
        timeout=TIMEOUT, raise_errors=True,
    )
    for row in frame.itertuples():
        prices = row.Open, row.High, row.Low, row.Close
        if all(isfinite(price) and price > 0 for price in prices):
            yield row.Index.date(), *prices, row.Volume if isfinite(row.Volume) else None


def _article(source: str, id_: str, title: str, publisher: str, url: HttpUrl, published: datetime) -> News | None:
    if title and publisher and url.username is None and url.password is None:
        return News(id=f"{source}:{id_}", title=title, publisher=publisher, url=url, publishedAt=published)
    return None


def yahoo_news(instrument: Instrument, _now: datetime) -> Iterator[News]:
    symbol = _yahoo_ticker(instrument)
    # 仅使用 NewsVendors 的定时缓存，确保过期后重新查询 Yahoo。
    payload = YfData().get_raw_json("https://query2.finance.yahoo.com/v1/finance/search", params={
        "q": symbol, "quotesCount": 0, "newsCount": 50, "listsCount": 0, "recommendedCount": 0,
        "quotesQueryId": "tss_match_phrase_query", "newsQueryId": "news_cie_vespa", "enableCb": True,
        "enableFuzzyQuery": False, "enableNavLinks": False, "enableResearchReports": False, "enableCulturalAssets": False,
    }, timeout=TIMEOUT)
    rows = payload.get("news") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Invalid Yahoo news feed")
    for item in rows[:50]:
        try:
            tickers = item["relatedTickers"]
            if not isinstance(tickers, list) or symbol not in tickers or not isinstance(item["uuid"], str) or not item["uuid"]:
                continue
            article = _article("yfinance", item["uuid"], item["title"].strip(), item["publisher"].strip(),
                               HttpUrl(item["link"]), datetime.fromtimestamp(item["providerPublishTime"], UTC))
            if article is not None:
                capture_market(article, "yfinance", instrument.id, item.get("summary"), item.get("authors"))
                yield article
        except (KeyError, AttributeError, TypeError, ValueError, OverflowError, OSError):
            continue


class AlphaVantage:
    def __init__(self, key: str, permissions: PermissionGate | None = None):
        self._key = key
        self._permissions = permissions or PermissionGate()

    def _query(self, function: str, field: str, *, capability: str | None = None, **params: str) -> Any:
        capability = capability or function.casefold()
        self._permissions.ensure(capability)
        response = httpx.get("https://www.alphavantage.co/query", params={
            "function": function, "apikey": self._key, **params,
        }, timeout=TIMEOUT, follow_redirects=False, trust_env=False)
        try:
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            if response.status_code in (401, 403, 451):
                self._permissions.block(capability, response.status_code, retry_after=response_retry_after(response))
                raise ProviderPermissionDenied(capability) from None
            if response.status_code == 429:
                self._permissions.block(capability, response.status_code, retry_after=response_retry_after(response))
            raise ValueError("Alpha Vantage data unavailable") from None
        message = permission_message(payload)
        if is_rate_limit_message(message):
            self._permissions.block(capability, 429)
            raise ProviderPermissionDenied(capability) from None
        if is_permission_message(message):
            self._permissions.block(capability, 403)
            raise ProviderPermissionDenied(capability) from None
        if not isinstance(payload, dict) or field not in payload:
            raise ValueError("Alpha Vantage data unavailable")
        self._permissions.success(capability)
        return payload[field]

    def usd_rate(self, quote: str) -> tuple[datetime, float]:
        row = self._query("CURRENCY_EXCHANGE_RATE", "Realtime Currency Exchange Rate", capability="fx",
                          from_currency="USD", to_currency=quote)
        if (row["1. From_Currency Code"] != "USD" or row["3. To_Currency Code"] != quote
                or row["7. Time Zone"] != "UTC" or isinstance(row["5. Exchange Rate"], bool)):
            raise ValueError("Invalid Alpha Vantage currency pair")
        observed = datetime.strptime(row["6. Last Refreshed"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
        rate = float(row["5. Exchange Rate"])
        if not isfinite(rate) or rate <= 0:
            raise ValueError("Invalid Alpha Vantage rate")
        return observed, rate

    def equity_prices(self, instrument: Instrument, start: date, end: date) -> Iterator[PriceRow]:
        series = self._query("TIME_SERIES_DAILY_ADJUSTED", "Time Series (Daily)", capability="equity_daily_adjusted",
                             symbol=instrument.symbol, outputsize="full")
        if not isinstance(series, dict):
            raise ValueError("Invalid Alpha Vantage daily series")
        factor = 1.0
        # The adjusted close includes dividends. Use the split coefficients to adjust raw OHLCV instead.
        for label in sorted(series, reverse=True):
            day = date.fromisoformat(label)
            if day >= end:
                continue
            if day < start:
                break
            item = series[label]
            split = float(item["8. split coefficient"])
            if not isfinite(split) or split <= 0:
                raise ValueError("Invalid Alpha Vantage split coefficient")
            try:
                prices = tuple(float(item[key]) / factor for key in ("1. open", "2. high", "3. low", "4. close"))
                volume = item.get("6. volume")
                yield day, *prices, float(volume) * factor if volume is not None else None
            except (KeyError, TypeError, ValueError):
                pass
            factor *= split

    def crypto_prices(self, instrument: Instrument, start: date, end: date) -> Iterator[PriceRow]:
        series = self._query("DIGITAL_CURRENCY_DAILY", "Time Series (Digital Currency Daily)", capability="crypto_daily",
                             symbol=instrument.base or "", market=instrument.currency)
        if not isinstance(series, dict):
            raise ValueError("Invalid Alpha Vantage crypto series")
        columns = ("1. open", "2. high", "3. low", "4. close")
        quoted_columns = tuple(f"{index}a. {name} ({instrument.currency})"
                               for index, name in enumerate(("open", "high", "low", "close"), 1))
        for label, item in series.items():
            try:
                day = date.fromisoformat(label)
                if start <= day < end:
                    prices = tuple(float(item[key]) for key in (columns if "1. open" in item else quoted_columns))
                    volume = item.get("5. volume")
                    yield day, *prices, float(volume) if volume is not None else None
            except (KeyError, TypeError, ValueError):
                continue

    def news(self, instrument: Instrument, now: datetime) -> Iterator[News]:
        symbol = instrument.symbol if instrument.assetClass == "equity" else f"CRYPTO:{instrument.base}"
        rows = self._query("NEWS_SENTIMENT", "feed", capability="news", tickers=symbol,
                           time_from=(now - NEWS_WINDOW).strftime("%Y%m%dT%H%M"), sort="LATEST", limit="50")
        if not isinstance(rows, list):
            raise ValueError("Invalid Alpha Vantage news feed")
        for item in rows[:50]:
            try:
                url = HttpUrl(item["url"])
                uid = sha256(str(url).encode()).hexdigest()
                published = datetime.strptime(item["time_published"], "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
                article = _article("alpha_vantage", uid, item["title"].strip(), item["source"].strip(), url, published)
                if article is not None:
                    capture_market(article, "alpha_vantage", instrument.id, item.get("summary"), item.get("authors"))
                    yield article
            except (KeyError, AttributeError, TypeError, ValueError):
                continue


class Finnhub:
    def __init__(self, key: str, permissions: PermissionGate | None = None):
        self._key = key
        self._permissions = permissions or PermissionGate()
        self._quotes: dict[str, tuple[float, LatestQuote | None]] = {}
        self._quote_locks = FeedLocks()

    def _query(self, path: str, params: dict[str, str | int], *, capability: str | None = None) -> Any:
        capability = capability or path
        self._permissions.ensure(capability)
        response = httpx.get(
            f"https://finnhub.io/api/v1/{path}", params=params, headers={"X-Finnhub-Token": self._key},
            timeout=TIMEOUT, follow_redirects=False, trust_env=False,
        )
        if response.status_code in (401, 403, 451):
            self._permissions.block(capability, response.status_code, retry_after=response_retry_after(response))
            raise ProviderPermissionDenied(capability)
        if response.status_code == 429:
            self._permissions.block(capability, response.status_code, retry_after=response_retry_after(response))
            raise ProviderPermissionDenied(capability)
        response.raise_for_status()
        payload = response.json()
        message = permission_message(payload)
        if is_rate_limit_message(message):
            self._permissions.block(capability, 429)
            raise ProviderPermissionDenied(capability)
        if is_permission_message(message):
            self._permissions.block(capability, 403)
            raise ProviderPermissionDenied(capability)
        self._permissions.success(capability)
        return payload

    def _load_quote(self, instrument: Instrument) -> LatestQuote | None:
        payload = self._query("quote", {"symbol": instrument.symbol}, capability="quote")
        if not isinstance(payload, dict):
            return None
        price, stamp = payload.get("c"), payload.get("t")
        if type(price) not in (int, float) or type(stamp) is not int or stamp <= 0:
            return None
        previous = payload.get("pc")
        change = (price / previous - 1) * 100 if type(previous) in (int, float) and isfinite(previous) and previous > 0 else None
        return LatestQuote(source="finnhub", price=price, asOf=datetime.fromtimestamp(stamp, UTC),
                           dayChangePct=change if change is None or isfinite(change) else None)

    def latest_quote(self, instrument: Instrument) -> LatestQuote | None:
        with self._quote_locks.for_key(instrument.symbol):
            now = monotonic()
            cached = self._quotes.get(instrument.symbol)
            if cached is not None and now < cached[0]:
                return cached[1]
            try:
                with self._quote_locks.upstream:
                    quote = self._load_quote(instrument)
            except FEED_ERRORS:
                quote = None
            self._quotes[instrument.symbol] = (monotonic() + _QUOTE_TTL, quote)
            return quote

    def equity_prices(self, instrument: Instrument, start: date, end: date) -> Iterator[PriceRow]:
        payload = self._query("stock/candle", {
            "symbol": instrument.symbol, "resolution": "D",
            "from": int(datetime.combine(start, time.min, UTC).timestamp()),
            "to": int(datetime.combine(end, time.min, UTC).timestamp()) - 1,
        }, capability="equity_daily")
        if not isinstance(payload, dict) or payload.get("s") not in ("ok", "no_data"):
            raise ValueError("Invalid Finnhub candle response")
        if payload["s"] == "no_data":
            return
        columns = [payload.get(field) for field in ("t", "o", "h", "l", "c", "v")]
        if not all(isinstance(column, list) for column in columns):
            raise ValueError("Invalid Finnhub candle columns")
        for stamp, open_, high, low, close, volume in zip(*columns, strict=True):
            if type(stamp) is not int:
                continue
            try:
                day = datetime.fromtimestamp(stamp, UTC).date()
            except (OSError, OverflowError, ValueError):
                continue
            if start <= day < end:
                yield day, open_, high, low, close, volume

    def news(self, instrument: Instrument, now: datetime) -> Iterator[News]:
        rows = self._query("company-news", {
            "symbol": instrument.symbol, "from": (now - NEWS_WINDOW).date().isoformat(), "to": now.date().isoformat(),
        }, capability="news")
        if not isinstance(rows, list):
            raise ValueError("Invalid Finnhub company news response")
        for item in rows:
            try:
                if type(item["id"]) is not int or type(item["datetime"]) is not int:
                    continue
                published = datetime.fromtimestamp(item["datetime"], UTC)
                article = _article("finnhub", str(item["id"]), item["headline"].strip(), item["source"].strip(),
                                   HttpUrl(item["url"]), published)
                if article is not None:
                    capture_market(article, "finnhub", instrument.id, item.get("summary"), item.get("authors"))
                    yield article
            except (KeyError, AttributeError, OSError, OverflowError, TypeError, ValueError):
                continue
