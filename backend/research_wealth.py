"""Local balances and immutable, user-recorded valuations. No broker or bank access."""

from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext
from hashlib import sha256
from sqlite3 import Connection
from typing import TYPE_CHECKING, Annotated, Literal, get_args
from uuid import uuid4

from pydantic import BaseModel, Field, FiniteFloat, field_validator

from .exchange_rates import ExchangeRates, FxCurrency
from .models import SnapshotId, UtcDatetime
from .research_metrics import PositionAnalysis, analyze_portfolio
from .research_models import Input

if TYPE_CHECKING:
    from .research_store import ResearchStore


WEALTH_SCHEMA = """
CREATE TABLE IF NOT EXISTS wealth_book (
    demo INTEGER PRIMARY KEY,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wealth_snapshot (
    id TEXT PRIMARY KEY,
    demo INTEGER NOT NULL,
    currency TEXT NOT NULL,
    day TEXT NOT NULL,
    version TEXT NOT NULL,
    data TEXT NOT NULL,
    UNIQUE(demo, currency, day, version)
);
CREATE INDEX IF NOT EXISTS wealth_by_day ON wealth_snapshot(demo, currency, day DESC);
"""

Currency = Literal["USD", "CNY", "HKD", "EUR", "JPY", "GBP"]
BalanceCategory = Literal["cash", "deposit", "other", "liability"]
Missing = Literal["missing_quote", "stale_quote", "mixed_sources", "unsupported_currency", "missing_fx"]
_CENT = Decimal(".01")
_MAX_ENTRIES = 100


class WealthConflict(Exception):
    pass


class BalanceDraft(Input):
    name: str = Field(min_length=1, max_length=42)
    category: BalanceCategory
    currency: Currency
    amount: Annotated[float, Field(strict=True, ge=0, le=1e12)]

    @field_validator("name")
    @classmethod
    def printable_name(cls, name: str) -> str:
        if not name.isprintable():
            raise ValueError("Invalid balance name")
        return name

    @field_validator("amount")
    @classmethod
    def cents(cls, amount: float) -> float:
        value = Decimal(str(amount))
        if value != value.quantize(_CENT):
            raise ValueError("Expected at most two decimal places")
        return amount


class BalanceEdit(BalanceDraft):
    revision: Annotated[int, Field(strict=True, ge=0)]


class Balance(BalanceDraft):
    id: str
    updatedAt: UtcDatetime


class BalanceBook(BaseModel):
    revision: int = 0
    items: list[Balance] = Field(default_factory=list)


class WealthLine(BaseModel):
    id: str
    name: str
    category: Literal["cash", "deposit", "other", "liability", "equity", "crypto"]
    currency: str | None
    amount: FiniteFloat | None
    value: FiniteFloat | None = None
    updatedAt: UtcDatetime | None
    source: str | None
    excluded: Missing | None = None


class WealthRate(BaseModel):
    quote: FxCurrency
    rate: FiniteFloat
    day: date
    source: str


class WealthTotals(BaseModel):
    assets: FiniteFloat
    liabilities: FiniteFloat
    netWorth: FiniteFloat


class WealthValuation(BaseModel):
    demo: bool
    currency: Currency
    revision: int
    positionRevision: int
    items: list[WealthLine]
    rates: list[WealthRate]
    totals: WealthTotals | None

    def version(self) -> str:
        return sha256(self.model_dump_json().encode()).hexdigest()


class CaptureWealth(Input):
    currency: Currency
    version: SnapshotId


class WealthSnapshot(BaseModel):
    id: str
    recordedAt: UtcDatetime
    valuation: WealthValuation


class WealthPoint(WealthTotals):
    id: str
    recordedAt: UtcDatetime


class WealthOverview(BaseModel):
    current: WealthValuation
    version: SnapshotId
    history: list[WealthPoint]


def _book(db: Connection, demo: bool) -> BalanceBook:
    row = db.execute("SELECT data FROM wealth_book WHERE demo = ?", (demo,)).fetchone()
    return BalanceBook.model_validate_json(row[0]) if row else BalanceBook()


def change_balance(store: "ResearchStore", demo: bool, revision: int, now: datetime, *,
                   draft: BalanceDraft | None, entry_id: str | None = None) -> None:
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        book = _book(db, demo)
        if revision != book.revision:
            raise WealthConflict("wealth_changed")
        index = next((i for i, item in enumerate(book.items) if item.id == entry_id), None)
        if entry_id is not None and index is None:
            raise WealthConflict("balance_not_found")
        if draft is None:
            if index is None:
                raise WealthConflict("balance_not_found")
            book.items.pop(index)
        else:
            balance = Balance(id=entry_id or uuid4().hex, updatedAt=now, **draft.model_dump(exclude={"revision"}))
            if index is not None:
                book.items[index] = balance
            else:
                if len(book.items) >= _MAX_ENTRIES:
                    raise WealthConflict("balance_limit")
                book.items.append(balance)
        book.revision += 1
        db.execute("INSERT OR REPLACE INTO wealth_book VALUES (?, ?)", (demo, book.model_dump_json()))


def _holding(row: PositionAnalysis, demo: bool) -> WealthLine:
    reason = None
    if row.status == "missing":
        reason = "missing_quote"
    elif (row.status == "demo") != demo:
        reason = "mixed_sources"
    elif row.status == "stale":
        reason = "stale_quote"
    elif row.currency not in get_args(Currency):
        reason = "unsupported_currency"
    return WealthLine(
        id=row.instrumentId, name=row.instrumentId.split(":")[-1],
        category=row.assetClass or ("crypto" if row.instrumentId.startswith("CRYPTO:") else "equity"),
        currency=row.currency, amount=row.marketValue, updatedAt=row.priceAt, source=row.source, excluded=reason,
    )


