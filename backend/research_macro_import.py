"""Offline CPI expectation imports. Dates in an economic calendar are *release* dates."""
import argparse
import csv
import json
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, time
from decimal import Decimal
from hashlib import sha256
from io import BytesIO, TextIOWrapper
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field

from .market import NEW_YORK
from .research_macro_archive import basis
from .research_macro_events import METRICS, Kind, Metric, Month, Precision, Provider, Release, Snapshot, select_snapshot
from .research_sources import _source_url
from .research_store import ResearchStore


_FOREX_URL = "https://huggingface.co/datasets/Ehsanrs2/Forex_Factory_Calendar/resolve/main/forex_factory_cache.csv"
_FOREX_METRICS = {
    "CPI m/m": "headline_mom", "CPI y/y": "headline_yoy",
    "Core CPI m/m": "core_mom", "Core CPI y/y": "core_yoy",
}
_MAX_BYTES = 64 * 1024 * 1024
_MAX_RECORD = 16_384
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?(Z|[+-][0-9]{2}:?[0-5][0-9])")


class _ManualRow(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    referenceMonth: Month
    metric: Metric
    provider: Provider
    kind: Kind = "consensus"
    forecast: str | None
    sourceColumn: str
    sourceUrl: str
    sourceRecordId: str | None = Field(default=None, min_length=1, max_length=256)
    evidenceNote: str = Field(default="", max_length=500)
    publishedAt: str | None = None
    sourceVersionAt: str | None = None
    sourceTimezone: str | None = None
    versionVerified: bool = False
    documentSha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    unit: Literal["percent"] = "percent"
    periodMonths: Literal[1, 12] | None = None
    seasonality: Literal["SA", "NSA"] | None = None


class _Rejected(ValueError):
    """Only stable codes, never untrusted fields, should reach the import log."""


def _percent(value: str | None) -> Decimal | None:
    if value is None or value.strip() in {"", "—", "N/A"}:
        return None
    value = value.strip()
    if not re.fullmatch(r"[+-]?[0-9]{1,4}(?:\.[0-9]{1,10})?%", value):
        raise _Rejected("invalid_percent")
    return Decimal(value[:-1])


def _instant(value: str) -> datetime:
    if not _TIMESTAMP.fullmatch(value):
        raise _Rejected("offset_required")
    return datetime.fromisoformat(value).astimezone(UTC)


def _publication(
    row: _ManualRow, event: Release, captured: datetime,
) -> tuple[datetime | None, datetime | None, Precision]:
    if not row.publishedAt:
        return None, None, "unknown"
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", row.publishedAt):
        if not row.sourceTimezone:
            raise _Rejected("source_timezone_required")
        day = date.fromisoformat(row.publishedAt)
        zone = ZoneInfo(row.sourceTimezone)
        if day > captured.astimezone(zone).date():
            raise _Rejected("future_publication")
        # A calendar date is not an instant. Keep published_at null and bound
        # availability by the end of that source day, even across DST changes.
        upper = datetime.combine(day, time.max, zone).astimezone(UTC)
        if event.released_at and day >= event.released_at.astimezone(NEW_YORK).date():
            upper = max(upper, event.released_at)
        return None, upper, "date"
    instant = _instant(row.publishedAt)
    if instant > captured:
        raise _Rejected("future_publication")
    return instant, instant, "instant"


def _unique_fields(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise _Rejected("duplicate_field")
    return result


def _manual(raw: str, releases: dict[str, Release], verified: bool, captured: datetime, file_hash: str) -> Snapshot:
    row = _ManualRow.model_validate(json.loads(raw, object_pairs_hook=_unique_fields))
    event = releases.get(row.referenceMonth)
    if event is None or event.status not in {"scheduled", "released"}:
        raise _Rejected("unmatched_release")
    period, seasonality = basis(row.metric)
    if row.periodMonths not in {None, period} or row.seasonality not in {None, seasonality}:
        raise _Rejected("metric_mismatch")
    # A bank's own forecast, prior value or model is not its survey column.
    columns = {"nowcast"} if row.kind == "nowcast" else {
        "consensus", "market median", "survey median", "market consensus (median)",
    }
    if not verified and row.kind == "consensus":
        columns.add("forecast")
    if row.sourceColumn.casefold() not in columns:
        raise _Rejected("wrong_column")
    url = str(_source_url(row.sourceUrl, original=True))
    published, upper, precision = _publication(row, event, captured)
    if row.sourceVersionAt:
        modified = _instant(row.sourceVersionAt)
        if modified > captured or not upper:
            raise _Rejected("invalid_version_time")
        if not verified and event.released_at and modified >= event.released_at:
            raise _Rejected("post_release_version")
        # A PDF masthead can predate the file itself. Later editions must not
        # inherit the first edition's timestamp.
        upper = max(upper, modified)
    if verified and not (row.versionVerified and row.sourceRecordId and row.evidenceNote and upper):
        raise _Rejected("unverified_version")
    note = f"{row.sourceColumn} · {row.evidenceNote}"
    if precision == "date":
        note += f" · {row.publishedAt} {row.sourceTimezone}"
    if row.sourceVersionAt:
        note += f" · sourceVersionAt={row.sourceVersionAt}"
    if row.documentSha256:
        note += f" · documentSha256={row.documentSha256}"
    return Snapshot(
        release_id=event.id, metric=row.metric, kind=row.kind, provider=row.provider, value_pp=_percent(row.forecast),
        captured_at=captured, published_at=published, known_at=upper if verified else None, time_precision=precision,
        quality="verified_archive" if verified else "historical_unverified", source_url=url,
        raw_hash=sha256(raw.encode()).hexdigest(), source_record_id=row.sourceRecordId,
        evidence_note=f"{note} · fileSha256={file_hash}", raw_record=raw,
    )


def _forex_records(stream: TextIOWrapper) -> Iterator[tuple[int, dict, str]]:
    # Retain the actual CSV columns and bytes (including offset and quoted
    # newlines). The file hash separately covers the complete input and BOM.
    lines = []

    def capture():
        for line in stream:
            lines.append(line)
            yield line

    reader = csv.DictReader(capture(), strict=True)
    headers = reader.fieldnames or []
    if not {"DateTime", "Currency", "Event", "Forecast"} <= set(headers) or len(headers) != len(set(headers)):
        raise ValueError("invalid_headers")
    header = "".join(lines)
    lines.clear()
    for row in reader:
        yield reader.line_num, row, header + "".join(lines)
        lines.clear()


def _forex(row: dict, raw: str, releases: dict[str, Release], captured: datetime, file_hash: str) -> Snapshot | None:
    if row.get("Currency") != "USD" or row.get("Event") not in _FOREX_METRICS:
        return None
    if None in row or None in row.values():
        raise _Rejected("invalid_csv")
    instant = _instant(row["DateTime"])
    day = instant.astimezone(NEW_YORK).date()
    same_day = [event for event in releases.values() if event.status == "released" and event.released_at
                and event.released_at.astimezone(NEW_YORK).date() == day and event.released_at <= captured]
    if month := row.get("ReferenceMonth"):
        same_day = [event for event in same_day if event.reference_month == month]
    exact = [event for event in same_day if event.released_at == instant]
    candidates = exact or same_day
    if len(candidates) != 1:
        raise _Rejected("ambiguous_release" if candidates else "unmatched_release")
    if len(raw) > _MAX_RECORD:
        raise _Rejected("record_too_large")
    return Snapshot(
        release_id=candidates[0].id, metric=_FOREX_METRICS[row["Event"]], provider="forex_factory",
        value_pp=_percent(row["Forecast"]), captured_at=captured, quality="historical_unverified",
        source_url=_FOREX_URL, raw_hash=sha256(raw.encode()).hexdigest(), raw_record=raw,
        source_record_id=f"{row['DateTime']} {row['Event']}",
        evidence_note=f"Forecast · match={'instant' if exact else 'date'} · fileSha256={file_hash}",
    )


def coverage(events: list[Release], snapshots: list[Snapshot], now: datetime) -> dict:
    """Count months, not versions. Each provider/kind is a separate study."""
    issued = [r for r in events if r.status == "released" and r.time_precision == "instant"
              and r.released_at and r.released_at <= now]
    unconfirmed = [r.reference_month for r in events if r.status == "released"
                   and (r.time_precision != "instant" or r.released_at is None)]
    grouped = defaultdict(list)
    for item in snapshots:
        grouped[item.release_id, item.metric, item.provider, item.kind].append(item)
    providers = sorted({(item.provider, item.kind) for item in snapshots})
    metrics = {}
    for metric in METRICS:
        missing, sources = Counter(), Counter()
        actual = set()
        for event in issued:
            value = next((v for v in event.values if v.metric == metric and v.value_kind == "initial"), None)
            if value and value.value_pp is not None and value.known_at and value.known_at <= now:
                actual.add(event.id)
                sources[value.source] += 1
            else:
                missing[(value and value.missing_reason) or "missing_initial"] += 1
        studies = []
        for provider, kind in providers:
            reasons = Counter()
            qualities = defaultdict(Counter)
            comparable = held = 0
            for event in issued:
                versions = grouped[event.id, metric, provider, kind]
                selected, reason = select_snapshot(versions, released_at=event.released_at, metric=metric,
                                                   provider=provider, kind=kind, mode="strict_archive")
                operated, _ = select_snapshot(versions, released_at=event.released_at, metric=metric,
                                              provider=provider, kind=kind, mode="as_operated")
                held += int(operated is not None)
                if not selected:
                    reasons[reason or "missing_expectation"] += 1
                elif event.id in actual:
                    comparable += 1
                for snapshot in versions:
                    bucket = qualities[snapshot.quality]
                    bucket["eligible" if selected and snapshot.id == selected.id else "excluded"] += 1
            studies.append({
                "provider": provider, "kind": kind, "nStrict": len(issued) - reasons.total(),
                "nComparable": comparable, "nHeldBeforeRelease": held, "excludedReasons": dict(reasons),
                "versionsByQuality": {q: {"eligible": counts["eligible"], "excluded": counts["excluded"]}
                                      for q, counts in qualities.items()},
            })
        metrics[metric] = {
            "nActual": len(actual), "actualBySource": dict(sources), "missingActualReasons": dict(missing),
            "expectations": studies,
        }
    return {"nReleased": len(issued), "unconfirmedTimes": unconfirmed,
            "notPublished": [r.reference_month for r in events if r.status == "not_published"], "metrics": metrics}


def _archive(store: ResearchStore | None) -> tuple[dict[str, Release], dict[str, Snapshot]]:
    if store is None:
        return {}, {}
    if store.read_only:
        with store.connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='macro_release'").fetchone():
                return {}, {}
    events = {event.reference_month: event for event in store.cpi_releases()}
    snapshots = {s.id: s for r in events.values() for s in store.cpi_snapshots(r.id)}
    return events, snapshots


def import_file(store: ResearchStore | None, provider: str, path: Path, *, apply: bool = False,
                clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> dict:
    if provider not in {"forex_factory", "manual", "manual_verified"}:
        raise ValueError("unknown_provider")
    if apply and (store is None or store.read_only):
        raise ValueError("writable_archive_required")
    with path.open("rb") as stream:
        body = stream.read(_MAX_BYTES + 1)
    if len(body) > _MAX_BYTES:
        raise ValueError("file_too_large")
    captured = clock()
    file_hash = sha256(body).hexdigest()
    events, stored = _archive(store)
    pending = {}
    report = {"fileSha256": file_hash, "applied": apply, "accepted": 0, "rejected": 0, "ambiguous": 0,
              "missingForecast": 0, "duplicates": 0, "ignored": 0, "quarantine": []}
    rows = TextIOWrapper(BytesIO(body), encoding="utf-8-sig", newline="")
    records = _forex_records(rows) if provider == "forex_factory" else (
        (index, None, line) for index, line in enumerate(rows, 1)
    )
    for index, row, raw in records:
        try:
            if row is not None:
                item = _forex(row, raw, events, captured, file_hash)
            else:
                if len(raw) > _MAX_RECORD:
                    raise _Rejected("record_too_large")
                item = _manual(raw.strip(), events, provider == "manual_verified", captured, file_hash)
        except (ValueError, OverflowError, ZoneInfoNotFoundError, RecursionError) as exc:
            reason = str(exc) if isinstance(exc, _Rejected) else "invalid_record"
            report["ambiguous" if reason == "ambiguous_release" else "rejected"] += 1
            report["quarantine"].append({"line": index, "reason": reason})
            continue
        if item is None:
            report["ignored"] += 1
        elif item.id in stored or item.id in pending:
            report["duplicates"] += 1
        else:
            pending[item.id] = item
            report["missingForecast"] += int(item.value_pp is None)
    if apply:
        for item in pending.values():
            if not store.save_cpi_snapshot(item):
                report["duplicates"] += 1
                continue
            report["accepted"] += 1
    else:
        report["accepted"] = len(pending)
    report["coverage"] = coverage(list(events.values()), [*stored.values(), *pending.values()], captured)
    return report


def main(argv: list[str] | None = None) -> None:
    from .research import research_database_path

    parser = argparse.ArgumentParser(
        description="离线导入已获授权的 CPI 预期快照，或只读检查已归档覆盖率。",
        epilog=("请先同步目标月份。forex_factory 读取带时区的原始 CSV。manual 读取未核验 JSONL。"
                "manual_verified 仅用于人工核实过的公告前调查或模型版本。隔离清单按原文件行号标记。"),
    )
    parser.add_argument("--provider", choices=["forex_factory", "manual", "manual_verified"])
    parser.add_argument("--file", type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--apply", action="store_true", help="写入本地归档")
    action.add_argument("--dry-run", action="store_true", help="只读校验，预览合并后的覆盖率")
    action.add_argument("--report", action="store_true", help="只读查看归档覆盖率")
    args = parser.parse_args(argv)
    if args.report and (args.provider or args.file):
        parser.error("--report 不接受导入参数")
    if not args.report and not (args.provider and args.file):
        parser.error("请提供 --provider 和 --file")
    path = research_database_path()
    store = ResearchStore(path, read_only=not args.apply) if args.apply or path.is_file() else None
    try:
        if args.report:
            events, snapshots = _archive(store)
            result = coverage(list(events.values()), list(snapshots.values()), datetime.now(UTC))
        else:
            result = import_file(store, args.provider, args.file, apply=args.apply)
    except (OSError, ValueError, csv.Error, sqlite3.Error):
        parser.error("无法读取输入、解析文件或访问归档，请检查 UTF-8、列名及 64 MiB 大小限制。")
    finally:
        if store:
            store.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
