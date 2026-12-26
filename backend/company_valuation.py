"""Read the local USD quote and EPS observations without refreshing a vendor or a study."""

from datetime import UTC, date, datetime
from functools import lru_cache
from sqlite3 import Connection
from typing import Literal

from pydantic import BaseModel, FiniteFloat, ValidationError

from .company_records import Citation
from .demo import DEMO_LAST_CLOSE, demo_bars
from .market import US_EQUITY_INSTRUMENTS


class ValuationObservation(BaseModel):
    value: FiniteFloat
    date: date
    source: Literal["demo", "yahoo"]
    url: str | None


class ValuationInputs(BaseModel):
    price: ValuationObservation | None = None
    trailingEps: ValuationObservation | None = None


@lru_cache(maxsize=64)
def _demo_close(instrument: str) -> ValuationObservation | None:
    for seed, item in enumerate(US_EQUITY_INSTRUMENTS):
        if item.id == instrument and item.currency == "USD":
            bar = demo_bars(seed)[-1]
            return ValuationObservation(value=bar.close, date=bar.sessionDate, source="demo", url=None)
    return None


def valuation_inputs(db: Connection, scope: tuple[bool, str], now: datetime) -> ValuationInputs:
    demo, instrument = scope
    if demo:
        return ValuationInputs(price=_demo_close(instrument) if now >= DEMO_LAST_CLOSE else None)
    # Only company_feeds writes the two directly sourced USD fields. It
    # removes superseded values, including EPS after a newly reported loss.
    today = now.astimezone(UTC).date()
    values = {}
    for key, raw in db.execute("""
        SELECT id, data FROM company_source
        WHERE instrument=? AND id IN ('quote','eps') AND observed<=?
    """, (instrument, now.astimezone(UTC).isoformat())):
        try:
            item = Citation.model_validate_json(raw)
            value = float(item.detail)
        except (ValidationError, ValueError):
            continue
        if (key == item.id and item.source == "Yahoo Finance" and 0 <= (today - item.date).days <= 7
                and 1e-6 <= value <= (1e7 if key == "quote" else 1e6)):
            values[key] = ValuationObservation(value=value, date=item.date, source="yahoo", url=item.url)
    return ValuationInputs(price=values.get("quote"), trailingEps=values.get("eps"))
