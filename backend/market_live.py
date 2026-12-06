import asyncio
import json
from base64 import b64decode
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import aclosing, asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from math import isfinite
from urllib.parse import urlencode

from google.protobuf.message import DecodeError
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException
from yfinance.pricing_pb2 import PricingData

from .credentials import ApiCredential, CredentialStore
from .crypto import CRYPTO_VENDORS
from .live import FeedInactive, FeedUnavailable
from .market import NEW_YORK, equity_calendar
from .market_vendors import EQUITY_VENDORS
from .models import Instrument, LatestQuote
from .vendor_config import vendor_order


UPSTREAM_ERRORS = (FeedUnavailable, WebSocketException, OSError, TimeoutError)
CRYPTO_FEEDS = {"USD": ("coinbase",), "USDT": ("okx", "binance")}
EQUITY_QUOTE_SILENCE = timedelta(seconds=90)


def _json(raw: str | bytes):
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _quote(source: str, price: object, stamp: object, change: float | None = None) -> LatestQuote | None:
    if type(price) not in (int, float, str) or type(stamp) not in (int, str):
        return None
    try:
        if isinstance(stamp, str) and not stamp.isdecimal():
            as_of = datetime.fromisoformat(stamp)
        elif int(stamp) > 0:
            as_of = datetime.fromtimestamp(int(stamp) / 1000, UTC)
        else:
            return None
        return LatestQuote(source=source, price=price, asOf=as_of, dayChangePct=change)
    except (ValueError, OSError, OverflowError):
        return None


async def _crypto_feed(source: str, product: str) -> AsyncGenerator[LatestQuote, None]:
    if source == "coinbase":
        url = "wss://ws-feed.exchange.coinbase.com"
        subscribe = {"type": "subscribe", "product_ids": [product], "channels": ["ticker"]}
    elif source == "okx":
        url = "wss://ws.okx.com/ws/v5/public"
        subscribe = {"op": "subscribe", "args": [{"channel": "tickers", "instId": product}]}
    else:
        url = f"wss://data-stream.binance.vision/ws/{product.lower()}@ticker"
        subscribe = None

    async with connect(url, open_timeout=6, close_timeout=2) as stream:
        if subscribe:
            await stream.send(json.dumps(subscribe))
        while True:
            async with asyncio.timeout(25):
                while True:
                    row = _json(await stream.recv())
                    if not isinstance(row, dict):
                        continue
                    if row.get("type") == "error" or row.get("event") == "error":
                        raise FeedUnavailable
                    if source == "coinbase" and row.get("type") == "ticker" and row.get("product_id") == product:
                        quote = _quote(source, row.get("price"), row.get("time"))
                    elif source == "okx" and isinstance(rows := row.get("data"), list) and rows:
                        ticker = rows[0]
                        quote = (_quote(source, ticker.get("last"), ticker.get("ts"))
                                 if isinstance(ticker, dict) and ticker.get("instId") == product else None)
                    elif source == "binance" and row.get("e") == "24hrTicker" and row.get("s") == product:
                        quote = _quote(source, row.get("c"), row.get("E"))
                    else:
                        continue
                    if quote is not None:
                        break
            yield quote


async def crypto_quotes(instrument: Instrument) -> AsyncGenerator[LatestQuote, None]:
    supported = CRYPTO_FEEDS.get(instrument.currency)
    if not supported or not instrument.base:
        raise FeedInactive
    order = (vendor_order("RICHMAN_CRYPTO_VENDORS", CRYPTO_VENDORS) or
             vendor_order("RICHMAN_CRYPTO_SOURCES", CRYPTO_VENDORS))
    sources = tuple(source for source in order if source in supported) or supported
    for source in sources:
        separator = "" if source == "binance" else "-"
        async with aclosing(_crypto_feed(source, f"{instrument.base}{separator}{instrument.currency}")) as updates:
            try:
                async for quote in updates:
                    yield quote
            except UPSTREAM_ERRORS:
                continue
    raise FeedUnavailable


