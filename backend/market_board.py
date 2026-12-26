"""Price-only directory. Never mutate the evidence attached to an archived report."""

from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from threading import Lock
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from .demo import DEMO_SOURCE
from .market import MarketData, current_price_session, overview_for
from .models import Instrument, Overview, UtcDatetime
from .research_analysis import BENCHMARK_ID, BTC_ID
from .research_screener import ScreenerRow, ScreenPrices, build_screener, screen_prices

if TYPE_CHECKING:
    from .research_store import ResearchStore


BOARD_CLOSES = 21


class MarketBoard(BaseModel):
    assetClass: Literal["equity", "crypto"]
    dataMode: Literal["demo", "live"]
    watched: list[str]
    freshnessCheckedAt: UtcDatetime
    rows: list[ScreenerRow]


def board_rows(catalog: dict[str, Instrument], snapshots: Mapping[str, Overview | ScreenPrices],
               now: datetime) -> list[ScreenerRow]:
    return build_screener(None, snapshots, catalog, list(catalog), now, history_limit=BOARD_CLOSES).rows


def _coverage(row: ScreenerRow) -> tuple[date, bool, bool, int]:
    return row.sessionDate or date.min, row.status == "fresh", row.signal is not None, len(row.closeHistory)


@dataclass(frozen=True)
class _ArchiveBoard:
    instruments: tuple[Instrument, ...]
    versions: dict[str, str]
    session: date
    checked: datetime
    rows: tuple[ScreenerRow, ...]


class BoardHistory:
    """Bounded to the current provider configuration. Only keep completed prices and derived metrics."""

    def __init__(self):
        self._lock = Lock()
        self._rows: OrderedDict[str, ScreenerRow] = OrderedDict()
        self._fixtures: dict[str, tuple[MarketData, Overview]] = {}
        self._benchmark: Overview | None = None
        self._archives: dict[str, _ArchiveBoard] = {}

    def archived_rows(self, store: "ResearchStore", catalog: dict[str, Instrument], now: datetime) -> list[ScreenerRow]:
        """Keep one compact directory per market. Never cache its watchlist or live overlay."""
        if not catalog:
            return []
        instruments = tuple(catalog.values())
        asset = instruments[0].assetClass
        session = current_price_session(asset, now, completed_equity=True)
        with self._lock:
            cached = self._archives.get(asset)
        if cached and (cached.instruments != instruments or cached.session != session or now < cached.checked):
            cached = None
        benchmark = BENCHMARK_ID if asset == "equity" else BTC_ID
        # Release the full 252-bar archive as each row is read. Keep only
        # the validated lookback and latest aligned indicator for this view.
        versions, inputs = store.board_snapshots(
            catalog, lambda row: screen_prices(row, now, session, BOARD_CLOSES),
            cached.versions if cached else None, benchmark,
        )
        if not inputs and cached:
            # enrich() replaces rows in a per-request list, never in the cache.
            return list(cached.rows)
        snapshots = {key: value for key, value in inputs.items()
                     if value and value.meta.source != DEMO_SOURCE and value.instrument == catalog[key]}
        rows = board_rows({key: catalog[key] for key in inputs}, snapshots, now)
        if cached:
            updates = {row.instrumentId: row for row in rows}
            rows = [updates.get(row.instrumentId, row) for row in cached.rows]
        if all((meta.through is None or meta.through <= now) and (meta.fetchedAt is None or meta.fetchedAt <= now)
               for meta in (item.meta for item in snapshots.values())):
            with self._lock:
                self._archives[asset] = _ArchiveBoard(tuple(item.model_copy() for item in instruments),
                                                       versions, session, now, tuple(rows))
        return rows

    def fixture(self, instrument: Instrument, data: MarketData) -> Overview:
        """Only the built-in providers reuse the same immutable sample on every read."""
        with self._lock:
            cached = self._fixtures.get(instrument.id)
            if cached and cached[0] is data and cached[1].instrument == instrument:
                return cached[1]
            snapshot = overview_for(instrument, data)
            self._fixtures[instrument.id] = data, snapshot
            return snapshot

    def benchmark(self, now: datetime) -> Overview | None:
        expected = current_price_session("equity", now, completed_equity=True)
        with self._lock:
            if self._benchmark and self._benchmark.bars[-1].sessionDate == expected:
                return self._benchmark
        return None

    def remember(self, overview: Overview, now: datetime) -> ScreenerRow | None:
        if not overview.bars or overview.marketMeta.source == DEMO_SOURCE:
            return None
        key = overview.instrument.id
        row, = board_rows({key: overview.instrument}, {key: overview}, now)
        if not row.closeHistory:
            return None
        with self._lock:
            cached = self._rows.get(key)
            if cached is None or _coverage(row) >= _coverage(cached):
                if key == BENCHMARK_ID and row.status == "fresh":
                    self._benchmark = overview
                self._rows[key] = row
                self._rows.move_to_end(key)
                if len(self._rows) > 64:
                    self._rows.popitem(last=False)
        return row

    def enrich(self, rows: list[ScreenerRow], now: datetime) -> None:
        if not rows:
            return
        expected = current_price_session(rows[0].assetClass, now, completed_equity=True)
        with self._lock:
            for index, archived in enumerate(rows):
                cached = self._rows.get(archived.instrumentId)
                if (not cached or not cached.sessionDate or cached.sessionDate > expected
                        or (cached.symbol, cached.assetClass, cached.currency) !=
                        (archived.symbol, archived.assetClass, archived.currency)):
                    continue
                if cached.sessionDate < expected:
                    cached = cached.model_copy(update={"status": "stale", "signal": None})
                # Replace the whole series. A newer day takes precedence, then
                # valid coverage. Prefer the archived evidence on an exact tie.
                if _coverage(cached) > _coverage(archived):
                    rows[index] = cached
