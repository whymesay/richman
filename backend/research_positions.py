"""Local position ledger. Every balance change and its audit row commit together."""

import sqlite3
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, localcontext
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError

from .models import UtcDatetime
from .research_metrics import PortfolioPosition
from .research_models import Input, InstrumentId


POSITIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS portfolio_operation (
    sequence INTEGER PRIMARY KEY,
    data TEXT NOT NULL
);
"""

Amount = Annotated[float, Field(strict=True, ge=1e-12, le=1e12)]
OperationKind = Literal["create", "edit", "import", "remove", "buy", "sell"]


class PositionConflict(Exception):
    """The submitted change cannot be applied to the current portfolio."""


class PositionTrade(Input):
    instrumentId: InstrumentId
    side: Literal["buy", "sell"]
    quantity: Amount
    price: Amount
    fee: Annotated[float, Field(strict=True, ge=0, le=1e12)] = 0
    revision: Annotated[int, Field(strict=True, ge=0)]
    note: str | None = Field(default=None, max_length=240)


class PositionOperation(BaseModel):
    id: str
    instrumentId: str
    recordedAt: UtcDatetime
    kind: OperationKind
    currency: str | None
    before: PortfolioPosition | None
    after: PortfolioPosition | None
    quantity: float | None
    price: float | None
    fee: float | None
    realizedPnl: float | None
    note: str | None


class OperationPage(BaseModel):
    items: list[PositionOperation]
    nextCursor: str | None


class PositionLedger(BaseModel):
    positions: list[PortfolioPosition]
    revision: int
    operations: OperationPage
    realizedByCurrency: dict[str, float]


class PositionImportRow(BaseModel):
    before: PortfolioPosition | None
    after: PortfolioPosition
    currency: str
    action: Literal["add", "update", "unchanged"]


class PositionImportPreview(BaseModel):
    revision: int
    rows: list[PositionImportRow]


def merge_import(before: PortfolioPosition | None, item: PortfolioPosition) -> PortfolioPosition:
    # Omitted columns retain the existing value. Explicitly empty cells reset it.
    return before.model_copy(update=item.model_dump(exclude_unset=True)) if before else item


def preview_import(
    current: PositionLedger, items: list[PortfolioPosition], currencies: dict[str, str],
) -> PositionImportPreview:
    existing = {row.instrumentId: row for row in current.positions}
    rows = []
    for item in items:
        before = existing.get(item.instrumentId)
        after = merge_import(before, item)
        rows.append(PositionImportRow(
            before=before, after=after, currency=currencies[item.instrumentId],
            action="add" if before is None else "unchanged" if before == after else "update",
        ))
    return PositionImportPreview(revision=current.revision, rows=rows)


def operations(db: sqlite3.Connection, before: int | None = None, limit: int = 20) -> OperationPage:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'portfolio_operation'").fetchone():
        return OperationPage(items=[], nextCursor=None)
    rows = db.execute("""
        SELECT sequence, data FROM portfolio_operation
        WHERE sequence < ? ORDER BY sequence DESC LIMIT ?
    """, (before if before is not None else 2**63 - 1, limit + 1)).fetchall()
    return OperationPage(items=[PositionOperation.model_validate_json(data) for _, data in rows[:limit]],
                         nextCursor=str(rows[limit - 1][0]) if len(rows) > limit else None)


def _revision(db: sqlite3.Connection) -> int:
    return db.execute("SELECT COALESCE(MAX(sequence), 0) FROM portfolio_operation").fetchone()[0]


def ledger(db: sqlite3.Connection) -> PositionLedger:
    db.execute("BEGIN")
    positions = [PortfolioPosition.model_validate_json(row[0]) for row in db.execute(
        "SELECT data FROM portfolio_position ORDER BY instrument_id")]
    # A read-only backup made before the ledger was introduced cannot run migrations.
    page = operations(db)
    if not page.items:
        return PositionLedger(positions=positions, revision=0, operations=page, realizedByCurrency={})
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for currency, pnl in db.execute("""
        SELECT json_extract(data, '$.currency'), json_extract(data, '$.realizedPnl')
        FROM portfolio_operation WHERE json_extract(data, '$.kind') = 'sell'
    """):
        totals[currency] += Decimal(str(pnl))
    return PositionLedger(positions=positions, revision=_revision(db), operations=page,
                          realizedByCurrency={currency: float(value) for currency, value in sorted(totals.items())})


def _begin(db: sqlite3.Connection, revision: int | None) -> None:
    db.execute("BEGIN IMMEDIATE")
    if revision is not None and revision != _revision(db):
        raise PositionConflict("portfolio_changed")


def _position(db: sqlite3.Connection, instrument_id: str) -> PortfolioPosition | None:
    row = db.execute("SELECT data FROM portfolio_position WHERE instrument_id = ?", (instrument_id,)).fetchone()
    return PortfolioPosition.model_validate_json(row[0]) if row else None


def _record(
    db: sqlite3.Connection, now: datetime, kind: OperationKind, instrument_id: str, currency: str | None,
    before: PortfolioPosition | None, after: PortfolioPosition | None, *, trade: PositionTrade | None = None,
    realized: Decimal | None = None,
) -> PositionOperation:
    if after is None:
        db.execute("DELETE FROM portfolio_position WHERE instrument_id = ?", (instrument_id,))
    else:
        db.execute("""
            INSERT INTO portfolio_position VALUES (?, ?) ON CONFLICT(instrument_id) DO UPDATE SET data = excluded.data
        """, (instrument_id, after.model_dump_json()))
    operation = PositionOperation(
        id=uuid4().hex, instrumentId=instrument_id, recordedAt=now, kind=kind, currency=currency,
        before=before, after=after, quantity=trade.quantity if trade else None,
        price=trade.price if trade else None, fee=trade.fee if trade else None,
        realizedPnl=float(realized) if realized is not None else None, note=trade.note if trade else None,
    )
    db.execute("INSERT INTO portfolio_operation(data) VALUES (?)", (operation.model_dump_json(),))
    return operation


def save_positions(
    db: sqlite3.Connection, positions: list[PortfolioPosition], currencies: dict[str, str], now: datetime, *,
    revision: int | None, importing: bool = False, create_only: bool = False,
) -> list[PortfolioPosition]:
    _begin(db, revision)
    result = []
    for item in positions:
        key = item.instrumentId
        before = _position(db, key)
        if before is not None and create_only:
            raise PositionConflict("position_already_exists")
        if importing:
            item = merge_import(before, item)
        if before != item:
            kind = "import" if importing else "edit" if before else "create"
            _record(db, now, kind, key, currencies[key], before, item)
        result.append(item)
    return result


def remove_position(
    db: sqlite3.Connection, instrument_id: str, currency: str | None, now: datetime, revision: int | None,
) -> bool:
    _begin(db, revision)
    before = _position(db, instrument_id)
    if not before:
        return False
    _record(db, now, "remove", instrument_id, currency, before, None)
    return True


def record_trade(db: sqlite3.Connection, trade: PositionTrade, currency: str, now: datetime) -> PositionOperation:
    _begin(db, trade.revision)
    before = _position(db, trade.instrumentId)
    if trade.side == "sell" and (before is None or trade.quantity > before.quantity):
        raise PositionConflict("position_oversold")
    if before is not None and before.entryPrice is None:
        raise PositionConflict("position_cost_missing")

    # Avoid residual positions from binary floating-point subtraction (e.g. 0.3 - 0.1 - 0.2).
    with localcontext() as context:
        context.prec = 60
        quantity, price, fee = (Decimal(str(value)) for value in (trade.quantity, trade.price, trade.fee))
        units = Decimal(str(before.quantity)) if before else Decimal(0)
        cost = Decimal(str(before.entryPrice)) if before else Decimal(0)
        realized = None
        if trade.side == "buy":
            cost = (units * cost + quantity * price + fee) / (units + quantity)
            units += quantity
        else:
            realized = (price - cost) * quantity - fee
            units -= quantity
        after = None
        if units:
            # Keep the same numeric contract as the stored holdings. Reject unrepresentable
            # changes instead of rounding away a small purchase or leaving an unsellable lot.
            if Decimal(str(float(units))) != units:
                raise PositionConflict("position_out_of_range")
            fields = before.model_dump() if before else {"instrumentId": trade.instrumentId}
            try:
                after = PortfolioPosition.model_validate({**fields, "quantity": float(units), "entryPrice": float(cost)})
            except ValidationError:
                raise PositionConflict("position_out_of_range") from None
    return _record(db, now, trade.side, trade.instrumentId, currency, before, after, trade=trade, realized=realized)