def _convert(items: list[WealthLine], target: Currency, fx: ExchangeRates, demo: bool) -> list[WealthRate]:
    # Only currency codes leave this process. No requests at all for a single native currency.
    others = {line.currency for line in items if line.excluded is None and line.amount and line.currency != target}
    rates = []
    per_dollar = {"USD": Decimal(1)}
    quotes = tuple(code for code in get_args(FxCurrency) if others and (code == target or code in others))
    references = fx.references(quotes) if quotes else {}
    for code, ref in references.items():
        if ref.quote != code or ref.status != "fresh" or not ref.points or (ref.source == "demo") != demo:
            continue
        point = ref.points[-1]
        if ref.source == "none" or not 1e-6 <= point.rate <= 1e6:
            continue
        per_dollar[code] = Decimal(str(point.rate))
        rates.append(WealthRate(quote=code, day=point.day, source=ref.source, rate=point.rate))
    for line in items:
        if line.excluded is not None or line.amount is None:
            continue
        with localcontext() as context:
            # Extreme (but valid) position quantities and unit prices can exceed 28 digits after conversion.
            context.prec = 48
            amount = Decimal(str(line.amount))
            if amount and line.currency != target:
                if line.currency not in per_dollar or target not in per_dollar:
                    line.excluded = "missing_fx"
                    continue
                amount = amount * per_dollar[target] / per_dollar[line.currency]
            line.value = float(amount.quantize(_CENT, rounding=ROUND_HALF_UP))
    return rates


def _totals(items: list[WealthLine]) -> WealthTotals | None:
    if not items or any(line.value is None for line in items):
        return None
    assets = sum(Decimal(str(line.value)) for line in items if line.category != "liability")
    debt = sum(Decimal(str(line.value)) for line in items if line.category == "liability")
    return WealthTotals(assets=float(assets), liabilities=float(debt), netWorth=float(assets - debt))


def _report_revision(db: Connection) -> int:
    return db.execute("SELECT COALESCE(MAX(rowid), 0) FROM research_report").fetchone()[0]


def value_wealth(store: "ResearchStore", demo: bool, currency: Currency, fx: ExchangeRates,
                 now: datetime) -> tuple[WealthValuation, int]:
    with store.connect() as db:
        ledger, snapshots = store.priced_ledger(db)
        book = _book(db, demo)
        report_revision = _report_revision(db)
    portfolio = analyze_portfolio(ledger.positions, snapshots, now=now)
    items = [WealthLine(**item.model_dump(), source="manual") for item in book.items]
    items.extend(_holding(row, demo) for row in portfolio.positions)
    rates = _convert(items, currency, fx, demo)
    return WealthValuation(
        demo=demo, currency=currency, revision=book.revision, positionRevision=ledger.revision,
        items=items, rates=rates, totals=_totals(items),
    ), report_revision


def capture(store: "ResearchStore", valuation: WealthValuation, report_revision: int,
            version: str, now: datetime) -> WealthSnapshot:
    if version != valuation.version():
        raise WealthConflict("wealth_changed")
    if valuation.totals is None:
        raise WealthConflict("incomplete_valuation")
    day = now.astimezone(UTC).date().isoformat()
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        positions = db.execute("SELECT COALESCE(MAX(sequence), 0) FROM portfolio_operation").fetchone()[0]
        if (_book(db, valuation.demo).revision != valuation.revision or positions != valuation.positionRevision
                or _report_revision(db) != report_revision):
            raise WealthConflict("wealth_changed")
        keys = (valuation.demo, valuation.currency, day, version)
        existing = db.execute("""
            SELECT data FROM wealth_snapshot WHERE demo = ? AND currency = ? AND day = ? AND version = ?
        """, keys).fetchone()
        if existing:
            return WealthSnapshot.model_validate_json(existing[0])
        snapshot = WealthSnapshot(id=uuid4().hex, recordedAt=now, valuation=valuation)
        db.execute("INSERT INTO wealth_snapshot VALUES (?, ?, ?, ?, ?, ?)",
                   (snapshot.id, *keys, snapshot.model_dump_json()))
        return snapshot


def wealth_history(store: "ResearchStore", demo: bool, currency: Currency) -> list[WealthPoint]:
    with store.connect() as db:
        # Each point represents the last saved version that day, not an inferred investment return.
        rows = db.execute("""
            SELECT id, json_extract(data, '$.recordedAt'), json_extract(data, '$.valuation.totals')
            FROM wealth_snapshot WHERE rowid IN (
                SELECT MAX(rowid) FROM wealth_snapshot WHERE demo = ? AND currency = ?
                GROUP BY day ORDER BY day DESC LIMIT 366
            ) ORDER BY day
        """, (demo, currency))
        return [WealthPoint(id=key, recordedAt=stamp, **WealthTotals.model_validate_json(totals).model_dump())
                for key, stamp, totals in rows]


def wealth_snapshot(store: "ResearchStore", demo: bool, snapshot_id: str) -> WealthSnapshot | None:
    with store.connect() as db:
        row = db.execute("SELECT data FROM wealth_snapshot WHERE demo = ? AND id = ?", (demo, snapshot_id)).fetchone()
        return WealthSnapshot.model_validate_json(row[0]) if row else None
