"""Validate and import one locally saved prior issuer report without downloading it again."""

from argparse import ArgumentParser
from datetime import UTC, date, datetime
from hashlib import sha256
from os import getenv
from pathlib import Path
import sqlite3
from typing import get_args

from pydantic import BaseModel, ConfigDict

from .research_micron import parse_tables
from .research_public import PublicBatch, micron_facts, quarter_key
from .research_quarters import ISSUERS, Issuer, comparison, quarter_document, quarter_series
from .research_store import ResearchStore


class MicronExtract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    url: str
    tables: tuple[list[list[str]], list[list[str]]]


def attach(path: Path, instrument: Issuer, period: date, body: bytes, now: datetime, *, micron_extract=False):
    if not path.is_file() or instrument not in get_args(Issuer):
        raise ValueError("missing_archive")
    reader = ResearchStore(path, read_only=True)
    series = quarter_series(reader, instrument, now)
    if period not in {g.period for g in series.gaps}:
        raise ValueError("not_a_gap")
    source = ISSUERS[instrument]
    url, quarter, parse = quarter_document(source, period)
    if micron_extract:
        if source != "micron_ir" or len(body) > 65536:
            raise ValueError("unsupported_extract")
        extract = MicronExtract.model_validate_json(body)
        if extract.url != url:
            raise ValueError("wrong_release")
        published, periods = parse_tables(extract.tables, url, now.date())
        batch = PublicBatch(facts=micron_facts(url, published, periods), fingerprint=sha256(body).hexdigest(),
                            historicalExtract=True)
    else:
        batch = parse(body, quarter, now.date())
    batch.historicalImport = True
    verified = comparison(instrument, period, batch.facts, now)
    if verified is None:
        raise ValueError("invalid_comparison")
    verified.imported = True
    verified.extracted = micron_extract
    stamp = now.isoformat()
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if quarter_series(reader, instrument, now).anchor != series.anchor:
                raise ValueError("archive_changed")
            if db.execute("""
                INSERT INTO public_research_feed(source_key,attempted,next_attempt,state,fetched,data)
                VALUES (?,?,?,'ok',?,?) ON CONFLICT(source_key) DO UPDATE SET
                    state='ok',attempted=excluded.attempted,fetched=excluded.fetched,data=excluded.data
                WHERE public_research_feed.state='unavailable' AND public_research_feed.data IS NULL
            """, (quarter_key(source, period), stamp, stamp, stamp, batch.model_dump_json())).rowcount != 1:
                raise ValueError("archive_changed")
    finally:
        db.close()
    return verified


def main():
    parser = ArgumentParser(description="向本机公开库补入已保存的历史公告。不会下载或调用模型。")
    parser.add_argument("instrument", choices=get_args(Issuer))
    parser.add_argument("period", type=date.fromisoformat, help="缺期表中列出的公告定位日期")
    parser.add_argument("document", type=Path)
    parser.add_argument("--micron-extract", action="store_true", help="仅美光，导入本地提取的公告原表 JSON")
    args = parser.parse_args()
    path = Path(getenv("RICHMAN_PUBLIC_RESEARCH_DB") or "~/.cache/richman/research-public.sqlite3").expanduser()
    try:
        if not args.document.is_file() or args.document.stat().st_size > 4 * 1024 * 1024:
            raise ValueError("document_size")
        row = attach(path, args.instrument, args.period, args.document.read_bytes(), datetime.now(UTC),
                     micron_extract=args.micron_extract)
    except (ValueError, OSError, sqlite3.Error, OverflowError, RecursionError):
        parser.exit(1, "无法导入。请检查公开库中的缺期以及相应的发行人原始公告。\n")
    print(f"已补入 {args.instrument} 实际季末 {row.current.end} 与对照季 {row.prior.end}。")


if __name__ == "__main__":
    main()
