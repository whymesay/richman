"""Public, read-only observations. No model-supplied hosts, URLs, identifiers or headers."""

from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
import json
import math
import re
from threading import Lock
from time import monotonic

import httpx

from .models import DailyBar, Instrument
from .research_public import treasury_curve, treasury_url


RATES = {"DGS2", "DGS10", "T10Y2Y"}
BLS = {"CPIAUCSL": "CUSR0000SA0", "UNRATE": "LNS14000000"}
MACRO_FEEDS = {**dict.fromkeys(RATES, "treasury"), **dict.fromkeys(BLS, "bls"), "DTWEXBGS": "fed_h10"}
DAY = timedelta(days=1)
MAX_BYTES = 1_048_576


def _download(url: str) -> bytes:
    # A fixed HTTPS destination per adapter. Never follow a redirect to
    # another host, use browser cookies or inherit local model credentials.
    with httpx.stream("GET", url, follow_redirects=False, trust_env=False,
                      timeout=httpx.Timeout(9, connect=4),
                      headers={"User-Agent": "Richman/1.0 research client",
                               "Accept": "text/html" if url.startswith("https://www.federalreserve.gov/")
                               else "application/json, text/csv, application/xml"}) as response:
        response.raise_for_status()
        body = bytearray()
        started = monotonic()
        for chunk in response.iter_bytes(32768):
            if len(body) + len(chunk) > MAX_BYTES or monotonic() - started > 12:
                raise ValueError("invalid_response_size")
            body.extend(chunk)
        return bytes(body)


def _number(value):
    if isinstance(value, bool):
        raise ValueError("invalid_number")
    if isinstance(value, str):
        if not re.fullmatch(r"\$?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", value):
            raise ValueError("invalid_number")
        value = value.removeprefix("$").replace(",", "")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("invalid_number")
    return number


def _bar(day, opening, high, low, close, volume):
    row = DailyBar(sessionDate=day, open=_number(opening), high=_number(high), low=_number(low),
                   close=_number(close), volume=None if volume in (None, "N/A", "--") else _number(volume))
    if not row.low <= min(row.open, row.close) <= max(row.open, row.close) <= row.high:
        raise ValueError("invalid_ohlc")
    return row


def nasdaq(body: bytes, symbol: str) -> list[DailyBar]:
    data = json.loads(body)["data"]
    if data["symbol"] != symbol:
        raise ValueError("wrong_instrument")
    return [_bar(datetime.strptime(r["date"], "%m/%d/%Y").date(), r["open"], r["high"], r["low"],
                 r["close"], r.get("volume")) for r in data["tradesTable"]["rows"]]


def kraken(body: bytes, base: str) -> list[DailyBar]:
    data = json.loads(body)
    pair = {"BTC": "XXBTZUSD", "ETH": "XETHZUSD"}[base]
    if data["error"] or set(data["result"]) != {pair, "last"}:
        raise ValueError("wrong_instrument")
    rows = []
    # The final OHLC is the current, incomplete interval.
    for stamp, opening, high, low, close, _, volume, _ in data["result"][pair][:-1]:
        if type(stamp) is not int or stamp % 86400:
            raise ValueError("invalid_utc_session")
        rows.append(_bar(datetime.fromtimestamp(stamp, UTC).date(), opening, high, low, close, volume))
    return rows


def bls(body: bytes, series: str, day: date) -> float:
    result = json.loads(body)
    if result["status"] != "REQUEST_SUCCEEDED" or day.day != 1:
        raise ValueError("missing_release")
    entry, = result["Results"]["series"]
    if entry["seriesID"] != series:
        raise ValueError("wrong_series")
    value, = [row["value"] for row in entry["data"]
              if row["year"] == str(day.year) and row["period"] == f"M{day.month:02}"]
    return _number(value)


