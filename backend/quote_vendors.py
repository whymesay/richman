from collections.abc import Iterator
from datetime import UTC, date, datetime
from hashlib import sha256
from math import isfinite
from typing import Any

import httpx
import yfinance
from yfinance.data import YfData
from pydantic import HttpUrl
from yfinance.exceptions import YFException

from .market import NEWS_WINDOW
from .models import Instrument, News


type PriceRow = tuple[date, float, float, float, float, float | None]
VENUES = {"yfinance": "Yahoo Finance", "alpha_vantage": "Alpha Vantage"}
FEED_ERRORS = (YFException, httpx.HTTPError, OSError, AttributeError, KeyError, TypeError, ValueError, OverflowError)
TIMEOUT = 5.0


def _yahoo_ticker(instrument: Instrument) -> str:
    return instrument.symbol if instrument.assetClass == "equity" else f"{instrument.base}-USD"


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
                yield article
        except (KeyError, AttributeError, TypeError, ValueError, OverflowError, OSError):
            continue


class AlphaVantage:
    def __init__(self, key: str):
        self._key = key

    def _query(self, function: str, field: str, **params: str) -> Any:
        response = httpx.get("https://www.alphavantage.co/query", params={
            "function": function, "apikey": self._key, **params,
        }, timeout=TIMEOUT, follow_redirects=False, trust_env=False)
        try:
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            raise ValueError("Alpha Vantage data unavailable") from None
        if not isinstance(payload, dict) or field not in payload:
            raise ValueError("Alpha Vantage data unavailable")
        return payload[field]

    def equity_prices(self, instrument: Instrument, start: date, end: date) -> Iterator[PriceRow]:
        series = self._query("TIME_SERIES_DAILY_ADJUSTED", "Time Series (Daily)",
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
        series = self._query("DIGITAL_CURRENCY_DAILY", "Time Series (Digital Currency Daily)",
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
        rows = self._query("NEWS_SENTIMENT", "feed", tickers=symbol,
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
                    yield article
            except (KeyError, AttributeError, TypeError, ValueError):
                continue
