"""Optional, local reuse of one complete daily OHLCV window per feed and symbol."""

from contextlib import closing
from datetime import UTC, date, datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from pydantic import TypeAdapter

from .market import HISTORY_SESSIONS
from .models import DailyBar, Instrument
from .stock_cache import CachedFeed


_BARS = TypeAdapter(list[DailyBar])


def _digest(key: str, timestamp: str, payload: bytes) -> str:
    return sha256(key.encode() + b"\0" + timestamp.encode() + b"\0" + payload).hexdigest()


def _complete(bars: list[DailyBar], dates: list[date]) -> bool:
    return (len(bars) == HISTORY_SESSIONS and [bar.sessionDate for bar in bars] == dates
            and all(bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high for bar in bars))


class EquitySessionCache:
    def __init__(self, path: Path, vendor: str, credential: str):
        self.path = path
        self._namespace = sha256(json.dumps(["daily-v1", vendor, credential]).encode()).hexdigest()

    def _key(self, item: Instrument) -> str:
        return sha256(json.dumps([self._namespace, item.id, item.symbol, item.mic, item.currency]).encode()).hexdigest()

    def read(self, item: Instrument, dates: list[date], available_at: datetime, now: datetime) -> CachedFeed[DailyBar] | None:
        key = self._key(item)
        try:
            if not self.path.is_file():
                return None
            with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.25)) as db:
                row = db.execute("""
                    SELECT fetched, bars, digest FROM equity_session
                    WHERE id=? AND through=? AND length(bars) BETWEEN 1 AND 262144
                """, (key, dates[-1].isoformat())).fetchone()
            if not row:
                return None
            stamp, raw, digest = row
            if not isinstance(stamp, str) or not isinstance(raw, bytes) or _digest(key, stamp, raw) != digest:
                return None
            fetched = datetime.fromisoformat(stamp)
            if not available_at <= fetched <= now:
                return None
            rows = _BARS.validate_json(raw, strict=True)
            return CachedFeed(fetched, rows) if _complete(rows, dates) else None
        except (sqlite3.Error, OSError, TypeError, ValueError, RuntimeError):
            return None

    def save(self, item: Instrument, dates: list[date], feed: CachedFeed[DailyBar]) -> None:
        if not _complete(feed.rows, dates):
            return
        key = self._key(item)
        stamp = feed.fetched_at.astimezone(UTC).isoformat(timespec="microseconds")
        raw = _BARS.dump_json(feed.rows)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not self.path.exists():
                self.path.touch(mode=0o600, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=.25)) as db, db:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS equity_session(
                        id TEXT PRIMARY KEY, through TEXT NOT NULL, fetched TEXT NOT NULL,
                        bars BLOB NOT NULL, digest TEXT NOT NULL
                    )
                """)
                db.execute("""
                    INSERT INTO equity_session VALUES (?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET through=excluded.through, fetched=excluded.fetched,
                        bars=excluded.bars, digest=excluded.digest
                    WHERE excluded.through > equity_session.through OR
                        (excluded.through = equity_session.through AND excluded.fetched >= equity_session.fetched)
                """, (key, dates[-1].isoformat(), stamp, raw, _digest(key, stamp, raw)))
        except (sqlite3.Error, OSError, ValueError):
            # A cache error cannot invalidate an otherwise successful live read.
            return
