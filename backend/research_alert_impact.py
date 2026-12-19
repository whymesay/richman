"""Read-only projection for the paired local UI. The automatic worker never imports this router."""
from collections import defaultdict
from datetime import date
from math import isfinite
import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, FiniteFloat

from .models import UtcDatetime
from .research_api import Engine
from .research_claude_api import _local_action, _no_store
from .research_metrics import PositionAnalysis, analyze_portfolio
from .vendor_config import demo_data_enabled

router = APIRouter(prefix="/api/v1/research/portfolio", tags=["Local exposure"], dependencies=[Depends(_no_store)])


class Share(BaseModel):
    symbol: str
    currency: str
    priceDate: date
    weight: FiniteFloat
    leverageAdjusted: FiniteFloat


class LocalImpact(BaseModel):
    checkedAt: UtcDatetime
    matched: list[str]
    unavailable: int
    shares: list[Share]


def symbol_for(instrument_id):
    if instrument_id == "CRYPTO:BTC-USD":
        return "BTC"
    match = re.fullmatch(r"(?:XNAS|XNYS|ARCX|BATS):([A-Z0-9.-]+)", instrument_id)
    return match[1] if match else None


def projection(rows: list[PositionAnalysis], symbols: set[str], now) -> LocalImpact:
    totals = defaultdict(float)
    matched, selected = set(), []
    unavailable = 0
    for row in rows:
        ticker = symbol_for(row.instrumentId)
        if ticker in symbols:
            matched.add(ticker)
        value = row.marketValue
        if (row.status != "fresh" or not row.currency or not row.priceDate or row.priceDate > now.date()
                or not value or not isfinite(value) or value <= 0 or not isfinite(row.leverage) or row.leverage <= 0):
            unavailable += 1
            continue
        currency = row.currency.upper()
        totals[currency] += value
        if ticker in symbols:
            selected.append((ticker, currency, row))
    shares = []
    for ticker, currency, row in selected:
        if not isfinite(totals[currency]):
            continue
        weight = row.marketValue / totals[currency]
        shares.append(Share(symbol=ticker, currency=currency, priceDate=row.priceDate,
                            weight=weight, leverageAdjusted=weight * row.leverage))
    return LocalImpact(checkedAt=now, matched=sorted(matched), unavailable=unavailable, shares=shares)


@router.get("/alert-impact")
def alert_impact(engine: Engine, request: Request,
                 symbols: Annotated[str, Query(pattern=r"^[A-Z0-9.-]{1,16}(,[A-Z0-9.-]{1,16}){0,39}$")]) -> LocalImpact:
    _local_action(request)
    if (demo_data_enabled() or engine.store is engine.public_store
            or (engine.store.path is not None and engine.store.path == engine.public_store.path)):
        raise HTTPException(409, "alert_impact_requires_pair")
    now = engine.now()
    with engine.store.connect() as db:
        ledger, snapshots = engine.store.priced_ledger(db, None)
    analysis = analyze_portfolio(ledger.positions, snapshots, now=now)
    return projection(analysis.positions, set(symbols.split(",")), now)
