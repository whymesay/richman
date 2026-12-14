"""On-demand US symbol discovery. Search strings never leave the local backend."""

import csv
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from io import StringIO
from threading import Lock
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .market import NEW_YORK, EquityCatalog
from .models import Instrument, UtcDatetime


DIRECTORY_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt"
_EXCHANGES = {"Q": "XNAS", "N": "XNYS", "P": "ARCX", "A": "XASE", "Z": "BATS", "V": "IEXG"}
_FIELDS = {"Nasdaq Traded", "Symbol", "Security Name", "Listing Exchange", "Test Issue", "ETF"}
_SYMBOL = re.compile(r"[A-Z]{1,5}(?:\.[A-Z])?")
_UNSUPPORTED = re.compile(r"\b(?:warrants?|rights?|units?|preferred|debentures?|notes?|bonds?)\b", re.I)
_MAX_AGE = timedelta(days=7)
_MAX_BYTES = 4 * 1024 * 1024


class DirectoryUnavailable(Exception):
    pass


class DirectoryResults(BaseModel):
    source: Literal["nasdaq_trader", "none"]
    asOf: UtcDatetime | None
    matches: list[Instrument]


class ListingSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instrumentId: str = Field(pattern=r"^[A-Z]{4}:[A-Z]{1,5}(?:\.[A-Z])?$")
    name: str = Field(min_length=1, max_length=240)


def _download() -> str:
    data = bytearray()
    with httpx.stream("GET", DIRECTORY_URL, timeout=8, follow_redirects=False) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            data.extend(chunk)
            if len(data) > _MAX_BYTES:
                raise DirectoryUnavailable
    return data.decode("utf-8-sig")


@dataclass(frozen=True)
class _Directory:
    created: datetime
    listings: dict[str, Instrument]


def _parse(text: str, now: datetime) -> _Directory:
    body, _, footer = text.rstrip().rpartition("\n")
    stamp = re.fullmatch(r"File Creation Time:\s*(\d{10}:\d{2})\|+", footer)
    if not stamp:
        raise DirectoryUnavailable
    created = datetime.strptime(stamp[1], "%m%d%Y%H:%M").replace(tzinfo=NEW_YORK).astimezone(UTC)
    if not now - _MAX_AGE <= created <= now + timedelta(minutes=15):
        raise DirectoryUnavailable
    reader = csv.DictReader(StringIO(body), delimiter="|")
    if not _FIELDS.issubset(reader.fieldnames or []):
        raise DirectoryUnavailable
    listings = {}
    for row in reader:
        if row["Test Issue"] != "N" or row["Nasdaq Traded"] != "Y" or row["ETF"] not in ("N", "Y"):
            continue
        mic = _EXCHANGES.get(row["Listing Exchange"])
        symbol = row["Symbol"] or ""
        name = " ".join((row["Security Name"] or "").split())
        if not mic or not _SYMBOL.fullmatch(symbol) or not name or len(name) > 240 or not name.isprintable():
            continue
        if row["ETF"] == "N" and _UNSUPPORTED.search(name):
            continue
        item = Instrument(id=f"{mic}:{symbol}", symbol=symbol, name=name, mic=mic, currency="USD", timezone=NEW_YORK.key)
        if item.id in listings and listings[item.id] != item:
            raise DirectoryUnavailable
        listings[item.id] = item
    if not listings:
        raise DirectoryUnavailable
    return _Directory(created, listings)


class EquityDirectory:
    def __init__(
        self, catalog: EquityCatalog, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        download: Callable[[], str] | None = None,
    ):
        self.catalog = catalog
        self._clock = clock
        self._download = download or _download
        self._lock = Lock()
        self._cache: _Directory | None = None
        self._retry_at = datetime.min.replace(tzinfo=UTC)

    def _read(self) -> _Directory:
        with self._lock:
            now = self._clock()
            if now < self._retry_at:
                if self._cache is None or not now - _MAX_AGE <= self._cache.created <= now + timedelta(minutes=15):
                    raise DirectoryUnavailable
                return self._cache
            try:
                latest = _parse(self._download(), now)
                if self._cache is not None and latest.created < self._cache.created <= now + timedelta(minutes=15):
                    raise DirectoryUnavailable
                self._cache = latest
            except (DirectoryUnavailable, csv.Error, ValueError, httpx.HTTPError, OSError) as error:
                self._retry_at = now + timedelta(minutes=1)
                if self._cache is not None and now - _MAX_AGE <= self._cache.created <= now + timedelta(minutes=15):
                    return self._cache
                self._cache = None
                raise DirectoryUnavailable from error
            self._retry_at = now + timedelta(hours=6)
            return self._cache

    def find(self, query: str) -> DirectoryResults:
        entries = self._read()
        term = " ".join(query.split()).casefold()
        ticker = term.upper().replace("-", ".")
        installed = {item.symbol for item in self.catalog.instruments()}
        matches = []
        for item in entries.listings.values():
            if item.symbol in installed:
                continue
            if item.symbol == ticker or item.id == ticker:
                score = 0
            elif len(term) < 2:
                continue
            elif item.symbol.startswith(ticker):
                score = 1
            elif item.name.casefold().startswith(term):
                score = 2
            elif term in item.name.casefold():
                score = 3
            else:
                continue
            matches.append((score, item.symbol, item.id, item))
        return DirectoryResults(source="nasdaq_trader", asOf=entries.created,
                                matches=[item for *_, item in sorted(matches)[:8]])

    def lookup(self, instrument_id: str) -> Instrument | None:
        return self._read().listings.get(instrument_id)
