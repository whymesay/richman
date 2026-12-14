"""Personal balances stay on the local research server, outside the research and MCP feeds."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response

from .research_api import Engine
from .research_wealth import (
    BalanceEdit, CaptureWealth, Currency, WealthConflict, WealthOverview, WealthSnapshot, capture,
    change_balance, value_wealth, wealth_history, wealth_snapshot,
)
from .vendor_config import demo_data_enabled


router = APIRouter(prefix="/api/v1/research/wealth", tags=["Personal wealth"])


@router.get("")
def overview(engine: Engine, response: Response, currency: Currency = "CNY") -> WealthOverview:
    response.headers["Cache-Control"] = "no-store"
    demo = demo_data_enabled()
    valuation, _ = value_wealth(engine.store, demo, currency, engine.fx, engine.now())
    return WealthOverview(current=valuation, version=valuation.version(), history=wealth_history(engine.store, demo, currency))


def _change(engine: Engine, revision: int, draft: BalanceEdit | None, entry_id: str | None = None) -> Response:
    try:
        change_balance(engine.store, demo_data_enabled(), revision, engine.now(), draft=draft, entry_id=entry_id)
    except WealthConflict as exc:
        raise HTTPException(404 if str(exc) == "balance_not_found" else 409, str(exc)) from None
    return Response(status_code=204)


@router.post("/balances", status_code=204)
def add_balance(edit: BalanceEdit, engine: Engine) -> Response:
    return _change(engine, edit.revision, edit)


@router.put("/balances/{balance_id}", status_code=204)
def edit_balance(balance_id: str, edit: BalanceEdit, engine: Engine) -> Response:
    return _change(engine, edit.revision, edit, balance_id)


@router.delete("/balances/{balance_id}", status_code=204)
def remove_balance(balance_id: str, revision: Annotated[int, Query(ge=0)], engine: Engine) -> Response:
    return _change(engine, revision, None, balance_id)


@router.post("/snapshots")
def record_wealth(request: CaptureWealth, engine: Engine, response: Response) -> WealthSnapshot:
    response.headers["Cache-Control"] = "no-store"
    valuation, reports = value_wealth(engine.store, demo_data_enabled(), request.currency, engine.fx, engine.now())
    try:
        return capture(engine.store, valuation, reports, request.version, engine.now())
    except WealthConflict as exc:
        raise HTTPException(409, str(exc)) from None


@router.get("/snapshots/{snapshot_id}")
def snapshot(snapshot_id: str, engine: Engine, response: Response) -> WealthSnapshot:
    response.headers["Cache-Control"] = "no-store"
    result = wealth_snapshot(engine.store, demo_data_enabled(), snapshot_id)
    if result is None:
        raise HTTPException(404, "wealth_snapshot_not_found")
    return result
