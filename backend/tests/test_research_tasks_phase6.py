"""Phase six monitoring, administrator retry, and ACP acceptance hooks."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.app import create_app
from backend.demo import demo_brief
from backend.research_agent_acp import ACPResearchModel
from backend.research_orchestrator import AgentTurn
from backend.research_models import AgentTaskRequest
from backend.research_store import ResearchStore
from backend.research_tasks import ResearchTaskManager


class _Model:
    name = "fixture"


class _Engine:
    local_model = _Model()
    instruments = {}


class _FailingExecutor:
    def __init__(self, *args, **kwargs):
        pass

    async def run(self, question, *, task_id, created_at, **kwargs):
        raise RuntimeError("fixture failure")


class ResearchTaskPhase6Test(TestCase):
    def test_acp_never_invents_evidence_ids_or_tool_arguments(self):
        model = ACPResearchModel("fixture")
        evidence = {"evidence": [{"ref": "E1"}, {"ref": "E2"}]}

        def parse(turn):
            with patch("backend.research_agent_acp.run_session_async", return_value={"structured_output": turn}):
                raw = asyncio.run(model.complete_json("test", evidence))
            return AgentTurn.model_validate_json(raw)

        def final(summary):
            return {"action": "final", "reading": {
                "headline": "结论", "summary": summary, "risks": [], "nextChecks": [],
            }}

        for turn in (final("未提供引用"), final([{"text": "未提供引用"}]),
                     {"action": "tools", "toolCalls": [{"id": "a", "name": "probe", "arguments": "invalid"}]}):
            with self.subTest(turn=turn), self.assertRaises(ValidationError):
                parse(turn)
        valid = parse(final([{"text": "第二条证据", "evidenceIds": ["E2"]}]))
        self.assertEqual(valid.reading.summary[0].evidenceIds, ["E2"])

    def test_monitor_endpoint_exposes_queue_metrics(self):
        with patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}):
            app = create_app(interpret=demo_brief)
            with TestClient(app) as client:
                response = client.get("/api/v1/research/agent/tasks")
                self.assertEqual(response.status_code, 200)
                self.assertIn("activeWorkers", response.json()["metrics"])

    def test_monitor_returns_queue_counts_and_admin_retry_requeues_failed_task(self):
        async def scenario():
            with TemporaryDirectory() as folder:
                store = ResearchStore(Path(folder) / "research.sqlite3")
                manager = ResearchTaskManager(lambda: _Engine(), lambda: None, store, max_concurrency=1)
                with patch("backend.research_tasks.build_research_tool_registry", return_value=None), \
                        patch("backend.research_tasks.ResearchTaskExecutor", _FailingExecutor):
                    task = await manager.submit(AgentTaskRequest(question="监控失败任务", maxRetries=0))
                    for _ in range(100):
                        if manager.get(task.id).status == "failed":
                            break
                        await asyncio.sleep(0.005)
                    monitor = await manager.monitor()
                    self.assertEqual(monitor.metrics.failed, 1)
                    self.assertEqual(monitor.tasks[0].id, task.id)
                    queued = await manager.retry(task.id)
                    self.assertEqual(queued.status, "queued")
                    self.assertEqual((await manager.monitor()).metrics.queued, 1)
                await manager.close()
                store.close()

        asyncio.run(scenario())

    def test_admin_token_guards_retry_endpoint(self):
        with patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "demo", "RICHMAN_AGENT_ADMIN_TOKEN": "secret",
        }, clear=True):
            app = create_app(interpret=demo_brief)
            # Keep the task queued across both requests. A quick model failure
            # would legitimately make the second request eligible for retry.
            with patch.object(ResearchStore, "claim_next_agent_task", return_value=None), TestClient(app) as client:
                app.state.research.local_model = _Model()
                task = client.post("/api/v1/research/agent/tasks", json={"question": "不可重试"}).json()
                self.assertEqual(task["status"], "queued")
                self.assertEqual(client.post(f"/api/v1/research/agent/tasks/{task['id']}/retry").status_code, 403)
                self.assertEqual(client.post(
                    f"/api/v1/research/agent/tasks/{task['id']}/retry", headers={"X-Richman-Admin": "secret"},
                ).status_code, 409)
