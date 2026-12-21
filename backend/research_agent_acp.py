"""ACP client for Claude-compatible agents.

The adapter speaks Agent Client Protocol over stdio. Claude Code is supplied as
an ACP agent command, so Richman does not need to parse a Claude CLI stream or
manage a second command-specific tool protocol.
"""

import asyncio
from collections.abc import Mapping
from contextlib import nullcontext
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from typing import Any

from acp import PROTOCOL_VERSION, Client, spawn_agent_process
from acp.schema import (
    AgentMessageChunk, DeniedOutcome, EnvVariable, McpServerStdio, RequestPermissionResponse, SystemPrompt,
    TextContentBlock,
)

from .research_claude import ClaudeError, acp_adapter
from .research_agent_cli import _bridge
from .research_model import ModelReadError


def _decode_json(text: str) -> dict[str, Any]:
    value = text.strip()
    if value.startswith("```"):
        value = value.split("\n", 1)[1] if "\n" in value else value
        value = value.rsplit("```", 1)[0]
    try:
        parsed = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        start, end = value.find("{"), value.rfind("}")
        if start < 0 or end <= start:
            raise ClaudeError("claude_invalid_response") from None
        try:
            parsed = json.loads(value[start:end + 1])
        except json.JSONDecodeError:
            raise ClaudeError("claude_invalid_response") from None
    if not isinstance(parsed, dict):
        raise ClaudeError("claude_invalid_response")
    return parsed


async def run_session_async(
    executable: str,
    args: tuple[str, ...],
    prompt: str,
    instructions: str,
    schema: str,
    exchange,
    *,
    precedents: bool = False,
    with_tools: bool = True,
    replace_system: bool = False,
    timeout: float = 90,
) -> dict[str, Any]:
    class RichmanClient(Client):
        def __init__(self):
            self.text: list[str] = []

        async def request_permission(self, session_id, tool_call, options, **kwargs):
            return RequestPermissionResponse(outcome=DeniedOutcome())

        async def session_update(self, session_id, update, **kwargs):
            if isinstance(update, AgentMessageChunk) and isinstance(update.content, TextContentBlock):
                self.text.append(update.content.text)

    client = RichmanClient()
    with TemporaryDirectory(prefix="richman-acp-", dir="/tmp") as temp:
        folder = Path(temp)
        bridge = _bridge(folder, exchange, precedents=precedents) if with_tools else nullcontext()
        with bridge:
            servers = []
            if with_tools:
                servers = [McpServerStdio(
                    name="richman",
                    command=sys.executable,
                    args=["-I", "-B", str(folder / "bridge.py"), *(["--precedents"] if precedents else [])],
                    env=[EnvVariable(name="PATH", value="/usr/bin:/bin")],
                )]
            system = (
                f"{instructions}\n\n"
                "你必须只输出一个 JSON 对象，不要 Markdown，不要解释。"
                f"JSON Schema 如下：\n{schema}"
            )
            try:
                async with spawn_agent_process(client, executable, *args, cwd=folder) as (connection, _process):
                    await connection.initialize(protocol_version=PROTOCOL_VERSION)
                    session = await connection.new_session(
                        cwd=str(folder),
                        mcp_servers=servers,
                        system_prompt=SystemPrompt(
                            mode="replace" if replace_system else "append",
                            content=[TextContentBlock(text=system)],
                        ),
                    )
                    await asyncio.wait_for(
                        connection.prompt(
                            session_id=session.session_id,
                            prompt=[TextContentBlock(text=prompt)],
                        ),
                        timeout=timeout,
                    )
            except TimeoutError:
                raise ClaudeError("claude_timeout") from None
            except ClaudeError:
                raise
            except (OSError, RuntimeError, ValueError, TypeError):
                raise ClaudeError("claude_unavailable") from None
    return {"structured_output": _decode_json("".join(client.text))}


def run_session(
    executable: str,
    args: tuple[str, ...],
    prompt: str,
    instructions: str,
    schema: str,
    exchange,
    *,
    precedents: bool = False,
    with_tools: bool = True,
    timeout: float = 90,
) -> dict[str, Any]:
    return asyncio.run(run_session_async(
        executable, args, prompt, instructions, schema, exchange,
        precedents=precedents, with_tools=with_tools, timeout=timeout,
    ))


class ACPResearchModel:
    """Adapt a real ACP Claude session to the local autonomous-task model API."""

    def __init__(self, executable: str, args: tuple[str, ...] = (), *, timeout: float = 180):
        self.executable = executable
        self.args = args
        self.timeout = timeout
        self.name = "claude-agent-acp"

    @classmethod
    def from_settings(cls, config: Mapping[str, str]):
        """Create the task model from the merged System Settings mapping."""
        if config.get("RICHMAN_CLAUDE_ENABLED") != "1":
            return None
        if config.get("RICHMAN_CLAUDE_PROFILE", "direct") != "local_gateway":
            return None
        executable, args = acp_adapter(config)
        if not executable:
            return None
        instance = cls(executable, args)
        instance.name = config.get("RICHMAN_CLAUDE_MODEL") or instance.name
        return instance

    async def complete_json(self, system: str, payload: dict) -> str:
        schema = (
            '{"action":"tools|final","toolCalls":[{"id":"call-1","name":"tool name",'
            '"arguments":{}}],"reading":{"headline":"...","summary":[{"text":"...",'
            '"evidenceIds":["E1"]}],"risks":[],"nextChecks":[],"pendingJudgments":[]},'
            '"limitations":[]}。reading 在 action=tools 时为 null。'
        )
        prompt = (
            "只返回一个 JSON 对象，不能有 Markdown、标题、解释或请求。主机会执行你选择的工具，"
            "不要声称工具不可用。证据为空时从 tools 中选择一个工具。证据非空且足够时必须 action=final，"
            "reading 必须包含 headline、summary、risks、nextChecks 和 pendingJudgments，每条结论都必须提供 text 和非空 evidenceIds，只能引用输入中的 E 编号。"
            "格式示例 {\"action\":\"tools\",\"toolCalls\":[{\"id\":\"call-1\","
            "\"name\":\"工具名\",\"arguments\":{}}],\"reading\":null,\"limitations\":[]}。"
            "当前回合输入如下：" + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        )
        instructions = (
            f"{system}\n\n这是一个主机编排回合。主机负责执行 tools 字段中的工具，"
            "你不需要请求文件、链接或工具权限，也不能声称工具不可用。证据为空时选择输入 tools 中的第一个工具。"
            "你必须返回一个 JSON 对象，JSON 之外的文字会被丢弃。"
        )
        try:
            response = await run_session_async(
                self.executable, self.args, prompt, instructions, schema, lambda _action, _key: {},
                with_tools=False, timeout=self.timeout,
                replace_system=True,
            )
            return json.dumps(response["structured_output"], ensure_ascii=False)
        except ClaudeError as error:
            status = {
                "claude_timeout": "timeout",
                "claude_invalid_response": "invalid_json",
            }.get(str(error), "connection_failed")
            raise ModelReadError(status) from None
