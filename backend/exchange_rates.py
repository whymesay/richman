"""USD reference rates. No balances or transaction amounts are sent upstream."""

from collections.abc import Callable
from contextlib import ExitStack
from datetime import UTC, date, datetime, time, timedelta
from math import isfinite
from random import Random
from threading import Lock
from typing import Literal

import httpx
from pydantic import BaseModel, Field, FiniteFloat

from .credentials import CredentialStore
from .demo import DEMO_FETCHED_AT
from .models import UtcDatetime
from .provider_permissions import PermissionGate
from .quote_vendors import AlphaVantage, FEED_ERRORS
from .vendor_config import vendor_order


FxCurrency = Literal["CNY", "HKD", "EUR", "JPY", "GBP"]
FX_VENDORS = ("frankfurter", "alpha_vantage")
_DEMO_RATES = {"CNY": 7.1245, "HKD": 7.7813, "EUR": 0.9164, "JPY": 151.75, "GBP": 0.7823}
_MAX_AGE = timedelta(days=4)
_RETRY = timedelta(minutes=5)


class FxPoint(BaseModel):
    day: date
    rate: FiniteFloat = Field(gt=0, description="Quote currency units per USD.")


class FxReference(BaseModel):
    base: Literal["USD"] = "USD"
    quote: FxCurrency
    source: Literal["frankfurter", "alpha_vantage", "demo", "none"]
    status: Literal["fresh", "stale", "unavailable"]
    fetchedAt: UtcDatetime | None
    points: list[FxPoint] = Field(max_length=31, description="Daily references, oldest first. No interpolation.")


def _sample(quote: FxCurrency) -> FxReference:
    rng = Random(quote)
    rate = _DEMO_RATES[quote]
    points = []
    for days in range(31):
        day = DEMO_FETCHED_AT.date() - timedelta(days=days + 1)
        if day.weekday() < 5:
            points.append(FxPoint(day=day, rate=round(rate, 5)))
            rate *= 1 + rng.uniform(-0.004, 0.004)
    return FxReference(quote=quote, source="demo", status="fresh", fetchedAt=DEMO_FETCHED_AT, points=points[::-1])


def _frankfurter(quotes: tuple[FxCurrency, ...], today: date) -> dict[FxCurrency, list[FxPoint]]:
    start = today - timedelta(days=30)
    response = httpx.get("https://api.frankfurter.dev/v2/rates", params={
        "base": "USD", "quotes": ",".join(quotes), "from": start.isoformat(), "to": today.isoformat(),
    }, timeout=12, follow_redirects=False, trust_env=False)
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows, list):
        raise ValueError("Invalid rate series")
    series: dict[FxCurrency, dict[date, float]] = {quote: {} for quote in quotes}
    for row in rows:
        if not isinstance(row, dict) or row.get("base") != "USD":
            continue
        quote = row.get("quote")
        if not isinstance(quote, str) or quote not in series:
            continue
        try:
            day = date.fromisoformat(row["date"])
            rate = row["rate"]
            if type(rate) not in (int, float) or not isfinite(rate) or rate <= 0 or not start <= day <= today:
                continue
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        rates = series[quote]
        if day in rates and rate != rates[day]:
            # Conflicting observations invalidate this pair, not the rest of the batch.
            del series[quote]
            continue
        rates[day] = rate
    return {quote: [FxPoint(day=day, rate=rates[day]) for day in sorted(rates)] for quote, rates in series.items()}


def _expiration(result: FxReference, now: datetime, public_only: bool) -> datetime:
    ttl = timedelta(hours=1) if result.status == "fresh" else _RETRY
    if result.status == "unavailable" and public_only:
        ttl = timedelta(minutes=1)
    expires = now + ttl
    if result.points:
        # A reference must age out at the UTC calendar boundary even when recently cached.
        valid_days = _MAX_AGE if result.status == "fresh" else timedelta(days=7)
        boundary = result.points[-1].day + valid_days + timedelta(days=1)
        expires = min(expires, datetime.combine(boundary, time.min, UTC))
    return expires


class ExchangeRates:
    def __init__(self, credentials: CredentialStore, clock: Callable[[], datetime], *, offline: bool,
                 order: tuple[str, ...] = ()):
        self.order = ("demo",) if offline else order or vendor_order("RICHMAN_FX_VENDORS", FX_VENDORS)
        self._credentials = credentials
        self._clock = clock
        self._cache: dict[str, tuple[datetime, FxReference]] = {}
        self._locks = {key: Lock() for key in _DEMO_RATES}
        self._alpha_key: str | None = None
        self._alpha_permissions = PermissionGate()

    def reference(self, quote: FxCurrency) -> FxReference:
        return self.references((quote,))[quote]

    def _fetch(self, vendor: str, quotes: tuple[FxCurrency, ...], now: datetime) -> dict[FxCurrency, list[FxPoint]]:
        if vendor == "frankfurter":
            try:
                return _frankfurter(quotes, now.date())
            except FEED_ERRORS:
                return {}
        key = self._credentials.get("alpha_vantage").key
        if not key:
            self._alpha_key = None
            self._alpha_permissions = PermissionGate()
            return {}
        if key != self._alpha_key:
            self._alpha_key = key
            self._alpha_permissions = PermissionGate()
        alpha = AlphaVantage(key, permissions=self._alpha_permissions)
        series = {}
        for quote in quotes:
            try:
                observed, rate = alpha.usd_rate(quote)
                if observed <= now + timedelta(minutes=5) and observed.date() <= now.date():
                    series[quote] = [FxPoint(day=observed.date(), rate=rate)]
            except FEED_ERRORS:
                continue
        return series

    def references(self, quotes: tuple[FxCurrency, ...]) -> dict[FxCurrency, FxReference]:
        if self.order == ("demo",):
            return {quote: _sample(quote) for quote in quotes}

        # A fixed lock order coalesces overlapping dashboard and ledger requests without deadlocks.
        pairs = sorted(set(quotes))
        with ExitStack() as locks:
            for quote in pairs:
                locks.enter_context(self._locks[quote])
            now = self._clock().astimezone(UTC)
            results = {}
            updates = {}
            for quote in pairs:
                cached = self._cache.get(quote)
                if cached and now < cached[0]:
                    results[quote] = cached[1]
                elif cached and cached[1].points and now.date() - cached[1].points[-1].day <= timedelta(days=7):
                    updates[quote] = cached[1].model_copy(update={"status": "stale"})
                else:
                    updates[quote] = FxReference(quote=quote, source="none", status="unavailable", fetchedAt=None, points=[])

            for vendor in self.order:
                needed = tuple(quote for quote, result in updates.items() if result.status != "fresh")
                if not needed:
                    break
                series = self._fetch(vendor, needed, now)
                for quote in needed:
                    points = series.get(quote)
                    previous = updates[quote].points
                    if not points or (previous and points[-1].day < previous[-1].day):
                        continue
                    age = now.date() - points[-1].day
                    if not timedelta() <= age <= timedelta(days=7):
                        continue
                    updates[quote] = FxReference(quote=quote, source=vendor, status="fresh" if age <= _MAX_AGE else "stale",
                                                 fetchedAt=now, points=points)
            for quote, result in updates.items():
                self._cache[quote] = _expiration(result, now, self.order == ("frankfurter",)), result
            return {quote: results[quote] if quote in results else updates[quote] for quote in quotes}
