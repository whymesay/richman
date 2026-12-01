import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path

from pydantic import BaseModel, ConfigDict, NonNegativeFloat

from .models import DailyBar, News


CacheKey = tuple[str, str]


class IndicatorPoint(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    sessionDate: date
    value: NonNegativeFloat


@dataclass(frozen=True)
class CachedFeed[T: (DailyBar, News, IndicatorPoint)]:
    fetched_at: datetime
    rows: list[T]


class StockCache:
    def __init__(self, path: Path, api_key: str) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
        self._path = path
        fingerprint = sha256(api_key.encode()).hexdigest()
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS account (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    fingerprint TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS feeds (
                    instrument_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    PRIMARY KEY (instrument_id, kind)
                );
                CREATE TABLE IF NOT EXISTS records (
                    instrument_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (instrument_id, kind, record_id),
                    FOREIGN KEY (instrument_id, kind) REFERENCES feeds ON DELETE CASCADE
                );
            """)
            if db.execute("SELECT fingerprint FROM account WHERE singleton = 1").fetchone() != (fingerprint,):
                self.clear(db)
                db.execute("INSERT OR REPLACE INTO account VALUES (1, ?)", (fingerprint,))

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA secure_delete = ON")
            yield db

    @staticmethod
    def read[T: (DailyBar, News, IndicatorPoint)](db: sqlite3.Connection, key: CacheKey, model: type[T]) -> CachedFeed[T] | None:
        fetched = db.execute("SELECT fetched_at FROM feeds WHERE instrument_id = ? AND kind = ?", key).fetchone()
        if fetched is None:
            return None
        records = db.execute(
            "SELECT payload FROM records WHERE instrument_id = ? AND kind = ? ORDER BY record_id", key,
        )
        return CachedFeed(datetime.fromisoformat(fetched[0]), [model.model_validate_json(row[0]) for row in records])

    @staticmethod
    def replace[T: (DailyBar, News, IndicatorPoint)](db: sqlite3.Connection, key: CacheKey, feed: CachedFeed[T]) -> None:
        db.execute("DELETE FROM feeds WHERE instrument_id = ? AND kind = ?", key)
        db.execute("INSERT INTO feeds VALUES (?, ?, ?)", (*key, feed.fetched_at.isoformat()))
        db.executemany("INSERT INTO records VALUES (?, ?, ?, ?)", (
            (*key, item.id if isinstance(item, News) else item.sessionDate.isoformat(), item.model_dump_json())
            for item in feed.rows
        ))

    @staticmethod
    def clear(db: sqlite3.Connection, kind: str | None = None) -> None:
        if kind is None:
            db.execute("DELETE FROM feeds")
        else:
            db.execute("DELETE FROM feeds WHERE kind = ?", (kind,))
