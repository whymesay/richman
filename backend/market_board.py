"""Price-only directory. Never mutate the evidence attached to an archived report."""

from collections import OrderedDict
from datetime import date, datetime
from threading import Lock
from typing import Literal

from pydantic import BaseModel

from .demo import DEMO_SOURCE
from .market import current_price_session
from .models import Instrument, Overview, UtcDatetime
from .research_screener import ScreenerRow, build_screener


class MarketBoard(BaseModel):
    assetClass: Literal["equity", "crypto"]
    dataMode: Literal["demo", "live"]
    watched: list[str]
    freshnessCheckedAt: UtcDatetime
    rows: list[ScreenerRow]


def board_rows(catalog: dict[str, Instrument], snapshots: dict[str, Overview], now: datetime) -> list[ScreenerRow]:
    rows = build_screener(None, snapshots, catalog, list(catalog), now).rows
    for row in rows:
        row.closeHistory = row.closeHistory[-21:]
    return rows


def _coverage(row: ScreenerRow) -> tuple[date, bool, int]:
    return row.sessionDate or date.min, row.status == "fresh", len(row.closeHistory)


class BoardHistory:
    """Bounded to the current provider configuration. Only keep completed prices and derived metrics."""

    def __init__(self):
        self._lock = Lock()
        self._rows: OrderedDict[str, ScreenerRow] = OrderedDict()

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
                    cached = cached.model_copy(update={"status": "stale"})
                # Replace the whole series. A newer day takes precedence, then
                # valid coverage. Prefer the archived evidence on an exact tie.
                if _coverage(cached) > _coverage(archived):
                    rows[index] = cached
