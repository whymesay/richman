"""Add missing curve tenors from the *same* previously fetched Treasury document."""

from argparse import ArgumentParser
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
import json
from os import getenv
from pathlib import Path
import sqlite3
from xml.etree.ElementTree import ParseError

from .market import NEW_YORK
from .research_public import PublicBatch, checked_history, treasury_curve


def attach(path: Path, body: bytes) -> int:
    """Fill only the missing cells. Leave facts, timestamps and quota ledgers untouched."""
    uri = path.resolve().as_uri()
    query = "SELECT fetched, data FROM public_research_feed WHERE source_key='treasury' AND state='ok'"
    with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as db:
        row = db.execute(query).fetchone()
    if not row or not all(row):
        raise ValueError("no_curve")
    stamp, raw = row
    original = PublicBatch.model_validate_json(raw)
    if sha256(body).hexdigest() != original.fingerprint:
        raise ValueError("different_document")
    fetched = datetime.fromisoformat(stamp)
    if fetched.tzinfo is None:
        raise ValueError("invalid_timestamp")
    cutoff = fetched.astimezone(NEW_YORK).date() - timedelta(days=1)
    parsed = treasury_curve(body, cutoff)
    if not original.rates or not parsed.rates or not checked_history(original, cutoff):
        raise ValueError("invalid_history")
    # In January the archive may contain a suffix of the previous year's feed.
    # The supplied document can backfill only its own year.
    current = [r for r in original.rates if r.sessionDate.year == cutoff.year]
    if ([r.sessionDate for r in current] != [r.sessionDate for r in parsed.rates]
            or [f for f in original.facts if not f.start] != [f for f in parsed.facts if not f.start]):
        raise ValueError("different_cutoff")
    values = {r.sessionDate: r for r in parsed.rates}
    data = json.loads(raw)
    added = 0
    for day, stored in zip(original.rates, data["rates"], strict=True):
        actual = values.get(day.sessionDate)
        if actual is None:
            continue
        for key, value in actual.model_dump(mode="json").items():
            if stored.get(key) is None and key in ("threeMonthPct", "fiveYearPct", "thirtyYearPct"):
                stored[key] = value
                added += 1
            elif stored.get(key) != value:
                raise ValueError("observation_conflict")
    if not added:
        return 0
    if not checked_history(PublicBatch.model_validate(data), cutoff):
        raise ValueError("invalid_history")
    with closing(sqlite3.connect(uri + "?mode=rw", uri=True)) as db, db:
        if db.execute("""
            UPDATE public_research_feed SET data=?
            WHERE source_key='treasury' AND state='ok' AND fetched=? AND data=?
        """, (json.dumps(data, ensure_ascii=False, separators=(",", ":")), stamp, raw)).rowcount != 1:
            raise ValueError("archive_changed")
    return added


def main():
    parser = ArgumentParser(description="用原下载文件补齐旧版美国国债期限历史，不联网。")
    parser.add_argument("xml", type=Path)
    args = parser.parse_args()
    path = Path(getenv("RICHMAN_PUBLIC_RESEARCH_DB") or "~/.cache/richman/research-public.sqlite3").expanduser()
    try:
        if not args.xml.is_file() or args.xml.stat().st_size > 4194304:
            raise ValueError("invalid_file")
        added = attach(path, args.xml.read_bytes())
    except (ValueError, OSError, ParseError, sqlite3.Error, ArithmeticError, RecursionError):
        parser.exit(1, "无法核对公开库和原始 XML，未补录。请核查文件版本或等待下次正常同步。\n")
    print(f"已核对原始 XML，补录 {added} 项历史收益率。")


if __name__ == "__main__":
    main()
