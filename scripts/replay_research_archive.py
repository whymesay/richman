"""Replay selected public reports, in order, using the real planner in a new private archive."""

import argparse
import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import sys
from time import monotonic
from types import SimpleNamespace

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.research_autonomy import active_backoff, scan
from backend.research_model import LocalResearchModel, service_id
from backend.research_store import ResearchStore
from backend.research_tasks import ResearchTaskManager
from backend.vendor_config import demo_data_enabled
from scripts.check_research_archive import audit


class ReplayDeferred(ValueError):
    """The same model already has an unexpired hold in the source archive."""


def service_wait(store, model, clock):
    """Convert a replay clock's remaining wait into a usable wall-clock retry time."""
    with store.connect() as db:
        if store.read_only and not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_agent_backoff'"
        ).fetchone():
            return None
        blocked = active_backoff(db, model, clock)
    if not blocked:
        return None
    until, reason, service = blocked
    phase = "challenge" if service == service_id(model, reviewer=True) else "analysis"
    remaining = datetime.fromisoformat(until) - clock
    return remaining, {"reason": reason, "phase": phase, "retryAtUtc": (datetime.now(UTC) + remaining).isoformat()}


def select_reports(source, ids):
    if not source.read_only or not ids:
        raise ValueError("read_only_archive_required")
    previous = None
    reports = []
    for identifier in ids:
        report = source.report(identifier)
        if not report or report.id != identifier or not report.marks or not report.evidence:
            raise ValueError("missing_report")
        if (previous and report.createdAt <= previous) or report.createdAt > datetime.now(UTC):
            raise ValueError("report_order")
        if any(row.source == "demo" or any(stamp and stamp > report.createdAt
                                           for stamp in (row.observedAt, row.publishedAt))
               for row in report.evidence) or any(mark.source == "demo" for mark in report.marks):
            raise ValueError("ineligible_input")
        previous = report.createdAt
        reports.append(report)
    return reports


def import_report(source, store, report, prior):
    """Copy only a single report and its public data, never jobs, keys, portfolios, or notifications."""
    if not source.read_only or store.read_only or source.path == store.path:
        raise ValueError("separate_archive_required")
    snapshots = source.snapshots(report.id)
    batch = source.source_batch(report.id)
    run = store.claim(report.period, report.createdAt, None, None)
    prepared = report.model_copy(update={
        "id": run.id, "previousId": prior, "taskId": None, "theses": [], "focus": [],
        "signals": [signal for signal in report.signals if signal.kind != "thesis"],
    })
    store.finish(run, report.createdAt, report=prepared, snapshots=snapshots, batch=batch)
    return prepared


def status(store):
    with store.connect() as db:
        cursor = db.execute("SELECT last_report FROM research_agent_control WHERE id=1").fetchone()
        pending = db.execute("SELECT count(*) FROM research_agent_pending").fetchone()[0]
        grouped = Counter(dict(db.execute("SELECT status,count(*) FROM research_agent_task GROUP BY status")))
    return cursor[0] if cursor else None, pending, grouped


async def run_report(store, report, model, concurrency, *, timeout=3600):
    started = monotonic()

    def clock():
        return report.createdAt + timedelta(seconds=monotonic() - started)

    # No network data clients, live news crawler, user tasks or notifications.
    # The isolated worker sees only this and earlier reports.
    engine = SimpleNamespace(store=store, automatic=True, local_model=model, acp_agent_model=None,
                             news_archive=SimpleNamespace(enabled=True), on_research_update=None)
    manager = ResearchTaskManager(lambda: engine, lambda: None, store, max_concurrency=concurrency, clock=clock)
    interrupted = None
    deadline = asyncio.timeout(timeout)
    try:
        async with deadline:
            await manager.start()
            while True:
                cursor, pending, grouped = status(store)
                if cursor == report.id and not pending and not (grouped["queued"] or grouped["running"]):
                    break
                if not grouped["running"] and (wait := service_wait(store, model, clock())):
                    if wait[0].total_seconds() >= timeout - (monotonic() - started):
                        interrupted = wait[1]
                        break
                await asyncio.sleep(0.5)
    except TimeoutError:
        if not deadline.expired():
            raise
        interrupted = {"reason": "replay_timeout"}
    finally:
        await manager.close()
    if interrupted:
        _, pending, grouped = status(store)
        return {**interrupted, "pending": pending, "queued": grouped["queued"], "running": grouped["running"]}
    # Re-read persisted cursors after the worker has released all leases.
    if scan(engine, clock(), concurrency, demo=False) or status(store) != (cursor, pending, grouped):
        raise ValueError("duplicate_dispatch")


