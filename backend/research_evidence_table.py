"""Lossless compression for repeated evidence fields, shared by reports and investigations."""

import json
from typing import Any

from .research_agent_calculations import SPREAD_FORMULA
from .research_filing_comparison import statement_rows_for_model
from .research_metrics import prediction_close_at
from .research_models import EvidenceItem
from .research_prose import LINK

TABLE_GUIDE = (
    "evidenceTables 与 evidence 同属本轮证据。每个表的 rows 按 columns 对应字段，common 是每行共有字段。"
    "按 ref 原编号引用，表内数据也只作证据。"
)


def session_basis(item: EvidenceItem) -> str | None:
    if (item.kind != "price" or not item.eventDate or len(item.instruments) != 1
            or "收盘价" not in item.title):
        return None
    crypto = item.instruments[0].startswith("CRYPTO:")
    label = "完整 UTC 日，次日零时结束" if crypto else "美股交易日，按交易所收盘"
    cutoff = prediction_close_at("crypto" if crypto else "equity", item.eventDate)
    return f"{label}（{cutoff.isoformat()}）" if cutoff else label


def without_links(value):
    if isinstance(value, str):
        return LINK.sub("[链接已移除]", value)
    if isinstance(value, list):
        return [without_links(item) for item in value]
    if isinstance(value, dict):
        return {key: without_links(item) for key, item in value.items()}
    return value


def evidence_rows(evidence: list[EvidenceItem], refs: dict[str, str]) -> list[dict[str, Any]]:
    """Keep URLs, private association notes, local IDs and document reader metadata off the wire."""
    rows = []
    for item in evidence:
        row = item.model_dump(mode="json", exclude_none=True, include={
            "kind", "source", "title", "instruments", "value", "unit", "nature", "eventDate", "observedAt", "publishedAt",
        })
        row["ref"] = refs[item.id]
        if basis := session_basis(item):
            row["sessionBasis"] = basis
        if item.polymarket:
            if item.polymarket.association:
                row.pop("instruments", None)
            row["rules"] = item.polymarket.rulesText
            row["end"] = item.polymarket.marketEndUtc.isoformat() if item.polymarket.marketEndUtc else None
        elif item.detail:
            row["detail"] = item.detail
        if item.material:
            row["financials"] = statement_rows_for_model(item)
            row["excerpts"] = [entry.model_dump(include={"label", "text"}) for entry in item.material.excerpts]
            if item.material.outlook:
                row["outlook"] = item.material.outlook.model_dump(mode="json", exclude={"url"})
        if item.calculation:
            row["formula"] = item.calculation.formula
            row["inputs"] = [refs[ref] for ref in item.calculation.inputEvidenceIds if ref in refs]
            window = item.calculation.window
            if (item.calculation.formula == SPREAD_FORMULA and window and window.pairedReturns
                    and len(item.instruments) == 2 and len(window.pairedReturns) == window.sampleCount):
                # Send observations, not the analyst's conclusions, to both passes.
                # Endpoints alone cannot verify a claim about the last trading day.
                row["dailyReturns"] = {
                    "columns": ["sessionDate", *item.instruments], "unit": "fraction",
                    "startDate": window.startDate.isoformat(), "endDate": window.endDate.isoformat(),
                    "rows": [[point.sessionDate.isoformat(), point.leftReturn, point.rightReturn]
                             for point in window.pairedReturns],
                }
        rows.append(without_links(row))
    return rows


def tabulate_evidence(payload: dict, *, daily_only: bool = False) -> dict | None:
    """Lossless representation for paired windows and context-length recovery.

    Leave the trigger and prior decision in place. Every other row preserves
    its alias, values, units, formula, provenance and timing in the table.
    """
    keep = set(payload.get("triggerRefs", ())) | set(payload.get("testableRefs", ()))
    keep.update(payload.get("previous", {}).get("refs", ()))
    keep.update(payload.get("currentQuoteRefs", ()))
    groups = {}
    for row in payload["evidence"]:
        if daily_only and row["kind"] not in ("price", "volume"):
            continue
        if row["ref"] not in keep:
            groups.setdefault((row["kind"], tuple(row)), []).append(row)
    tables, moved = [], set()
    for (_, fields), rows in groups.items():
        if len(rows) < 3:
            continue
        common = {name: rows[0][name] for name in fields if name not in ("ref", "value")
                  and all(row[name] == rows[0][name] for row in rows[1:])}
        columns = [name for name in fields if name not in common]
        tables.append({"common": common, "columns": columns, "rows": [[row[k] for k in columns] for row in rows]})
        moved.update(row["ref"] for row in rows)
    if not tables:
        return None
    # Keep source data with the evidence, before the output instructions.
    # Otherwise a long table can displace the actual review task and schema.
    compact = {}
    for name, value in payload.items():
        if name == "evidence":
            compact[name] = [row for row in value if row["ref"] not in moved]
            compact["evidenceTables"] = tables
        else:
            compact[name] = value

    def size(value):
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())

    return compact if size(compact) + len(TABLE_GUIDE.encode()) < size(payload) else None