def _equity_feeds(store: CredentialStore) -> Iterator[tuple[str, ApiCredential]]:
    for vendor in vendor_order("RICHMAN_EQUITY_VENDORS", EQUITY_VENDORS):
        if vendor == "alpaca" and (credential := store.get("alpaca")).key and credential.secret:
            yield "alpaca_iex", credential
        elif vendor == "finnhub" and (credential := store.get("finnhub")).key:
            yield "finnhub", credential
    yield "yfinance", ApiCredential("")


def _equity_prices(source: str, raw: object) -> Iterator[tuple[str, LatestQuote]]:
    if source == "yfinance":
        if not isinstance(raw, dict) or not isinstance(encoded := raw.get("message"), str):
            return
        try:
            row = PricingData.FromString(b64decode(encoded, validate=True))
        except (ValueError, DecodeError):
            return
        change = row.change_percent if isfinite(row.change_percent) else None
        if row.id and (quote := _quote(source, row.price, row.time, change)):
            yield row.id, quote
    elif source == "finnhub" and isinstance(raw, dict):
        if raw.get("type") == "error":
            raise FeedUnavailable
        if raw.get("type") == "trade" and isinstance(rows := raw.get("data"), list):
            for row in rows:
                if isinstance(row, dict) and isinstance(symbol := row.get("s"), str):
                    if quote := _quote(source, row.get("p"), row.get("t")):
                        yield symbol, quote
    elif source == "alpaca_iex" and isinstance(raw, list):
        for row in raw:
            if not isinstance(row, dict):
                continue
            if row.get("T") == "error":
                raise FeedUnavailable
            if row.get("T") == "t" and isinstance(symbol := row.get("S"), str):
                if quote := _quote(source, row.get("p"), row.get("t")):
                    yield symbol, quote


async def _equity_feed(
    source: str, credential: ApiCredential, symbols: tuple[str, ...],
) -> AsyncGenerator[tuple[str, LatestQuote], None]:
    if source == "alpaca_iex":
        url = "wss://stream.data.alpaca.markets/v2/iex"
    elif source == "finnhub":
        url = f"wss://ws.finnhub.io?{urlencode({'token': credential.key})}"
    else:
        url = "wss://streamer.finance.yahoo.com/?version=2"
    async with connect(url, open_timeout=6, close_timeout=2) as stream:
        if source == "alpaca_iex":
            await stream.send(json.dumps({"action": "auth", "key": credential.key, "secret": credential.secret}))
            async with asyncio.timeout(6):
                while True:
                    raw = _json(await stream.recv())
                    rows = [row for row in raw if isinstance(row, dict)] if isinstance(raw, list) else []
                    if any(row.get("T") == "error" for row in rows):
                        raise FeedUnavailable
                    if any(row.get("T") == "success" and row.get("msg") == "authenticated" for row in rows):
                        break
            await stream.send(json.dumps({"action": "subscribe", "trades": symbols}))
        elif source == "finnhub":
            for symbol in symbols:
                await stream.send(json.dumps({"type": "subscribe", "symbol": symbol}))
        else:
            subscribe = json.dumps({"subscribe": symbols})
            await stream.send(subscribe)

        while True:
            try:
                async with asyncio.timeout(15 if source == "yfinance" else None):
                    raw = _json(await stream.recv())
            except TimeoutError:
                if source != "yfinance":
                    raise
                await stream.send(subscribe)
                continue
            for tick in _equity_prices(source, raw):
                yield tick


@lru_cache(maxsize=8)
def _equity_hours(day: date) -> tuple[datetime, datetime, datetime]:
    calendar = equity_calendar(day.year)
    session = calendar.date_to_session(day, direction="next")
    return (calendar.session_open(session).to_pydatetime(), calendar.session_close(session).to_pydatetime(),
            calendar.session_open(calendar.next_session(session)).to_pydatetime())