def broad_dollar(body: bytes, day: date) -> float:
    """Weekly H.10 has month/day headings only. Resolve them relative to the release."""
    html = body.decode("utf-8")
    release, = re.findall(r'Release Date:\s*([A-Za-z]+ \d{1,2}, \d{4})\s*</div>', html)
    issued = datetime.strptime(release, "%B %d, %Y").date()
    if not issued - 10 * DAY <= day < issued:
        raise KeyError("outside_release")
    table, = re.findall(r'<table [^>]*class="statistics"[^>]*>(.*?)</table>', html, re.S)
    headers = re.findall(r'<th id="(a[3-7])">\s*([A-Za-z]+)\.?\s+(\d+)\s*</th>', table)
    if len(headers) != 5 or len({col for col, _, _ in headers}) != 5:
        raise ValueError("unknown_columns")
    column, = [col for col, month, number in headers
               if month[:3] == day.strftime("%b") and int(number) == day.day]
    row, = re.findall(r'<th [^>]*>\s*1\) BROAD\s*</th>(.*?)</tr>', table, re.S)
    if not re.search(r'<td [^>]*>\s*JAN06=100\s*</td>', row):
        raise ValueError("wrong_index_base")
    value, = re.findall(rf'<td headers="{column} a1 r1">\s*([\d.]+)\s*</td>', row)
    return _number(value)


class FeedCooldown(ValueError):
    """Preserve a previous upstream refusal without keeping the response or headers."""


class PublicFeeds:
    def __init__(self, engine, download=_download):
        self.engine = engine
        self.download = download
        self.lock = Lock()
        self.blocked = {}
        self.curves = {}
        self._prices = lru_cache(maxsize=48)(self._read_prices)

    def _fetch(self, name, url):
        until, reason = self.blocked.get(name, (0, None))
        if monotonic() < until:
            raise FeedCooldown(reason)
        try:
            return self.download(url)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in (401, 403, 429):
                seconds = 3600 if status != 429 else 300
                retry = exc.response.headers.get("Retry-After", "")
                if retry.isdecimal() and len(retry) <= 8:
                    seconds = max(seconds, int(retry))
                self.blocked[name] = (monotonic() + seconds, "rate_limit" if status == 429 else "denied")
            raise

    def macro(self, topic, day):
        if topic == "DTWEXBGS":
            return broad_dollar(self._fetch("fed_h10", "https://www.federalreserve.gov/releases/h10/current/"), day)
        if topic in BLS:
            series = BLS[topic]
            return bls(self._fetch("bls", f"https://api.bls.gov/publicAPI/v1/timeseries/{series}"), series, day)
        if topic not in RATES:
            raise ValueError("unsupported_series")
        with self.lock:
            tag = (day.year, int(monotonic() // 900))
            if tag not in self.curves:
                body = self._fetch("treasury", treasury_url(day.year))
                curve = treasury_curve(body, date(day.year, 12, 31))
                self.curves = {tag: {row.sessionDate: row for row in curve.rates}}
            row = self.curves[tag][day]
        return float({"DGS2": row.twoYearPct, "DGS10": row.tenYearPct,
                      "T10Y2Y": row.tenYearPct - row.twoYearPct}[topic])

    def prices(self, topic, source, day):
        return self._prices(topic, source, day, int(monotonic() // 900))

    def _read_prices(self, topic, source, day, bucket):
        instrument: Instrument = self.engine.instruments[topic]
        if (instrument.id != topic or instrument.currency != "USD"
                or not re.fullmatch(r"[A-Z0-9]{1,8}(?:[.-][A-Z])?", instrument.symbol)
                and instrument.assetClass != "crypto"):
            raise ValueError("unsupported_instrument")
        if source == "nasdaq" and instrument.assetClass == "equity":
            symbol = instrument.symbol
            if topic.split(":")[-1] != symbol:
                raise ValueError("symbol_mismatch")
            fund = "ETF" in instrument.name.upper() or symbol in ("QQQ", "SPY", "TLT", "SOXX")
            kind = "etf" if fund else "stocks"
            url = (f"https://api.nasdaq.com/api/quote/{symbol}/historical?assetclass={kind}"
                   f"&fromdate={day - 97 * DAY}&todate={day}&limit=100")
            bars = nasdaq(self._fetch(source, url), symbol)
        elif source == "kraken" and topic in ("CRYPTO:BTC-USD", "CRYPTO:ETH-USD"):
            base = instrument.base
            if topic != f"CRYPTO:{base}-USD" or instrument.quote != "USD":
                raise ValueError("symbol_mismatch")
            pair = {"BTC": "XBTUSD", "ETH": "ETHUSD"}[base]
            bars = kraken(self._fetch(source, f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=1440"), base)
        else:
            raise ValueError("unsupported_source")
        history = {row.sessionDate: row for row in bars}
        if len(history) != len(bars) or day not in history:
            raise ValueError("missing_or_duplicate_session")
        return [history[d] for d in sorted(history) if d <= day]
