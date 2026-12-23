"""Exercise worker loss, global concurrency, retries and cancellation on a disposable archive."""

import asyncio
from collections import Counter
from datetime import UTC, datetime
import json
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch


TOTAL = 180
SLOTS = 4


def check(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def registry(_engine):
    from backend.research_models import EvidenceItem
    from backend.research_tools import EmptyArguments, RegisteredTool, ResearchToolRegistry, ToolOutput

    def read(*_):
        return ToolOutput(data={"count": 1}, evidence=[EvidenceItem(
            id="verified", title="已归档的合成观测", source="demo", kind="price", value=50, unit="USD",
        )])

    return ResearchToolRegistry([RegisteredTool("read_sample", "读取测试数据", EmptyArguments, read)])


class SimulatedModel:
    name = "offline-worker-test"

    def __init__(self, store, interrupt):
        self.store = store
        self.interrupt = interrupt
        self.started = 0

    async def complete_json(self, system, payload):
        from backend.research_model import ModelReadError

        if self.interrupt:
            # Only the first spawned child enters this branch. Exit abruptly
            # with every slot leased, without a graceful manager shutdown.
            self.started += 1
            if self.started == SLOTS:
                os._exit(23)
            await asyncio.Event().wait()

        key = payload["question"]
        if not payload["toolResults"]:
            if int(key[1:]) % 7 == 0 and self.store.agent_task(key).attempts == 1:
                raise ModelReadError("timeout")
            await asyncio.sleep(0.008)
            return json.dumps({"action": "tools", "toolCalls": [{"name": "read_sample", "id": "test"}]})
        await asyncio.sleep(0.012)
        return json.dumps({"action": "final", "reading": {
            "headline": "样本核验", "summary": [{"text": "已记录原始样本。", "evidenceIds": ["E1"]}],
            "risks": [], "nextChecks": [],
        }})


async def worker(path, interrupt):
    from backend.research_store import ResearchStore
    from backend.research_tasks import ResearchTaskManager

    store = ResearchStore(path)
    engine = SimpleNamespace(local_model=SimulatedModel(store, interrupt), automatic=False)
    manager = ResearchTaskManager(lambda: engine, lambda: None, store, max_concurrency=SLOTS,
                                  lease_seconds=2, retry_backoff_seconds=0)
    try:
        with patch("backend.research_tasks.build_research_tool_registry", registry):
            await manager.start()
            async with asyncio.timeout(75):
                while store.agent_tasks("queued", 1) or store.agent_tasks("running", 1):
                    await asyncio.sleep(0.05)
    finally:
        await manager.close()
        store.close()


def child(path, interrupt):
    asyncio.run(worker(path, interrupt))


def seed(store):
    from backend.research_models import AgentTaskRequest, AgentTaskResult

    for index in range(TOTAL):
        key = f"q{index:03}"
        request = AgentTaskRequest(question=key, priority=index % 6 * 10, maxRetries=2)
        task = AgentTaskResult(
            id=key, createdAt=datetime.now(UTC), question=key, status="queued",
            rounds=0, toolCalls=0, priority=request.priority,
        )
        check(store.save_agent_task(task, request), f"{key} 写入失败")
        if index % 11 == 0:
            cancelled = task.model_copy(update={"status": "cancelled"})
            check(store.save_agent_task(cancelled, expected=("queued", 0)), f"{key} 取消失败")


def verify(store, interrupted):
    with store.connect() as db:
        check(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "SQLite 完整性检查失败")
        check(db.execute("PRAGMA foreign_key_check").fetchone() is None, "SQLite 外键检查失败")
        check(db.execute("""
            SELECT 1 FROM research_agent_task WHERE worker_id IS NOT NULL OR lease_until IS NOT NULL LIMIT 1
        """).fetchone() is None, "存在未释放租约")
        results = db.execute("SELECT id, status, attempts FROM research_agent_task").fetchall()
    check(len(results) == TOTAL, "任务数发生变化")
    counts = Counter()
    retries = 0
    for key, status, attempts in results:
        index = int(key[1:])
        state = store.agent_task(key)
        counts[status] += 1
        check(state and state.id == key and status == state.status and attempts == state.attempts, f"{key} 状态不一致")
        if index % 11 == 0:
            check(status == "cancelled" and attempts == 0, f"{key} 已取消的任务被执行")
            continue
        check(status == "completed", f"{key} 未完成")
        retry = int(index % 7 == 0 and key not in interrupted)
        retries += retry
        check(attempts == 1 + int(key in interrupted) + retry and state.automaticRetries == retry,
              f"{key} 领取或重试次数异常")
        check(state.toolCalls == 1 and state.reading.summary[0].evidenceIds == ["verified"], f"{key} 引用异常")
        check(sum(r.outcome == "final" for r in state.modelCalls) == 1, f"{key} 重复发布")
        check(len({(r.attempt, r.round) for r in state.modelCalls}) == len(state.modelCalls), f"{key} 回执重复")
    return counts, retries


def drill(path):
    from backend.research_store import ResearchStore

    ctx = multiprocessing.get_context("spawn")
    store = ResearchStore(path)
    workers = []
    started = monotonic()
    try:
        seed(store)
        interrupted = ctx.Process(target=child, args=(path, True))
        interrupted.start()
        workers.append(interrupted)
        interrupted.join(30)
        check(interrupted.exitcode == 23, "中断模拟未按预期发生")
        with store.connect() as db:
            held = {row[0] for row in db.execute("SELECT id FROM research_agent_task WHERE status='running'")}
        check(len(held) == SLOTS, "中断时租约数异常")
        for _ in range(2):
            process = ctx.Process(target=child, args=(path, False))
            process.start()
            workers.append(process)
        while any(worker.is_alive() for worker in workers):
            check(monotonic() - started < 120, "恢复执行超时")
            with store.connect() as db:
                running = db.execute("SELECT count(*) FROM research_agent_task WHERE status='running'").fetchone()[0]
            check(running <= SLOTS, "跨进程并发超限")
            sleep(0.04)
        for process in workers[1:]:
            process.join()
            check(process.exitcode == 0, "恢复进程异常退出")
        counts, retries = verify(store, held)
        print(json.dumps({"total": TOTAL, "states": counts, "recoveredLeases": len(held),
                          "automaticRetries": retries, "seconds": round(monotonic() - started, 2)}))
    finally:
        for process in workers:
            if process.is_alive():
                process.terminate()
            process.join()
        store.close()


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory(prefix="richman-queue-test-") as folder:
        executable_path = os.environ["PATH"]
        os.environ.clear()
        os.environ.update(PATH=executable_path, HOME=folder, RICHMAN_DATA_MODE="demo",
                          RICHMAN_RESEARCH_DB=str(Path(folder) / "empty.db"))
        drill(Path(folder) / "queue.db")
