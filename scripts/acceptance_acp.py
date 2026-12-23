"""Run an opt-in end-to-end ACP acceptance against the local autonomous task API."""

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app import create_app
from backend.credentials import CredentialStore
from backend.integrations import IntegrationEdit, Integrations


def configure_acp_settings(credentials: CredentialStore, command: str, command_args: str,
                           model: str | None = None) -> Integrations:
    """Persist the acceptance adapter through the same System Settings store as the app."""
    settings = Integrations(credentials, automatic=False)
    edit = IntegrationEdit(
        revision=settings.view([]).revision,
        changes={
            "claudeEnabled": "1",
            "claudeProfile": "local_gateway",
            "claudeModel": model or None,
            "claudeAcpCommand": command,
            "claudeAcpArgs": command_args or None,
        },
    )
    settings.save(edit, ())
    return settings


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate a real Claude ACP session through Richman autonomous tasks")
    parser.add_argument("--command", help="ACP executable, defaults to claude-agent-acp or npx")
    parser.add_argument("--args", dest="acp_args", help="ACP executable arguments")
    parser.add_argument("--model", help="Override the model declared by the local gateway")
    parser.add_argument("--timeout", type=int, default=180, help="Maximum task wait in seconds")
    args = parser.parse_args()

    command = args.command or shutil.which("claude-agent-acp")
    command_args = args.acp_args or ""
    if not command and (npx := shutil.which("npx")):
        command = npx
        command_args = "--yes @agentclientprotocol/claude-agent-acp@0.119.2"
    if not command:
        raise SystemExit("找不到 Claude ACP 适配器，请使用 --command")

    with tempfile.TemporaryDirectory(prefix="richman-acp-acceptance-") as folder:
        os.environ.update(
            RICHMAN_DATA_MODE="demo",
            RICHMAN_RESEARCH_DB=str(Path(folder) / "research.sqlite3"),
        )
        database = Path(folder) / "research.sqlite3"
        credentials = CredentialStore(database)
        configure_acp_settings(credentials, command, command_args, args.model)
        app = create_app(credentials=credentials)
        with TestClient(app) as client:
            response = client.post("/api/v1/research/agent/tasks", json={
                "question": "读取一个预测市场目录，保留工具证据并给出简短结论。",
                "maxRounds": 3,
                "maxToolCalls": 4,
                "maxRetries": 2,
            })
            response.raise_for_status()
            task_id = response.json()["id"]
            deadline = time.monotonic() + max(10, args.timeout)
            while time.monotonic() < deadline:
                task = client.get(f"/api/v1/research/agent/tasks/{task_id}").json()
                if task.get("status") not in {"queued", "running"}:
                    break
                time.sleep(1)
            else:
                raise SystemExit("ACP 任务在限定时间内没有结束")

    summary = {
        "taskId": task["id"], "status": task["status"], "model": task["model"],
        "attempts": task["attempts"], "rounds": task["rounds"],
        "toolCalls": task["toolCalls"], "steps": len(task["steps"]), "evidence": len(task["evidence"]),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if task["status"] not in {"completed", "needs_review"} or not task["steps"] or not task["evidence"]:
        raise SystemExit("ACP 端到端验收失败：没有形成可审计的工具步骤和证据")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
