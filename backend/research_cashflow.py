"""Local income, spending and monthly budgets, separate from point-in-time account balances."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
import sqlite3
from typing import TYPE_CHECKING, Annotated, Literal, get_args
from uuid import uuid4

from pydantic import AfterValidator, BaseModel, Field, field_validator, model_validator

from .models import UtcDatetime
from .research_models import Input
from .research_wealth import Currency

if TYPE_CHECKING:
    from .research_store import ResearchStore


CASHFLOW_SCHEMA = """
CREATE TABLE IF NOT EXISTS cashflow_revision (
    demo INTEGER PRIMARY KEY, revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS cashflow_entry (
    id TEXT PRIMARY KEY, demo INTEGER NOT NULL, currency TEXT NOT NULL, day TEXT NOT NULL,
    kind TEXT NOT NULL, category TEXT NOT NULL, cents INTEGER NOT NULL, note TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cashflow_month ON cashflow_entry(demo, currency, day);
CREATE TABLE IF NOT EXISTS cashflow_budget (
    demo INTEGER NOT NULL, currency TEXT NOT NULL, month TEXT NOT NULL, cents INTEGER NOT NULL,
    PRIMARY KEY (demo, currency, month)
);
"""


def _valid_amount(value: float) -> float:
    if _cents(value) / 100 != value:
        raise ValueError("Expected at most two decimal places")
    return value


def _cents(value: float) -> int:
    return int(Decimal(str(value)) * 100)


def _valid_month(value: str) -> str:
    date.fromisoformat(value + "-01")
    return value


Month = Annotated[str, Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$"), AfterValidator(_valid_month)]
Money = Annotated[float, Field(strict=True, gt=0, le=1e9), AfterValidator(_valid_amount)]
Revision = Annotated[int, Field(strict=True, ge=0)]
Income = Literal["salary", "bonus", "interest", "other_income"]
Expense = Literal["food", "transport", "housing", "shopping", "health", "education", "leisure", "bills", "other_expense"]
Kind = Literal["expense", "income"]


class CashflowConflict(Exception):
    pass


class EntryFields(Input):
    currency: Currency
    kind: Kind
    category: Income | Expense
    amount: Money
    day: date
    note: str = Field(default="", max_length=80)

    @field_validator("day", mode="before")
    @classmethod
    def local_day(cls, value):
        if isinstance(value, date) and not isinstance(value, datetime):
            return value
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError("Expected a local calendar date")
        return value

    @field_validator("note")
    @classmethod
    def printable_note(cls, value: str) -> str:
        if not value.isprintable():
            raise ValueError("Invalid entry note")
        return value

    @model_validator(mode="after")
    def check_category(self):
        if (self.kind == "income") != (self.category in get_args(Income)):
            raise ValueError("Category is incompatible with the entry type")
        return self

    def values(self) -> tuple[str, str, str, str, int, str]:
        return self.currency, self.day.isoformat(), self.kind, self.category, _cents(self.amount), self.note


class EntryEdit(EntryFields):
    revision: Revision


class CashflowEntry(EntryFields):
    id: str
    updatedAt: UtcDatetime


class BudgetEdit(Input):
    month: Month
    currency: Currency
    amount: Money | None
    revision: Revision


class MonthSummary(BaseModel):
    month: Month
    count: int
    income: float
    expenses: float
    budget: float | None


class CashflowSummary(MonthSummary):
    currency: Currency
    demo: bool
    revision: Revision


class CashflowOverview(BaseModel):
    month: Month
    currency: Currency
    demo: bool
    revision: Revision
    months: list[MonthSummary]
    entries: list[CashflowEntry]


def _revision(db: sqlite3.Connection, demo: bool) -> int:
    row = db.execute("SELECT revision FROM cashflow_revision WHERE demo=?", (demo,)).fetchone()
    return row[0] if row else 0


@contextmanager
def _edit(store: "ResearchStore", demo: bool, revision: int) -> Iterator[sqlite3.Connection]:
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if _revision(db, demo) != revision:
            raise CashflowConflict("cashflow_changed")
        yield db
        db.execute("""
            INSERT INTO cashflow_revision (demo, revision) VALUES (?, ?)
            ON CONFLICT(demo) DO UPDATE SET revision=excluded.revision
        """, (demo, revision + 1))


def set_budget(store: "ResearchStore", demo: bool, edit: BudgetEdit) -> None:
    with _edit(store, demo, edit.revision) as db:
        keys = (demo, edit.currency, edit.month)
        if edit.amount is None:
            db.execute("DELETE FROM cashflow_budget WHERE demo=? AND currency=? AND month=?", keys)
        else:
            db.execute("""
                INSERT INTO cashflow_budget VALUES (?, ?, ?, ?)
                ON CONFLICT(demo, currency, month) DO UPDATE SET cents=excluded.cents
            """, (*keys, _cents(edit.amount)))


def insert_entry(db: sqlite3.Connection, demo: bool, entry: EntryFields, now: datetime) -> None:
    db.execute("INSERT INTO cashflow_entry VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (uuid4().hex, demo, *entry.values(), now.isoformat()))


def save_entry(store: "ResearchStore", demo: bool, edit: EntryEdit, now: datetime, entry_id: str | None = None) -> None:
    with _edit(store, demo, edit.revision) as db:
        if entry_id is None:
            insert_entry(db, demo, edit, now)
        else:
            result = db.execute("""
                UPDATE cashflow_entry SET currency=?, day=?, kind=?, category=?, cents=?, note=?, updated=?
                WHERE id=? AND demo=?
            """, (*edit.values(), now.isoformat(), entry_id, demo))
            if not result.rowcount:
                raise CashflowConflict("cashflow_entry_not_found")


def remove_entry(store: "ResearchStore", demo: bool, entry_id: str, revision: int) -> None:
    with _edit(store, demo, revision) as db:
        if not db.execute("DELETE FROM cashflow_entry WHERE id=? AND demo=?", (entry_id, demo)).rowcount:
            raise CashflowConflict("cashflow_entry_not_found")


def _last_months(month: str) -> list[str]:
    year, number = map(int, month.split("-"))
    index = (year - 1) * 12 + number - 1
    return [f"{i // 12 + 1:04}-{i % 12 + 1:02}" for i in range(max(0, index - 5), index + 1)]


def _totals(db: sqlite3.Connection, demo: bool, currency: Currency, months: list[str]) -> list[MonthSummary]:
    budgets = dict(db.execute("""
        SELECT month, cents FROM cashflow_budget WHERE demo=? AND currency=? AND month BETWEEN ? AND ?
    """, (demo, currency, months[0], months[-1])))
    # Integer minor units avoid rounding individual transactions in the totals.
    sums = {key: (count, income, expenses) for key, count, income, expenses in db.execute("""
        SELECT substr(day, 1, 7), count(*),
               sum(CASE WHEN kind='income' THEN cents ELSE 0 END),
               sum(CASE WHEN kind='expense' THEN cents ELSE 0 END)
        FROM cashflow_entry WHERE demo=? AND currency=? AND day BETWEEN ? AND ? GROUP BY 1
    """, (demo, currency, months[0] + "-01", months[-1] + "-31"))}
    trend = []
    for key in months:
        count, income, expenses = sums.get(key, (0, 0, 0))
        trend.append(MonthSummary(month=key, count=count, income=income / 100, expenses=expenses / 100,
                                  budget=budgets[key] / 100 if key in budgets else None))
    return trend


def cashflow_summary(store: "ResearchStore", demo: bool, month: str, currency: Currency) -> CashflowSummary:
    with store.connect() as db:
        db.execute("BEGIN")
        revision = _revision(db, demo)
        summary, = _totals(db, demo, currency, [month])
    return CashflowSummary(**summary.model_dump(), currency=currency, demo=demo, revision=revision)


def cashflow(store: "ResearchStore", demo: bool, month: str, currency: Currency) -> CashflowOverview:
    with store.connect() as db:
        db.execute("BEGIN")
        revision = _revision(db, demo)
        trend = _totals(db, demo, currency, _last_months(month))
        entries = [
            CashflowEntry(id=key, currency=currency, day=day, kind=kind, category=category, amount=cents / 100,
                          note=note, updatedAt=updated)
            for key, day, kind, category, cents, note, updated in db.execute("""
                SELECT id, day, kind, category, cents, note, updated FROM cashflow_entry
                WHERE demo=? AND currency=? AND day BETWEEN ? AND ? ORDER BY day DESC, updated DESC, id
            """, (demo, currency, month + "-01", month + "-31"))
        ]
    return CashflowOverview(month=month, currency=currency, demo=demo, revision=revision, months=trend, entries=entries)
