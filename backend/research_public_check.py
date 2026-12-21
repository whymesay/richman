"""Offline health check. No downloads, no CLI execution, no change to the archive."""

import argparse
import asyncio
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sqlite3
import sys

from .credentials import CredentialStore
from .integrations import Integrations
from .research import research_database_path
from .research_claude import ClaudeConfig, ClaudeError, _micros, budget, cached_result, read_saved
from .research_metering import data_meter_ok, model_meter_ok
from .research_public import FeedBatch
from .research_public_packets import BUNDLES, TOPICS, bundle_version, projection_version, public_packet
from .research_quarters import quarter_series
from .research_store import ResearchStore


async def _verify_server(path, expected):
    from mcp import ClientSession, StdioServerParameters, stdio_client

    params = StdioServerParameters(
        command=sys.executable, args=["-m", "backend.research_public_mcp"],
        cwd=Path(__file__).resolve().parents[1],
        env={"RICHMAN_DATA_MODE": "live", "RICHMAN_MCP_LOCAL_DATA": "1",
             "RICHMAN_PUBLIC_RESEARCH_DB": str(path.resolve())},
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        tools = (await client.list_tools()).tools
        if len(tools) != 1 or tools[0].name != "public_snapshot":
            return {"status": "unexpected_tools"}
        flags = tools[0].annotations
        if not flags or flags.read_only_hint is not True or flags.open_world_hint is not False:
            return {"status": "unexpected_permissions"}
        return await _compare_snapshots(client, expected)


async def _compare_snapshots(client, expected):
    async def read(topic, **options):
        reply = await client.call_tool("public_snapshot", {"topic": topic, **options})
        if reply.is_error or not isinstance(reply.structured_content, dict):
            raise ValueError("invalid_reply")
        return reply.structured_content

    versions = {}
    count = 0
    for topic, (state, packet) in expected.items():
        snapshot = await read(topic)
        if packet is None:
            if snapshot != {"status": state}:
                return {"status": "availability_mismatch", "topic": topic}
            versions[topic] = None
            continue
        prompt = packet.prompt()
        versions[topic] = version = projection_version(prompt)
        rows = packet.public_rows()
        meta = {"topic": topic, "version": version, "count": len(rows), "lastSync": state}
        if snapshot != {**meta, "status": "archived", "evidence": json.loads(prompt)}:
            return {"status": "snapshot_mismatch", "topic": topic}
        # Exercise every citation, including the end of grouped statements.
        for index in range(0, len(rows), 16):
            page = rows[index:index + 16]
            selected = await read(topic, view="select", version=version, refs=[row["ref"] for row in page])
            if selected != {**meta, "status": "selected", "subject": packet.subject, "facts": page}:
                return {"status": "citation_mismatch", "topic": topic}
        count += len(rows)
    for name, topics in BUNDLES.items():
        version = bundle_version(name, versions)
        manifest = {topic: versions[topic] for topic in topics}
        issues = {topic: expected[topic][0] for topic in topics if expected[topic][0] != "ok"}
        meta = {"topic": name, "version": version, "count": sum(bool(v) for v in manifest.values())}
        if issues:
            meta["issues"] = issues
        if (await read(name, view="index") != {**meta, "status": "index", "versions": manifest}
                or await read(name, view="check", version=version) != {**meta, "status": "unchanged"}):
            return {"status": "bundle_mismatch", "topic": name}
    return {"status": "ok", "available": sum(bool(v) for v in versions.values()),
            "topics": len(versions), "citations": count, "bundles": len(BUNDLES)}


async def verify_server(path, expected):
    try:
        async with asyncio.timeout(30):
            return await _verify_server(path, expected)
    except Exception:
        # Protocol diagnostics can contain local paths or full tool contents.
        return {"status": "unavailable"}


def check(path: Path, config: ClaudeConfig, now: datetime, *, verify_mcp: bool = False) -> dict:
    if not path.is_file():
        return {"status": "missing_archive"}
    store = ResearchStore(path, read_only=True)
    now = now.astimezone(UTC)
    try:
        with store.connect() as db:
            db.execute("BEGIN")
            tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"public_research_feed", "claude_research_call"} <= tables:
                return {"status": "missing_tables"}
            version, = db.execute("PRAGMA data_version").fetchone()
            if not data_meter_ok(db) or not model_meter_ok(db):
                return {"status": "invalid_usage"}
            limits = budget(db, config, now)
            if not limits.ledgerValid:
                return {"status": "invalid_usage"}
            batch = FeedBatch(store, db, now)
            usage = batch.usage("treasury")
            invalid = valid = 0
            routing = {"matched": 0, "different": 0, "unverified": 0, "direct": 0}
            for row in db.execute("""
                SELECT id,started,packet,result,reserved_micros,actual_micros,cache_key
                FROM claude_research_call WHERE state='ok'
            """):
                try:
                    saved, result, request = read_saved(row[:4])
                    if (_micros({"total_cost_usd": result.estimatedUsd}) != row[5]
                            or (request and round((request.callLimitUsd or 0) * 1e6) != row[4])):
                        return {"status": "invalid_usage"}
                except ClaudeError:
                    invalid += 1
                else:
                    valid += 1
                    if request:
                        profile, model = request.profile, request.configuredModel
                    elif config.configured and config.cache_key(saved) == row[6]:
                        profile, model = config.profile, config.model
                    else:
                        routing["unverified"] += 1
                        continue
                    if profile == "direct":
                        routing["direct"] += 1
                    else:
                        routing["matched" if model == result.model else "different"] += 1
            topics = {}
            expected = {}
            histories = {}
            for symbol in ("AAPL", "MSFT", "NVDA", "MU"):
                series = quarter_series(store, "XNAS:" + symbol, now, batch=batch)
                cash_periods = sum(row.cash is not None for row in series.rows)
                histories[symbol] = {
                    "incomePairs": len(series.rows), "cashPairs": cash_periods,
                    "continuousIncome": series.continuous,
                    "continuousCash": series.continuous and cash_periods == 4,
                    "localImports": sum(row.imported is True for row in series.rows),
                    "unknownOrigins": sum(row.imported is None for row in series.rows),
                    "missing": [row.period.isoformat() for row in series.gaps],
                }
            for topic in TOPICS:
                state, packet = public_packet(store, topic, now, batch)
                expected[topic] = (state, packet)
                entry = topics[topic] = {"status": state, "eligible": packet is not None}
                if not packet:
                    continue
                entry.update(asOf=max(f.date for f in packet.facts).isoformat(), facts=len(packet.facts),
                             promptBytes=len(packet.prompt().encode()))
                try:
                    cached = cached_result(db, config.cache_key(packet), packet)
                except ClaudeError:
                    entry.update(status="invalid_archive", eligible=False)
                else:
                    entry.update(reusable=cached is not None)
            db.commit()
            mcp = asyncio.run(verify_server(path, expected)) if verify_mcp else None
            if db.execute("PRAGMA data_version").fetchone()[0] != version:
                return {"status": "archive_changed"}
        configured = limits.configured and limits.enabled and limits.installed
        status = "invalid_archive" if invalid else "ok"
        if mcp and mcp["status"] != "ok":
            status = "invalid_mcp"
        return {
            "status": status,
            **({"mcp": mcp} if mcp else {}),
            "dayUtc": now.date().isoformat(),
            "profile": config.profile, "configuredModel": config.model if limits.configured else None,
            "cliFound": limits.installed, "configured": configured,
            "daily": {"requests": usage.requestsToday, "pendingRequests": usage.pendingRequests, "requestLimit": usage.dailyLimit,
                      "responseBytes": usage.bodyBytesToday, "calls": limits.callsToday,
                      "reservedUsd": limits.reservedUsd, "estimatedUsd": limits.estimatedTodayUsd,
                      "unpriced": limits.unpricedToday, "limitUsd": limits.dailyLimitUsd},
            "month": {"requests": usage.requestsThisMonth, "pendingRequests": usage.pendingThisMonth,
                      "requestLimit": usage.monthlyLimit, "reservedUsd": limits.month.reservedUsd, "limitUsd": limits.month.limitUsd},
            "reports": {"verified": valid, "invalid": invalid},
            "routing": routing,
            "quarters": histories,
            "topics": topics,
        }
    except (OSError, sqlite3.Error, ValueError, RecursionError):
        return {"status": "unreadable_archive"}
    finally:
        store.close()


