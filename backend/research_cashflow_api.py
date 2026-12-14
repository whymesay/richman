"""Single-user monthly cashflow. No market, notification or external banking providers."""

from contextlib import contextmanager
from datetime import UTC, timedelta
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response

from .research_api import Engine
from .research_cashflow import (
    BudgetEdit, CashflowConflict, CashflowOverview, CashflowSummary, EntryEdit, Month,
    cashflow, cashflow_summary, remove_entry, save_entry, set_budget,
)
from .research_cashflow_csv import (
    CashflowImport, CashflowPreview, CashflowSheet, SheetError, import_sheet, preview_sheet,
)
from .research_wealth import Currency
from .vendor_config import demo_data_enabled

router = APIRouter(prefix="/api/v1/research/cashflow", tags=["Personal cashflow"])


@contextmanager
def _translate_errors():
    try:
        yield
    except CashflowConflict as error:
        code = 404 if str(error) == "cashflow_entry_not_found" else 409
        raise HTTPException(code, str(error)) from None
    except SheetError as error:
        raise HTTPException(422, str(error)) from None


@router.get("")
def overview(engine: Engine, response: Response, month: Month, currency: Currency = "CNY") -> CashflowOverview:
    response.headers["Cache-Control"] = "no-store"
    return cashflow(engine.store, demo_data_enabled(), month, currency)


@router.get("/summary")
def summary(engine: Engine, response: Response, month: Month, currency: Currency = "CNY") -> CashflowSummary:
    response.headers["Cache-Control"] = "no-store"
    return cashflow_summary(engine.store, demo_data_enabled(), month, currency)


@router.post("/import/preview")
def preview(sheet: CashflowSheet, engine: Engine, response: Response) -> CashflowPreview:
    response.headers["Cache-Control"] = "no-store"
    with _translate_errors():
        return preview_sheet(engine.store, demo_data_enabled(), sheet, engine.now().astimezone(UTC))


@router.post("/import", status_code=204)
def commit(sheet: CashflowImport, engine: Engine) -> Response:
    with _translate_errors():
        import_sheet(engine.store, demo_data_enabled(), sheet, engine.now().astimezone(UTC))
    return Response(status_code=204)


@router.put("/budget", status_code=204)
def budget(edit: BudgetEdit, engine: Engine) -> Response:
    with _translate_errors():
        set_budget(engine.store, demo_data_enabled(), edit)
    return Response(status_code=204)


def _save(edit: EntryEdit, engine: Engine, entry_id: str | None = None) -> Response:
    now = engine.now().astimezone(UTC)
    # The entry is dated by the user's local calendar. UTC+14 is the latest possible local date.
    if edit.day > (now + timedelta(hours=14)).date():
        raise HTTPException(422, "cashflow_future_date")
    with _translate_errors():
        save_entry(engine.store, demo_data_enabled(), edit, now, entry_id)
    return Response(status_code=204)


@router.post("/entries", status_code=204)
def add_entry(edit: EntryEdit, engine: Engine) -> Response:
    return _save(edit, engine)


@router.put("/entries/{entry_id}", status_code=204)
def update_entry(entry_id: str, edit: EntryEdit, engine: Engine) -> Response:
    return _save(edit, engine, entry_id)


@router.delete("/entries/{entry_id}", status_code=204)
def delete_entry(entry_id: str, revision: Annotated[int, Query(ge=0)], engine: Engine) -> Response:
    with _translate_errors():
        remove_entry(engine.store, demo_data_enabled(), entry_id, revision)
    return Response(status_code=204)