def _equity_timeout(now: datetime, last_update: datetime) -> float:
    opens, closes, next_open = _equity_hours(now.astimezone(NEW_YORK).date())
    deadline = max(opens, last_update) + EQUITY_QUOTE_SILENCE
    if now >= closes or deadline >= closes:
        deadline = next_open + EQUITY_QUOTE_SILENCE
    return (deadline - now).total_seconds()


class _SharedEquityFeed:
    def __init__(self, source: str, credential: ApiCredential, symbols: tuple[str, ...], clock: Callable[[], datetime]):
        self.latest: dict[str, LatestQuote] = {}
        self.last_updates: dict[str, datetime] = {}
        self.listeners: dict[str, set[asyncio.Queue[LatestQuote | None]]] = {}
        self.task = asyncio.create_task(self._run(source, credential, symbols, clock))

    @staticmethod
    def _offer(queue: asyncio.Queue[LatestQuote | None], quote: LatestQuote | None) -> None:
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(quote)

    async def _run(self, source: str, credential: ApiCredential, symbols: tuple[str, ...], clock: Callable[[], datetime]) -> None:
        try:
            async with aclosing(_equity_feed(source, credential, symbols)) as ticks:
                async for symbol, quote in ticks:
                    if symbol not in symbols:
                        continue
                    previous = self.latest.get(symbol)
                    if previous and (quote.asOf < previous.asOf or quote == previous):
                        continue
                    self.latest[symbol] = quote
                    listeners = self.listeners.get(symbol)
                    if listeners:
                        if previous is None or quote.asOf > previous.asOf:
                            self.last_updates[symbol] = clock()
                        for queue in listeners:
                            self._offer(queue, quote)
        except UPSTREAM_ERRORS:
            pass
        finally:
            for queues in self.listeners.values():
                for queue in queues:
                    self._offer(queue, None)


class EquityQuotes:
    """Share one connection per vendor while each symbol follows its own fallback chain."""

    def __init__(self, symbols: tuple[str, ...], credentials: CredentialStore, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self._symbols = symbols
        self._credentials = credentials
        self._clock = clock
        self._feeds: dict[tuple[str, ApiCredential], _SharedEquityFeed] = {}

    @asynccontextmanager
    async def _subscribe(
        self, symbol: str, source: str, credential: ApiCredential,
    ) -> AsyncGenerator[tuple[_SharedEquityFeed, asyncio.Queue[LatestQuote | None]]]:
        key = (source, credential)
        feed = self._feeds.get(key)
        if feed is None or feed.task.done():
            feed = self._feeds[key] = _SharedEquityFeed(source, credential, self._symbols, self._clock)
        queue: asyncio.Queue[LatestQuote | None] = asyncio.Queue(maxsize=1)
        listeners = feed.listeners.setdefault(symbol, set())
        listeners.add(queue)
        if quote := feed.latest.get(symbol):
            queue.put_nowait(quote)
        try:
            yield feed, queue
        finally:
            listeners.remove(queue)
            if not listeners:
                del feed.listeners[symbol]
                feed.last_updates.pop(symbol, None)
            if not feed.listeners:
                if self._feeds.get(key) is feed:
                    del self._feeds[key]
                feed.task.cancel()
                await asyncio.gather(feed.task, return_exceptions=True)

    async def updates(self, symbol: str) -> AsyncGenerator[LatestQuote, None]:
        if symbol not in self._symbols:
            raise FeedInactive
        latest = None
        for source, credential in _equity_feeds(self._credentials):
            async with self._subscribe(symbol, source, credential) as (feed, queue):
                started = self._clock()
                while True:
                    last_update = max(started, feed.last_updates.get(symbol, started))
                    delay = _equity_timeout(self._clock(), last_update)
                    if delay <= 0:
                        break
                    try:
                        async with asyncio.timeout(delay):
                            quote = await queue.get()
                    except TimeoutError:
                        continue
                    if quote is None:
                        break
                    if latest is None or (quote.asOf >= latest.asOf and quote != latest):
                        latest = quote
                        yield quote
        raise FeedUnavailable