def configured_claude_config(path: Path | None = None) -> ClaudeConfig:
    """Load the Claude feature configuration saved in System Settings."""
    credentials = CredentialStore(path or research_database_path())
    integrations = Integrations(credentials, automatic=False)
    return ClaudeConfig.from_settings(integrations.values)


def main() -> int:
    parser = argparse.ArgumentParser(description="只读检查公开研判缓存、证据引用与用量。无网络请求。")
    parser.add_argument("--verify-mcp", action="store_true", help="启动本地只读公开 MCP，核对全部主题、引用与分组版本")
    parser.add_argument("--require", choices=sorted(TOPICS), nargs="+", default=[], help="指定必须具备合格证据的主题")
    parser.add_argument("--require-quarters", choices=("AAPL", "MSFT", "NVDA", "MU"), nargs="+", default=[],
                        help="要求指定公司的利润与现金流均有连续四季及上年对照")
    args = parser.parse_args()
    path = Path(os.getenv("RICHMAN_PUBLIC_RESEARCH_DB") or Path.home() / ".cache/richman/research-public.sqlite3").expanduser()
    report = check(path, configured_claude_config(), datetime.now(UTC), verify_mcp=args.verify_mcp)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if report["status"] != "ok":
        return 1
    if any(not report["topics"][topic]["eligible"] for topic in args.require):
        return 2
    if any(not report["quarters"][symbol]["continuousCash"] for symbol in args.require_quarters):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
