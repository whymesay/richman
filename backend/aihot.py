from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from os import environ
from typing import Annotated, Self

import httpx
from pydantic import AliasPath, ConfigDict, Field, HttpUrl, StringConstraints, TypeAdapter, ValidationError, field_validator

from .market import MarketData
from .models import News, SourceMeta


class _Article(News):
    model_config = ConfigDict(str_strip_whitespace=True, str_min_length=1)
    publisher: str = Field(validation_alias=AliasPath("source", "name"))
    url: HttpUrl = Field(validation_alias=AliasPath("links", "original"))

    @field_validator("id")
    @classmethod
    def namespaced_id(cls, value: str) -> str:
        return f"aihot:{value}"


class InvalidAIHotUrl(ValueError):
    pass


@dataclass(frozen=True)
class AIHotNews:
    items_url: str
    queries: dict[str, str]

    @classmethod
    def available(cls, config: Mapping[str, str]) -> Self | None:
        # A partial deployment override must not disable unrelated market data or the settings UI.
        try:
            return cls.from_env(config)
        except ValueError:
            return None

    @classmethod
    def from_env(cls, config: Mapping[str, str] = environ) -> Self | None:
        url = config.get("RICHMAN_AIHOT_URL", "").strip()
        raw_queries = config.get("RICHMAN_AIHOT_QUERIES", "").strip()
        if not url and not raw_queries:
            return None
        try:
            base_url = HttpUrl(url)
        except ValidationError:
            raise InvalidAIHotUrl("RICHMAN_AIHOT_URL must be an HTTP(S) base URL.") from None
        if (any(part is not None for part in (base_url.username, base_url.password, base_url.query, base_url.fragment))
                or not url.isprintable() or any(char.isspace() or char == "\\" for char in url)):
            raise InvalidAIHotUrl("RICHMAN_AIHOT_URL must omit credentials, query parameters and fragments.")
        try:
            queries = TypeAdapter(
                dict[str, Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200)]],
            ).validate_json(raw_queries)
        except ValidationError:
            raise ValueError("RICHMAN_AIHOT_QUERIES must map instrument IDs to search terms (2–200 characters).") from None
        if not queries:
            raise ValueError("RICHMAN_AIHOT_QUERIES must define at least one instrument query.")
        return cls(f"{str(base_url).rstrip('/')}/api/v1/items", queries)

    def apply(self, instrument_id: str, data: MarketData) -> MarketData:
        query = self.queries.get(instrument_id)
        if query is None:
            return data

        fetched_at = None
        news: list[News] = []
        try:
            response = httpx.get(
                self.items_url, params={"mode": "all", "window": "7d", "by": "published", "limit": 100, "q": query},
                timeout=5.0, follow_redirects=False, trust_env=False,
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            payload = None

        if isinstance(payload, dict) and payload.get("schemaVersion") == 1 and isinstance(payload.get("items"), list):
            fetched_at = datetime.now(UTC)
            for item in payload["items"]:
                try:
                    news.append(_Article.model_validate(item))
                except ValidationError:
                    continue

        return replace(data, news=news, news_meta=SourceMeta(
            source="aihot", fetchedAt=fetched_at, through=None,
            status="fresh" if fetched_at is not None else "unavailable",
        ))
