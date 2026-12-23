"""Normalize source observations before persisting them or reading legacy archives."""

from .models import SourceMeta
from .research_analysis import MACRO_NAMES


_PROVIDERS = {
    "demo", "alpaca", "massive", "yfinance", "alpha_vantage", "finnhub", "aihot", "binance",
    "binance-futures", "okx", "coinbase", "polymarket", "skewtape", "fred", "sec", "gdelt_cloud",
    "rss", "calendar", "alphapilot",
}


def quality_sample(
    meta: SourceMeta, scope: str, *, target: str | None = None, elapsed_ms: float | None = None,
    reason: str | None = None,
) -> dict:
    # Do not archive URLs, provider payloads, arbitrary venue labels or raw exception messages here.
    provider = meta.source.split(":", 1)[0]
    if meta.source.startswith("calendar:fred:"):
        provider = "fred"
    if provider not in _PROVIDERS:
        provider = "unknown"
    series = meta.source.rsplit(":", 1)[-1]
    if provider in ("fred", "gdelt_cloud") and series in MACRO_NAMES:
        target = series
    if meta.status == "unavailable" and meta.source.endswith(":config"):
        reason = "configuration"
    if meta.status == "empty" and meta.fetchedAt is None:
        # Crypto pairs without a news feed are not failed collection attempts.
        return {"excluded": True}
    return {
        "source": provider, "status": meta.status, "scope": scope, "target": target,
        "elapsedMs": round(elapsed_ms, 3) if elapsed_ms is not None else None, "reason": reason,
    }
