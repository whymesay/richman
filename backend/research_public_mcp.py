"""Standalone MCP surface for approved public snapshots. No ledger or general archive tools."""

from datetime import UTC, datetime
from itertools import groupby
import json
import re
from os import getenv
from pathlib import Path
from sqlite3 import Error
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from .research_public import FeedBatch
from .research_public_packets import BUNDLES, TOPICS, Bundle, Topic, bundle_version, projection_version, public_packet
from .research_store import ResearchStore


server = MCPServer("Richman Public", instructions=(
    "仅有本地缓存的公开历史指标，无个人资料。以观测日和口径为准。引用时写明主题和 E 编号。"
    "不得将同期变化解释为因果，也不得将持仓解释为净买入。"
))
readonly = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


View = Literal["full", "check", "index", "select"]
Version = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
Ref = Annotated[str, Field(pattern="^E[1-9][0-9]?$")]


def _bundle(store: ResearchStore, bundle: Bundle, now: datetime, view: View, version: str | None) -> dict:
    versions = {}
    issues = {}
    with store.connect() as db:
        db.execute("BEGIN")
        batch = FeedBatch(store, db, now)
        for topic in BUNDLES[bundle]:
            state, packet = public_packet(store, topic, now, batch)
            versions[topic] = projection_version(packet.prompt()) if packet else None
            if state != "ok":
                issues[topic] = state
    digest = bundle_version(bundle, versions)
    result = {"topic": bundle, "version": digest, "count": sum(bool(v) for v in versions.values())}
    if issues:
        result["issues"] = issues
    if view == "index":
        return {**result, "status": "index", "versions": versions}
    status = "changed" if version and version != digest else "unchanged" if version else "version"
    return {**result, "status": status}


def _index(rows: list[dict]) -> list[dict]:
    intervals = []
    keys = ("source", "date", "start", "filed", "basis")
    for _, group in groupby(rows, key=lambda row: tuple(row.get(k) for k in keys)):
        block = list(group)
        shared = {k: block[0][k] for k in keys if k in block[0]}
        intervals.append({**shared, "labels": {row["ref"]: row["label"] for row in block}})
    return intervals


def _snapshot(store: ResearchStore, topic: Topic, now: datetime,
              view: View = "full", version: str | None = None, refs: list[str] | None = None) -> dict[str, Any]:
    state, packet = public_packet(store, topic, now)
    if not packet:
        return {"status": state}
    prompt = packet.prompt()
    # Hash only the public projection. Even a changed URL or a new local
    # receipt must not be detectable by an external client of this tool.
    digest = projection_version(prompt)
    meta = {"lastSync": state, "topic": topic, "version": digest, "count": len(packet.facts)}
    if version is not None and version != digest:
        return {**meta, "status": "changed"}
    if view == "check":
        return {**meta, "status": "unchanged" if version else "version"}
    if view == "index":
        return {**meta, "status": "index", "intervals": _index(packet.public_rows())}
    if view == "select":
        if not refs or not version:
            return {"status": "invalid_refs"}
        chosen = [row for row in packet.public_rows() if row["ref"] in refs]
        if len(chosen) != len(refs):
            return {"status": "invalid_refs"}
        return {**meta, "status": "selected", "subject": packet.subject, "facts": chosen}
    return {**meta, "status": "archived", "evidence": json.loads(prompt)}


@server.tool(annotations=readonly)
def public_snapshot(topic: Topic | Bundle, view: View = "full", version: Version | None = None,
                    refs: Annotated[list[Ref], Field(min_length=1, max_length=16)] | None = None) -> dict[str, Any]:
    """查本机公开指标。单主题默认 full。复查用 check 加上次 version。批量用 macro、capital、earnings 或 all，只支持 check 和 index（各主题版本），留意 issues。单主题先 index 查编号，再 select 带同一 version 和 refs（最多 16 个）。changed 须重取目录。股票加 .cash 或 .balance 查现金流或资产负债。"""
    if getenv("RICHMAN_MCP_LOCAL_DATA") != "1" or getenv("RICHMAN_DATA_MODE") != "live":
        return {"status": "restricted"}
    if not isinstance(topic, str) or topic not in TOPICS and topic not in BUNDLES:
        return {"status": "unsupported"}
    if topic in BUNDLES and (view not in ("check", "index") or refs is not None):
        return {"status": "invalid_request"}
    if view not in ("full", "check", "index", "select") or (version is not None and
            (not isinstance(version, str) or not re.fullmatch("[0-9a-f]{64}", version))):
        return {"status": "invalid_request"}
    if view == "select":
        if (not version or not isinstance(refs, list) or not 1 <= len(refs) <= 16 or
                any(not isinstance(ref, str) or not re.fullmatch("E[1-9][0-9]?", ref) for ref in refs)
                or len(set(refs)) != len(refs)):
            return {"status": "invalid_refs"}
    elif refs is not None:
        return {"status": "invalid_request"}
    # Intentionally ignore RICHMAN_RESEARCH_DB, including personal archives.
    path = Path(getenv("RICHMAN_PUBLIC_RESEARCH_DB") or Path.home() / ".cache/richman/research-public.sqlite3").expanduser()
    if not path.is_file():
        return {"status": "empty"}
    store = ResearchStore(path, read_only=True)
    try:
        # A single commit may affect many topics. Check the entire read and
        # discard all results if the archive changed while projecting them.
        with store.connect() as db:
            for _ in range(2):
                revision = db.execute("PRAGMA data_version").fetchone()
                now = datetime.now(UTC)
                if topic in BUNDLES:
                    result = _bundle(store, topic, now, view, version)
                else:
                    result = _snapshot(store, topic, now, view, version, refs)
                if db.execute("PRAGMA data_version").fetchone() == revision:
                    return result
        return {"status": "refreshing"}
    except (Error, OSError, ValueError, RecursionError):
        return {"status": "unavailable"}
    finally:
        store.close()


if __name__ == "__main__":
    server.run(transport="stdio")
