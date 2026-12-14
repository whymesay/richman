"""Validate a local ledger before committing it as a single revision."""

import csv
from datetime import date, datetime, timedelta
from io import StringIO
import re
import sqlite3
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from .research_cashflow import EntryFields, Revision, _edit, _revision, insert_entry
from .research_csv import unescape_text
from .research_models import Input

if TYPE_CHECKING:
    from .research_store import ResearchStore

_HEADERS = {"日期": "day", "收支": "kind", "分类": "category", "金额": "amount", "币种": "currency", "备注": "note"}
_KINDS = {"支出": "expense", "收入": "income"}
_CATEGORIES = {
    "餐饮": "food", "交通": "transport", "居住": "housing", "购物": "shopping", "医疗": "health",
    "学习": "education", "休闲": "leisure", "缴费": "bills", "其他支出": "other_expense",
    "工资": "salary", "奖金": "bonus", "利息分红": "interest", "其他收入": "other_income",
}
_MAX_ROWS = 500


class SheetError(Exception):
    pass


class CashflowSheet(Input):
    # Keep leading empty cells and the physical line numbers intact.
    model_config = ConfigDict(str_strip_whitespace=False)
    csv: str = Field(max_length=131_072)


class CashflowImport(CashflowSheet):
    revision: Revision
    includeDuplicates: StrictBool = False


class ImportIssue(BaseModel):
    line: int
    reason: Literal["fields", "day", "future", "kind", "category", "amount", "currency", "note", "format"]


class ImportRow(EntryFields):
    line: int
    duplicate: bool


class CashflowPreview(BaseModel):
    revision: Revision
    rows: list[ImportRow]
    issues: list[ImportIssue]


def _parse(text: str, today: date) -> tuple[list[tuple[int, EntryFields]], list[ImportIssue]]:
    reader = csv.reader(StringIO(text.removeprefix("\ufeff"), newline=""), strict=True)
    rows, issues = [], []
    try:
        header = next((row for row in reader if row), None)
        if not header:
            raise SheetError("cashflow_csv_empty")
        columns = [_HEADERS.get(name.strip(), name.strip().lower()) for name in header]
        expected = set(_HEADERS.values())
        if len(set(columns)) != len(columns) or set(columns) not in (expected, expected - {"note"}):
            raise SheetError("cashflow_csv_header")
        for row in reader:
            if not row:
                continue
            if len(rows) + len(issues) >= _MAX_ROWS:
                raise SheetError("cashflow_csv_too_large")
            line = reader.line_num
            if len(row) != len(columns):
                issues.append(ImportIssue(line=line, reason="fields"))
                continue
            data = dict(zip(columns, (cell.strip() for cell in row)))
            if not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,2})?", data["amount"]):
                issues.append(ImportIssue(line=line, reason="amount"))
                continue
            note = unescape_text(data.get("note", ""))
            try:
                entry = EntryFields(
                    day=data["day"], kind=_KINDS.get(data["kind"], data["kind"].lower()),
                    category=_CATEGORIES.get(data["category"], data["category"].lower()),
                    amount=float(data["amount"]), currency=data["currency"].upper(), note=note,
                )
            except ValidationError as error:
                location = error.errors(include_input=False)[0]["loc"]
                issues.append(ImportIssue(line=line, reason=location[0] if location else "category"))
                continue
            if entry.day > today:
                issues.append(ImportIssue(line=line, reason="future"))
            else:
                rows.append((line, entry))
    except csv.Error:
        issues.append(ImportIssue(line=reader.line_num, reason="format"))
    if not rows and not issues:
        raise SheetError("cashflow_csv_empty")
    return rows, issues


def _mark_duplicates(db: sqlite3.Connection, demo: bool, rows: list[tuple[int, EntryFields]]) -> list[ImportRow]:
    seen = set()
    marked = []
    for line, entry in rows:
        key = entry.values()
        duplicate = key in seen or db.execute("""
            SELECT 1 FROM cashflow_entry WHERE demo=? AND currency=? AND day=? AND kind=?
            AND category=? AND cents=? AND note=? LIMIT 1
        """, (demo, *key)).fetchone() is not None
        marked.append(ImportRow(**entry.model_dump(), line=line, duplicate=duplicate))
        seen.add(key)
    return marked


def preview_sheet(store: "ResearchStore", demo: bool, sheet: CashflowSheet, now: datetime) -> CashflowPreview:
    rows, issues = _parse(sheet.csv, (now + timedelta(hours=14)).date())
    with store.connect() as db:
        db.execute("BEGIN")
        return CashflowPreview(revision=_revision(db, demo), rows=_mark_duplicates(db, demo, rows), issues=issues)


def import_sheet(store: "ResearchStore", demo: bool, sheet: CashflowImport, now: datetime) -> None:
    rows, issues = _parse(sheet.csv, (now + timedelta(hours=14)).date())
    if issues:
        raise SheetError("cashflow_csv_invalid")
    with _edit(store, demo, sheet.revision) as db:
        selected = [row for row in _mark_duplicates(db, demo, rows) if sheet.includeDuplicates or not row.duplicate]
        if not selected:
            raise SheetError("cashflow_csv_duplicates")
        for row in selected:
            insert_entry(db, demo, row, now)
