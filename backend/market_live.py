import asyncio
import json
from base64 import b64decode
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import aclosing, asynccontextmanager
from datetime import UTC, datetime, timedelta
from math import isfinite
from os import getenv
from urllib.parse import urlencode

import httpx
from google.protobuf.message import DecodeError
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException
from yfinance.pricing_pb2 import PricingData

from .credentials import ApiCredential, CredentialStore
from .crypto import CRYPTO_VENDORS
from .intraday import CLOCK_SKEW, SessionData, streamed_quote
from .live import FeedInactive, FeedUnavailable
from .market import NEW_YORK, equity_hours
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


COINBASE_INTERVAL = 15
COINBASE_RECHECK = 8


async def _coinbase_snapshot(product: str, client: httpx.AsyncClient) -> LatestQuote:
    try:
        response = await client.get(f"https://api.exchange.coinbase.com/products/{product}/ticker")
        response.raise_for_status()
        row = response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise FeedUnavailable from error
    if isinstance(row, dict) and row.get("product_id", product) == product:
        if quote := _quote("coinbase_rest", row.get("price"), row.get("time")):
            return quote
    raise FeedUnavailable


async def _crypto_ticks(base: str, currency: str, sources: tuple[str, ...]) -> AsyncGenerator[LatestQuote, None]:
    while True:
        for source in sources:
            separator = "" if source == "binance" else "-"
            async with aclosing(_crypto_feed(source, f"{base}{separator}{currency}")) as updates:
                try:
                    async for quote in updates:
                        yield quote
                except UPSTREAM_ERRORS:
                    continue
        if "coinbase" not in sources:
            raise FeedUnavailable
        # A public ticker subscription may be refused or silent. Poll the same market,
        # preserving exchange timestamps, before trying the streaming connection again.
        async with httpx.AsyncClient(timeout=5.0) as client:
            for _ in range(COINBASE_RECHECK):
                yield await _coinbase_snapshot(f"{base}-{currency}", client)
                await asyncio.sleep(COINBASE_INTERVAL)


def _offer(queue: asyncio.Queue[LatestQuote | None], quote: LatestQuote | None) -> None:
    if queue.full():
        queue.get_nowait()
    queue.put_nowait(quote)


class _SharedCryptoFeed:
    def __init__(self, base: str, currency: str, sources: tuple[str, ...], clock: Callable[[], datetime]):
        self.clock = clock
        self.latest: LatestQuote | None = None
        self.listeners: set[asyncio.Queue[LatestQuote | None]] = set()
        self.task = asyncio.create_task(self._run(base, currency, sources))

    async def _run(self, base: str, currency: str, sources: tuple[str, ...]) -> None:
        try:
            async with aclosing(_crypto_ticks(base, currency, sources)) as ticks:
                async for quote in ticks:
                    if quote.asOf > self.clock() + CLOCK_SKEW:
                        continue
                    if self.latest and (quote.asOf < self.latest.asOf or quote == self.latest):
                        continue
                    self.latest = quote
                    for queue in self.listeners:
                        _offer(queue, quote)
        except UPSTREAM_ERRORS:
            pass
        finally:
            for queue in self.listeners:
                _offer(queue, None)


