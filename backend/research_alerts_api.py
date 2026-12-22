import asyncio
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.concurrency import run_in_threadpool

from .polymarket_source import UpstreamUnavailable
from .research_alerts import (
    AlertCenter, AlertDraft, AlertHit, AlertRule, AlertSwitch, QuoteAlertsDisabled, alerts, remove_alert, save_alert, switch_alert,
)
from .research_analysis import MACRO_NAMES
from .research_api import Engine, Markets
from .research_quote_alerts import QuoteCheck


router = APIRouter(prefix="/api/v1/research/alerts", tags=["Research alerts"])


@router.get("")
def alert_center(engine: Engine, cursor: Annotated[int | None, Query(ge=1, lt=2**63)] = None) -> AlertCenter:
    return alerts(engine.store, engine.automatic, cursor, quote_enabled=engine.quote_alerts.enabled)


@router.get("/latest", summary="Get the newest local alert hit ID for the terminal badge")
def latest_alert(engine: Engine) -> str | None:
    with engine.store.connect() as db:
        hit = db.execute("SELECT data FROM research_alert_hit ORDER BY sequence DESC LIMIT 1").fetchone()
    return AlertHit.model_validate_json(hit[0]).id if hit else None


@router.post("/check-quotes")
async def check_quotes(engine: Engine) -> QuoteCheck:
    result = await engine.quote_alerts.check()
    if result is None:
        raise HTTPException(409, "quote_check_running" if engine.quote_alerts.enabled else "quote_alerts_disabled")
    return result


@router.post("", status_code=201)
async def create_alert(draft: AlertDraft, engine: Engine, markets: Markets) -> AlertRule:
    invalid = HTTPException(422, "invalid_alert_condition")
    required = {
        "quote": {"instrumentId", "comparison", "threshold"},
        "price": {"instrumentId", "comparison", "threshold"},
        "volume": {"instrumentId", "comparison", "threshold"},
        "earnings": {"instrumentId", "daysBefore"},
        "macro": {"seriesId", "comparison", "threshold"},
        "probability": {"conditionId", "outcome", "comparison", "threshold"},
    }
    if set(draft.model_dump(exclude_none=True)) != required[draft.kind] | {"name", "kind"}:
        raise invalid
    op = "≥" if draft.comparison == "gte" else "≤"
    threshold = draft.threshold
    if draft.instrumentId:
        instrument = engine.instruments.get(draft.instrumentId)
        if not instrument:
            raise HTTPException(404, "instrument_not_found")
        if draft.kind == "earnings":
            if instrument.assetClass != "equity":
                raise HTTPException(422, "earnings_equity_required")
            label = f"{instrument.symbol} · 距确认财报日 ≤ {draft.daysBefore} 天"
        elif threshold <= 0:
            raise invalid
        elif draft.kind in ("price", "quote"):
            if draft.kind == "quote" and not engine.quote_alerts.enabled:
                raise HTTPException(409, "quote_alerts_disabled")
            reference = "最新价" if draft.kind == "quote" else "收盘价"
            label = f"{instrument.symbol} · {reference} {op} {threshold:,.10g} {instrument.quote or instrument.currency}"
        else:
            label = f"{instrument.symbol} · 20 期量比 {op} {threshold:,.10g} 倍"
    elif draft.kind == "macro":
        if draft.seriesId not in MACRO_NAMES:
            raise invalid
        unit = {"T10Y2Y": "个百分点", "DTWEXBGS": "指数点", "CPIAUCSL": "指数点"}.get(draft.seriesId, "%")
        label = f"{MACRO_NAMES[draft.seriesId]} {op} {threshold:,.10g} {unit}"
    else:
        if not 0 <= threshold <= 1:
            raise invalid
        try:
            async with asyncio.timeout(10):
                detail = await markets.probability_detail(draft.conditionId, draft.outcome)
        except (TimeoutError, UpstreamUnavailable):
            raise HTTPException(503, "probability_upstream_unavailable") from None
        if detail is None:
            raise HTTPException(404, "probability_market_not_found")
        if detail.tradingStatus != "open" or detail.resolutionStatus == "settled" or (
            detail.marketEndUtc and detail.marketEndUtc <= engine.now()
        ):
            raise HTTPException(409, "probability_market_closed")
        if draft.outcome not in detail.outcomeLabels:
            raise HTTPException(422, "probability_outcome_unavailable")
        label = f"{detail.question} · {draft.outcome} 盘口中点 {op} {threshold * 100:.10g}%"
    return await run_in_threadpool(save_alert, engine.store, draft, label, engine.now())


@router.patch("/{rule_id}")
def toggle_alert(rule_id: str, change: AlertSwitch, engine: Engine) -> AlertRule:
    try:
        rule = switch_alert(engine.store, rule_id, change.enabled, allow_quotes=engine.quote_alerts.enabled)
    except QuoteAlertsDisabled:
        raise HTTPException(409, "quote_alerts_disabled") from None
    if rule is None:
        raise HTTPException(404, "alert_not_found")
    return rule


@router.delete("/{rule_id}", status_code=204)
def delete_alert(rule_id: str, engine: Engine) -> Response:
    if not remove_alert(engine.store, rule_id):
        raise HTTPException(404, "alert_not_found")
    return Response(status_code=204)
