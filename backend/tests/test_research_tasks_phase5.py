"""Phase five coverage for ACP startup discovery and durable task scheduling."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from backend.research_models import AgentTaskRequest, AgentTaskResult
from backend.research_store import ResearchStore
from backend.research_tasks import ResearchTaskManager


class _Model:
    name = "fixture"


class _Engine:
    local_model = _Model()
    instruments = {}


class _RecordingExecutor:
    calls: list[str] = []
    gate: asyncio.Event | None = None
    fail_once = False

    def __init__(self, *args, **kwargs):
        pass

    async def run(self, question, *, task_id, created_at, on_update, **kwargs):
        type(self).calls.append(question)
        if type(self).gate is not None:
            await type(self).gate.wait()
        if type(self).fail_once:
            type(self).fail_once = False
            raise RuntimeError("temporary failure")
        return AgentTaskResult(
            id=task_id, createdAt=created_at, question=question, status="completed",
            model="fixture", rounds=1, toolCalls=0,
        )


class ResearchTaskPhase5Test(TestCase):
    def test_priority_orders_tasks_after_current_lease(self):
        async def scenario():
            with TemporaryDirectory() as folder:
                store = ResearchStore(Path(folder) / "research.sqlite3")
                manager = ResearchTaskManager(lambda: _Engine(), lambda: None, store, max_concurrency=1)
                _RecordingExecutor.calls = []
                _RecordingExecutor.gate = asyncio.Event()
                with patch("backend.research_tasks.build_research_tool_registry", return_value=None), \
                        patch("backend.research_tasks.ResearchTaskExecutor", _RecordingExecutor):
                    low = await manager.submit(AgentTaskRequest(question="低优先级", priority=10))
                    for _ in range(100):
                        if manager.get(low.id).status == "running":
                            break
                        await asyncio.sleep(0.005)
                    await manager.submit(AgentTaskRequest(question="高优先级", priority=90))
                    await manager.submit(AgentTaskRequest(question="普通优先级", priority=50))
                    _RecordingExecutor.gate.set()
                    for _ in range(200):
                        if len(_RecordingExecutor.calls) == 3:
                            break
                        await asyncio.sleep(0.005)
                    self.assertEqual(_RecordingExecutor.calls, ["低优先级", "高优先级", "普通优先级"])
                await manager.close()
                store.close()

        asyncio.run(scenario())

    def test_failed_attempt_retries_and_persists_attempt_count(self):
        async def scenario():
            with TemporaryDirectory() as folder:
                store = ResearchStore(Path(folder) / "research.sqlite3")
                manager = ResearchTaskManager(
                    lambda: _Engine(), lambda: None, store, max_concurrency=1, retry_backoff_seconds=0,
                )
                _RecordingExecutor.calls = []
                _RecordingExecutor.gate = None
                _RecordingExecutor.fail_once = True
                with patch("backend.research_tasks.build_research_tool_registry", return_value=None), \
                        patch("backend.research_tasks.ResearchTaskExecutor", _RecordingExecutor):
                    task = await manager.submit(AgentTaskRequest(question="可重试", maxRetries=1))
                    for _ in range(300):
                        current = manager.get(task.id)
                        if current.status == "completed":
                            break
                        await asyncio.sleep(0.005)
                    current = manager.get(task.id)
                    self.assertEqual(current.status, "completed")
                    self.assertEqual(current.attempts, 2)
                    self.assertEqual(_RecordingExecutor.calls, ["可重试", "可重试"])
                await manager.close()
                store.close()

        asyncio.run(scenario())

    def test_two_managers_share_persistent_queue_without_duplicate_claims(self):
        async def scenario():
            with TemporaryDirectory() as folder:
                path = Path(folder) / "research.sqlite3"
                first_store, second_store = ResearchStore(path), ResearchStore(path)
                first = ResearchTaskManager(lambda: _Engine(), lambda: None, first_store, max_concurrency=1)
                second = ResearchTaskManager(lambda: _Engine(), lambda: None, second_store, max_concurrency=1)
                _RecordingExecutor.calls = []
                _RecordingExecutor.gate = None
                with patch("backend.research_tasks.build_research_tool_registry", return_value=None), \
                        patch("backend.research_tasks.ResearchTaskExecutor", _RecordingExecutor):
                    await first.start()
                    await second.start()
                    submitted = [await first.submit(AgentTaskRequest(question=f"持久任务 {i}")) for i in range(4)]
                    for _ in range(500):
                        if all(first.get(task.id).status == "completed" for task in submitted):
                            break
                        await asyncio.sleep(0.005)
                    self.assertEqual(len(_RecordingExecutor.calls), 4)
                    self.assertEqual(sorted(_RecordingExecutor.calls), [f"持久任务 {i}" for i in range(4)])
                await first.close()
                await second.close()
                first_store.close()
                second_store.close()

        asyncio.run(scenario())
