"""Attach an already downloaded prior Apple statement for local cash-flow comparisons."""

from argparse import ArgumentParser
from contextlib import closing
from datetime import UTC, datetime, timedelta
import json
from os import getenv
from pathlib import Path
import sqlite3

from .research_apple_cash import AppleCash, reconcile
from .research_public import PublicBatch, PublicSnapshot, apple_report, latest_quarter


def attach(path: Path, body: bytes, now: datetime) -> AppleCash:
    if not path.is_file():
        raise ValueError("missing_archive")
    sql = "SELECT data FROM public_research_feed WHERE source_key='apple_ir' AND state='ok'"
    uri = path.resolve().as_uri()
    with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as db:
        row = db.execute(sql).fetchone()
    if not row or not row[0]:
        raise ValueError("missing_apple")
    original = PublicBatch.model_validate_json(row[0])
    end = max(f.date for f in original.facts)
    # A point in the middle of the current fiscal quarter selects the preceding one.
    previous = apple_report(body, latest_quarter(end - timedelta(days=40)), now.date())
    delta = reconcile(original.facts, previous.facts, now.date())
    if delta is None:
        raise ValueError("unverified_cash")
    if original.appleBase:
        if original.appleBase.facts != previous.facts:
            raise ValueError("existing_different_base")
        return delta
    data = json.loads(row[0])
    data["appleBase"] = PublicSnapshot(fetchedAt=now, facts=previous.facts).model_dump(mode="json")
    data["appleBaseImported"] = True
    with closing(sqlite3.connect(uri + "?mode=rw", uri=True)) as db, db:
        if db.execute("""
            UPDATE public_research_feed SET data=?
            WHERE source_key='apple_ir' AND state='ok' AND data=?
        """, (json.dumps(data, ensure_ascii=False, separators=(",", ":")), row[0])).rowcount != 1:
            raise ValueError("archive_changed")
    return delta


def main():
    parser = ArgumentParser(description="仅导入苹果上一财季官方合并财报 PDF 以本地核对现金流，无网络请求。")
    parser.add_argument("pdf", type=Path)
    args = parser.parse_args()
    path = Path(getenv("RICHMAN_PUBLIC_RESEARCH_DB") or "~/.cache/richman/research-public.sqlite3").expanduser()
    try:
        if not args.pdf.is_file() or args.pdf.stat().st_size > 4194304:
            raise ValueError("invalid_pdf")
        delta = attach(path, args.pdf.read_bytes(), datetime.now(UTC))
    except (ValueError, OSError, sqlite3.Error, OverflowError, RecursionError):
        parser.exit(1, "导入未完成。请检查公开库、苹果最新公告和相邻季度原始 PDF，或核对已有基期。\n")
    print(f"已核对 {delta.current.previousEnd} 至 {delta.current.end} 两份公告，仅用于本机推算。")


if __name__ == "__main__":
    main()