class CryptoQuotes:
    """Share subscriptions per product and vendor order for the lifetime of active views."""

    def __init__(self, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self._clock = clock
        self._feeds: dict[tuple[str, str, tuple[str, ...]], _SharedCryptoFeed] = {}

    async def updates(self, instrument: Instrument, *, order: tuple[str, ...] = ()) -> AsyncGenerator[LatestQuote, None]:
        supported = CRYPTO_FEEDS.get(instrument.currency)
        if not supported or not instrument.base:
            raise FeedInactive
        order = order or vendor_order("RICHMAN_CRYPTO_VENDORS", CRYPTO_VENDORS)
        sources = tuple(source for source in order if source in supported) or supported
        key = (instrument.base, instrument.currency, sources)
        feed = self._feeds.get(key)
        if feed is None or feed.task.done():
            feed = self._feeds[key] = _SharedCryptoFeed(*key, self._clock)
        queue: asyncio.Queue[LatestQuote | None] = asyncio.Queue(maxsize=16)
        feed.listeners.add(queue)
        if feed.latest:
            queue.put_nowait(feed.latest)
        try:
            while (quote := await queue.get()) is not None:
                yield quote
            raise FeedUnavailable
        finally:
            feed.listeners.remove(queue)
            if not feed.listeners:
                if self._feeds.get(key) is feed:
                    del self._feeds[key]
                feed.task.cancel()
                await asyncio.gather(feed.task, return_exceptions=True)


def _equity_feeds(store: CredentialStore, order: tuple[str, ...] = ()) -> Iterator[tuple[str, ApiCredential]]:
    # Preserve the IEX preference for existing installations with a key, but
    # respect an explicit order from both the settings page and environment.
    explicit = bool(order) or bool(getenv("RICHMAN_EQUITY_VENDORS", "").strip())
    sources = order or vendor_order("RICHMAN_EQUITY_VENDORS", EQUITY_VENDORS)
    for vendor in sources:
        if vendor == "alpaca" and (credential := store.get("alpaca")).key and credential.secret:
            yield "alpaca_iex", credential
        elif vendor == "finnhub" and (credential := store.get("finnhub")).key:
            yield "finnhub", credential
        elif explicit and vendor == "yfinance":
            yield "yfinance", ApiCredential("")
    if not explicit or "yfinance" not in sources:
        yield "yfinance", ApiCredential("")


def _equity_prices(source: str, raw: object) -> Iterator[tuple[str, LatestQuote]]:
    if source == "yfinance":
        if not isinstance(raw, dict) or not isinstance(encoded := raw.get("message"), str):
            return
        try:
            row = PricingData.FromString(b64decode(encoded, validate=True))
        except (ValueError, DecodeError):
            return
        # Yahoo uses a proto3 scalar here. Its default zero can also mean "not supplied".
        # The client can reconstruct an unchanged day only from a verified preceding close.
        if row.currency and row.currency != "USD":
            return
        change = row.change_percent if row.change_percent and isfinite(row.change_percent) else None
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
            # Yahoo uses dashes for share classes (e.g. BRK-B). Keep the exchange symbol locally.
            yahoo_symbols = {symbol.replace(".", "-"): symbol for symbol in symbols}
            subscribe = json.dumps({"subscribe": list(yahoo_symbols)})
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
            for symbol, price in _equity_prices(source, raw):
                yield (yahoo_symbols.get(symbol, symbol) if source == "yfinance" else symbol), price


def _equity_timeout(now: datetime, last_update: datetime) -> float:
    opens, closes, next_open = equity_hours(now.astimezone(NEW_YORK).date())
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

    async def _run(self, source: str, credential: ApiCredential, symbols: tuple[str, ...], clock: Callable[[], datetime]) -> None:
        try:
            async with aclosing(_equity_feed(source, credential, symbols)) as ticks:
                async for symbol, quote in ticks:
                    if symbol not in symbols or quote.asOf > clock() + CLOCK_SKEW:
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
                            _offer(queue, quote)
        except UPSTREAM_ERRORS:
            pass
        finally:
            for queues in self.listeners.values():
                for queue in queues:
                    _offer(queue, None)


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

    async def updates(
        self, symbol: str, *, order: tuple[str, ...] = (), cached_session: Callable[[], SessionData] | None = None,
    ) -> AsyncGenerator[LatestQuote, None]:
        if symbol not in self._symbols:
            raise FeedInactive
        latest = None
        for source, credential in _equity_feeds(self._credentials, order):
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
                    quote = streamed_quote(quote, self._clock(), cached_session)
                    if quote is None:
                        continue
                    if latest is None or (quote.asOf >= latest.asOf and quote != latest):
                        latest = quote
                        yield quote
        raise FeedUnavailable
