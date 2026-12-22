"""Instrument news matched locally against the official subscriptions archive."""
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
import sqlite3
from typing import Annotated, TYPE_CHECKING

from pydantic import StringConstraints, TypeAdapter, ValidationError

from .aihot_feeds import FEEDS, clean_url
from .market import MarketData, NEWS_WINDOW
from .models import News, SourceMeta

if TYPE_CHECKING:
    from .research_store import ResearchStore

_QUERIES = TypeAdapter(dict[str, Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200)]])


def parse_queries(value: str) -> dict[str, str]:
    queries = _QUERIES.validate_json(value)
    if not queries:
        raise ValueError("empty_aihot_queries")
    return queries


@dataclass(frozen=True)
class AIHotNews:
    store: "ResearchStore"
    queries: dict[str, str]
    clock: Callable[[], datetime]

    def apply(self, instrument_id: str, data: MarketData) -> MarketData:
        query = self.queries.get(instrument_id)
        if not query:
            return data
        try:
            news, meta = self._matches(query.casefold(), self.clock().astimezone(UTC))
        except sqlite3.Error:
            news = []
            meta = SourceMeta(source="aihot", fetchedAt=None, through=None, status="unavailable")
        return replace(data, news=news, news_meta=meta)

    def _matches(self, term: str, now: datetime) -> tuple[list[News], SourceMeta]:
        from .research_radar_feeds import Digest

        fetched_at = None
        matched_at = None
        news = []
        fresh = False
        with self.store.connect() as db:
            for key, fetched, state, due, document in db.execute(
                "SELECT source,fetched,state,due,document FROM radar_source WHERE fetched IS NOT NULL AND source IN ("
                + ",".join("?" for _ in FEEDS) + ")", tuple(FEEDS),
            ):
                try:
                    stamp = datetime.fromisoformat(fetched)
                    if not stamp.tzinfo or stamp > now:
                        continue
                    doc = Digest.model_validate_json(document)
                except (TypeError, ValueError):
                    continue
                fetched_at = max(fetched_at or stamp, stamp)
                for item in doc.headlines:
                    if (item.updatedOnly or not now - NEWS_WINDOW <= item.at <= stamp
                            or term not in item.title.casefold() or clean_url(key, item.url) != item.url):
                        continue
                    try:
                        news.append(News(id="aihot:" + sha256(item.url.encode()).hexdigest(), title=item.title,
                                         publisher=FEEDS[key]["name"], url=item.url, publishedAt=item.at))
                    except ValidationError:
                        continue
                    fresh |= state in ("ok", "unchanged") and bool(due and due > now.isoformat())
                    matched_at = max(matched_at or stamp, stamp)
        status = "empty" if fetched_at else "unavailable"
        if news:
            status = "fresh" if fresh else "stale"
        return news, SourceMeta(source="aihot", fetchedAt=matched_at or fetched_at, through=None, status=status)
