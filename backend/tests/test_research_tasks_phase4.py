"""Phase four task lifecycle and ACP transport coverage."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.research_agent_acp import run_session
from backend.research_claude import ClaudeConfig
from backend.demo import demo_brief
from backend.app import create_app
from backend.research_models import AgentTaskRequest, AgentTaskResult
from backend.research_store import ResearchStore
from backend.research_tasks import ResearchTaskManager


class _Model:
    name = "fixture"


class _Engine:
    local_model = _Model()
    instruments = {}


class _Executor:
    active = 0
    maximum = 0

    def __init__(self, *args, **kwargs):
        pass

    async def run(self, question, *, task_id, created_at, on_update, **kwargs):
        type(self).active += 1
        type(self).maximum = max(type(self).maximum, type(self).active)
        try:
            await asyncio.sleep(0.04)
            result = AgentTaskResult(
                id=task_id, createdAt=created_at, question=question, status="completed",
                model="fixture", rounds=1, toolCalls=0,
            )
            await on_update(result.model_copy(update={"status": "running"}))
            return result
        finally:
            type(self).active -= 1


class ResearchTaskPhase4Test(TestCase):
    def test_queue_bounds_concurrency_and_emits_heartbeat(self):
        async def scenario():
            with TemporaryDirectory() as folder:
                store = ResearchStore(Path(folder) / "research.sqlite3")
                manager = ResearchTaskManager(
                    lambda: _Engine(), lambda: None, store, max_concurrency=2, heartbeat_seconds=0.01,
                )
                with patch("backend.research_tasks.build_research_tool_registry", return_value=None), \
                        patch("backend.research_tasks.ResearchTaskExecutor", _Executor):
                    tasks = [await manager.submit(AgentTaskRequest(question=f"任务 {index}")) for index in range(3)]
                    heartbeats = []
                    async for state in manager.stream(tasks[2].id):
                        heartbeats.append(state)
                        if state is not None and state.status == "completed":
                            break
                    while any(manager.get(task.id).status != "completed" for task in tasks):
                        await asyncio.sleep(0.005)
                    self.assertIn(None, heartbeats)
                    self.assertLessEqual(_Executor.maximum, 2)
                await manager.close()
                store.close()

        asyncio.run(scenario())

    def test_start_recovers_persisted_running_task_with_same_id(self):
        async def scenario():
            with TemporaryDirectory() as folder:
                store = ResearchStore(Path(folder) / "research.sqlite3")
                request = AgentTaskRequest(question="恢复任务")
                state = AgentTaskResult(
                    id="persisted-task", createdAt=datetime.now(UTC), question=request.question,
                    status="running", model="fixture", rounds=0, toolCalls=0,
                )
                store.save_agent_task(state, request)
                with store.connect() as db:
                    db.execute("UPDATE research_agent_task SET request = NULL WHERE id = ?", (state.id,))
                manager = ResearchTaskManager(lambda: _Engine(), lambda: None, store, max_concurrency=1)
                with patch("backend.research_tasks.build_research_tool_registry", return_value=None), \
                        patch("backend.research_tasks.ResearchTaskExecutor", _Executor):
                    await manager.start()
                    for _ in range(100):
                        current = manager.get(state.id)
                        if current and current.status == "completed":
                            break
                        await asyncio.sleep(0.005)
                    self.assertEqual(manager.get(state.id).status, "completed")
                    self.assertEqual(manager.get(state.id).id, state.id)
                    self.assertTrue(any("进程重启后已恢复任务" in item for item in manager.get(state.id).limitations))
                await manager.close()
                store.close()

        asyncio.run(scenario())

    def test_close_stops_running_worker_without_leaking_tasks(self):
        async def scenario():
            with TemporaryDirectory() as folder:
                store = ResearchStore(Path(folder) / "research.sqlite3")
                manager = ResearchTaskManager(lambda: _Engine(), lambda: None, store, max_concurrency=1)
                with patch("backend.research_tasks.build_research_tool_registry", return_value=None), \
                        patch("backend.research_tasks.ResearchTaskExecutor", _Executor):
                    task = await manager.submit(AgentTaskRequest(question="关闭任务"))
                    await asyncio.sleep(0.01)
                    await manager.close()
                    self.assertIn(manager.get(task.id).status, {"cancelled", "completed"})
                store.close()

        asyncio.run(scenario())

    def test_sse_endpoint_writes_comment_heartbeat_before_completion(self):
        class SlowModel:
            name = "slow-fixture"

            async def complete_json(self, _system, _payload):
                await asyncio.sleep(0.05)
                return '{"action":"final","toolCalls":[],"reading":null,"limitations":[]}'

        with patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}):
            app = create_app(interpret=demo_brief)
            with TestClient(app) as client:
                app.state.research.local_model = SlowModel()
                app.state.agent_tasks.heartbeat_seconds = 0.01
                task = client.post("/api/v1/research/agent/tasks", json={"question": "心跳测试"}).json()
                with client.stream("GET", f"/api/v1/research/agent/tasks/{task['id']}/events") as response:
                    lines = []
                    for line in response.iter_lines():
                        lines.append(line)
                        if line == "event: needs_review" or line == "event: completed":
                            break
                self.assertIn(": heartbeat", lines)

    def test_acp_transport_returns_structured_json_without_cli_flags(self):
        script = """
import asyncio
from uuid import uuid4
from acp import Agent, InitializeResponse, NewSessionResponse, PromptResponse, PROTOCOL_VERSION, run_agent
from acp.interfaces import Client
from acp.schema import AgentMessageChunk, AgentThoughtChunk, TextContentBlock

class FixtureAgent(Agent):
    def on_connect(self, conn: Client):
        self.conn = conn
    async def initialize(self, protocol_version, **kwargs):
        return InitializeResponse(protocol_version=PROTOCOL_VERSION)
    async def new_session(self, cwd, **kwargs):
        return NewSessionResponse(session_id=uuid4().hex)
    async def prompt(self, session_id, prompt, **kwargs):
        await self.conn.session_update(session_id=session_id, update=AgentThoughtChunk(
            content=TextContentBlock(text='{"headline":"非最终答复"}')))
        for text in ('{"headline":', '"ACP 已连接"}'):
            await self.conn.session_update(session_id=session_id, update=AgentMessageChunk(
                content=TextContentBlock(text=text)))
        return PromptResponse(stop_reason='end_turn')

asyncio.run(run_agent(FixtureAgent()))
"""
        with TemporaryDirectory() as folder:
            path = Path(folder) / "fixture_acp_agent.py"
            path.write_text(script, encoding="utf-8")
            config = ClaudeConfig(
                None, True, None, None, acp_executable=sys.executable,
                acp_args=(str(path),),
            )
            response = run_session(
                config.acp_executable, config.acp_args, "返回结果", "你是测试代理。", "{}",
                lambda action, key: {}, timeout=5,
            )
            self.assertEqual(response["structured_output"]["headline"], "ACP 已连接")