async def replay(source, reports, output, model, concurrency):
    if wait := service_wait(source, model, datetime.now(UTC)):
        raise ReplayDeferred(f"指定模型正在等待服务恢复，最早可在 {wait[1]['retryAtUtc']} 后重试")
    output.mkdir(mode=0o700, exist_ok=False)
    path = output / "queue.sqlite3"
    path.touch(mode=0o600, exist_ok=False)
    store = ResearchStore(path)
    translated = {}
    interrupted = None
    try:
        for index, original in enumerate(reports, start=1):
            report = import_report(source, store, original, translated.get(original.previousId))
            translated[original.id] = report.id
            print(json.dumps({"step": index, "sourceReportId": original.id, "reportId": report.id,
                              "asOf": report.createdAt.isoformat()}), flush=True)
            interrupted = await run_report(store, report, model, concurrency)
            print(json.dumps({"step": index, "cumulativeTasks": dict(status(store)[2])}), flush=True)
            if interrupted:
                break
        with store.connect() as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute(
                    "PRAGMA foreign_key_check").fetchone():
                raise ValueError("archive_integrity")
    finally:
        store.close()
    check = ResearchStore(path, read_only=True)
    try:
        results = [{"sourceReportId": key, **audit(check, replay_id)} for key, replay_id in translated.items()]
        if interrupted:
            results[-1]["issues"]["replay_incomplete"] = 1
            results[-1]["interruption"] = {**interrupted, "remainingReports": len(reports) - len(results)}
        return results
    finally:
        check.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="按时间顺序在全新目录回放公开资料，会调用真实模型并可能产生费用。")
    parser.add_argument("--database", required=True, type=Path, help="只读源数据库")
    parser.add_argument("--report-id", action="append", required=True, help="按创建时间由早到晚重复指定")
    parser.add_argument("--output", type=Path, required=True, help="尚不存在的独立目录")
    parser.add_argument("--url", required=True, help="显式指定兼容模型地址。密钥仅从 RICHMAN_EVAL_API_KEY 读取")
    parser.add_argument("--model", required=True)
    parser.add_argument("--review-model")
    parser.add_argument("--concurrency", type=int, choices=range(1, 5), default=2)
    args = parser.parse_args(argv)
    if demo_data_enabled() or not args.database.is_file() or args.output.exists():
        parser.error("请设置 RICHMAN_DATA_MODE=live，指定现有源数据库与一个全新的输出目录")
    model, error = LocalResearchModel.from_settings(
        config={"RICHMAN_LOCAL_MODEL_URL": args.url, "RICHMAN_LOCAL_MODEL": args.model,
                "RICHMAN_LOCAL_REVIEW_MODEL": args.review_model or ""},
        api_key=os.environ.get("RICHMAN_EVAL_API_KEY", ""),
    )
    if not model:
        parser.error(f"模型配置无效（{error}）")
    source = ResearchStore(args.database, read_only=True)
    try:
        reports = select_reports(source, args.report_id)
        results = asyncio.run(replay(source, reports, args.output, model, args.concurrency))
    except ReplayDeferred as exc:
        parser.error(str(exc))
    except (ValueError, OSError, TimeoutError, sqlite3.Error) as exc:
        parser.error(f"无法完成回放（{type(exc).__name__}）。请核对报告时间顺序、真实数据、归档及服务状态")
    finally:
        source.close()
    payload = json.dumps(results, ensure_ascii=False, indent=2)
    audit_path = args.output / "audit.json"
    audit_path.touch(mode=0o600, exist_ok=False)
    audit_path.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return int(not any(row["topics"] for row in results) or any(row["issues"] for row in results))


if __name__ == "__main__":
    sys.exit(main())
