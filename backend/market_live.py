import asyncio
import json
from base64 import b64decode
from collections.abc import AsyncGenerator, Iterator
from contextlib import aclosing
from datetime import UTC, datetime
from math import isfinite
from urllib.parse import urlencode

from google.protobuf.message import DecodeError
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException
from yfinance.pricing_pb2 import PricingData

from .credentials import ApiCredential, CredentialStore
from .crypto import CRYPTO_VENDORS
from .live import FeedInactive, FeedUnavailable
from .market_vendors import EQUITY_VENDORS
from .models import Instrument, LatestQuote
from .vendor_config import vendor_order


UPSTREAM_ERRORS = (FeedUnavailable, WebSocketException, OSError, TimeoutError)
CRYPTO_FEEDS = {"USD": ("coinbase",), "USDT": ("okx", "binance")}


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


class EquityQuotes:
    """Share one upstream equity connection across open instrument pages."""

    def __init__(self, symbols: tuple[str, ...], credentials: CredentialStore):
        self._symbols = symbols
        self._credentials = credentials
        self._latest: dict[str, LatestQuote] = {}
        self._listeners: dict[str, set[asyncio.Queue[LatestQuote | None]]] = {}
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    @staticmethod
    def _offer(queue: asyncio.Queue[LatestQuote | None], quote: LatestQuote | None) -> None:
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(quote)

    async def _run(self) -> None:
        try:
            for source, credential in _equity_feeds(self._credentials):
                async with aclosing(_equity_feed(source, credential, self._symbols)) as ticks:
                    try:
                        async for symbol, quote in ticks:
                            if symbol not in self._symbols:
                                continue
                            previous = self._latest.get(symbol)
                            if previous and (quote.asOf < previous.asOf or quote == previous):
                                continue
                            self._latest[symbol] = quote
                            for queue in self._listeners.get(symbol, ()):
                                self._offer(queue, quote)
                    except UPSTREAM_ERRORS:
                        continue
        finally:
            self._latest.clear()
            for queues in self._listeners.values():
                for queue in queues:
                    self._offer(queue, None)

    async def updates(self, symbol: str) -> AsyncGenerator[LatestQuote, None]:
        if symbol not in self._symbols:
            raise FeedInactive
        queue: asyncio.Queue[LatestQuote | None] = asyncio.Queue(maxsize=1)
        async with self._lock:
            self._listeners.setdefault(symbol, set()).add(queue)
            if quote := self._latest.get(symbol):
                queue.put_nowait(quote)
            if self._task is None or self._task.done():
                self._task = asyncio.create_task(self._run())
        try:
            while (quote := await queue.get()) is not None:
                yield quote
            raise FeedUnavailable
        finally:
            async with self._lock:
                listeners = self._listeners[symbol]
                listeners.remove(queue)
                if not listeners:
                    del self._listeners[symbol]
                if not self._listeners and self._task is not None:
                    task, self._task = self._task, None
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
