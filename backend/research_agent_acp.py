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
from time import monotonic
from tempfile import TemporaryDirectory
from typing import Any

from acp import PROTOCOL_VERSION, Client, RequestError, spawn_agent_process
from acp.schema import (
    AgentMessageChunk, ConfigOptionUpdate, DeniedOutcome, McpServerStdio, RequestPermissionResponse,
    SystemPrompt, TextContentBlock, UsageUpdate,
)

from .research_claude import ClaudeError, _gateway_env, _micros, _model_id, _reported_usage, acp_adapter
from .research_agent_cli import _bridge, mcp_tool_names
from .research_agent_models import MAX_AGENT_TURNS
from .research_model import MAX_RESPONSE_BYTES, ModelReadError, load_model_json
from .research_models import AgentModelCall


def _decode_json(text: str) -> dict[str, Any]:
    value = text.strip()
    if value.startswith("```"):
        first, _, body = value.partition("\n")
        if first.strip().lower() not in ("```", "```json") or not body.endswith("```"):
            raise ClaudeError("claude_invalid_response")
        value = body[:-3].strip()
    try:
        parsed = load_model_json(value)
    except (ValueError, TypeError, RecursionError):
        raise ClaudeError("claude_invalid_response") from None
    if not isinstance(parsed, dict):
        raise ClaudeError("claude_invalid_response")
    return parsed


class RichmanClient(Client):
    """Capture only ACP response fields that can be audited. Never retain raw events or reasoning."""

    def __init__(self):
        self.text: list[str] = []
        self.size = 0
        self.cost = None
        self.model = None

    async def auth_status_update(self, state, accounts=None, **kwargs):
        # The adapter announces the login state on startup. Do not retain
        # account metadata, initiate auth, or publish it as a session event.
        return None

    async def request_permission(self, session_id, tool_call, options, **kwargs):
        return RequestPermissionResponse(outcome=DeniedOutcome())

    def select_model(self, options):
        for option in options or ():
            if option.category == "model" or option.id == "model":
                model = getattr(option, "current_value", None)
                self.model = model if _model_id(model) else None

    async def session_update(self, session_id, update, **kwargs):
        if isinstance(update, AgentMessageChunk) and isinstance(update.content, TextContentBlock):
            self.size += len(update.content.text.encode())
            if self.size <= MAX_RESPONSE_BYTES:
                self.text.append(update.content.text)
        elif isinstance(update, ConfigOptionUpdate):
            self.select_model(update.config_options)
        elif isinstance(update, UsageUpdate) and update.cost is not None:
            self.cost = update.cost.amount if update.cost.currency.upper() == "USD" else None

    def result(self, response, duration: int):
        # Only a completed turn is publishable, even if a truncated prefix happens to parse as JSON.
        meta = response.field_meta or {}
        model = meta.get("modelId") or meta.get("model")
        if not _model_id(model):
            # New Claude ACP releases publish model IDs under quota. The
            # per-model counts may include SDK housekeeping, so use the turn's
            # usage below. Never guess the primary model from multiple rows.
            quota = meta.get("quota")
            rows = quota.get("model_usage") if isinstance(quota, dict) else None
            if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict):
                model = rows[0].get("model")
            if not _model_id(model):
                model = self.model
        turns = meta.get("numTurns")
        usage = response.usage
        result = {
            "modelUsage": {model: {}} if model else {},
            "duration_ms": duration,
            "total_cost_usd": self.cost,
            "num_turns": turns if type(turns) is int and turns > 0 else None,
            "usage": {} if usage is None else {
                "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
                "cache_read_input_tokens": usage.cached_read_tokens,
                "cache_creation_input_tokens": usage.cached_write_tokens,
            },
        }
        if response.stop_reason != "end_turn" or self.size > MAX_RESPONSE_BYTES:
            raise ClaudeError("claude_invalid_response", _micros(result), terminal=result, stage="structure")
        try:
            return {**result, "structured_output": _decode_json("".join(self.text))}
        except (ClaudeError, RecursionError, ValueError):
            raise ClaudeError("claude_invalid_response", _micros(result), terminal=result, stage="structure") from None


def _session_options(initialized, system: str, replace: bool, provider_env: Mapping[str, str] | None,
                     *, with_tools: bool, precedents: bool):
    """Use the negotiated ACP prompt mode and disable the adapter's built-in tools."""
    if initialized.protocol_version != PROTOCOL_VERSION:
        raise ClaudeError("claude_unavailable")
    capabilities = initialized.agent_capabilities
    sessions = capabilities.session_capabilities if capabilities else None
    prompts = sessions.system_prompt if sessions else None
    # The Claude adapter consumes these options as session metadata. Its
    # native tool catalogue is separate from the explicitly supplied MCP server.
    options = {"tools": [], "allowDangerouslySkipPermissions": False, "strictMcpConfig": True,
               "settingSources": [], "persistSession": False}
    if with_tools:
        options.update(allowedTools=mcp_tool_names(precedents), maxTurns=MAX_AGENT_TURNS)
    if provider_env and (model := provider_env.get("ANTHROPIC_DEFAULT_HAIKU_MODEL")):
        options["model"] = model
    kwargs = {"claudeCode": {"options": options}}
    if prompts is not None:
        override = replace and prompts.mode and prompts.mode.override is not None
        kwargs["system_prompt"] = SystemPrompt(
            mode="override" if override else "append", content=[TextContentBlock(text=system)],
        )
    else:
        # Older Claude ACP releases predate the session/systemPrompt capability.
        kwargs["systemPrompt"] = system if replace else {"append": system}
    return kwargs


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
    provider_env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    client = RichmanClient()
    with TemporaryDirectory(prefix="richman-acp-", dir="/tmp") as temp:
        folder = Path(temp)
        bridge = _bridge(folder, exchange, precedents=precedents) if with_tools else nullcontext()
        with bridge:
            servers = []
            if with_tools:
                servers = [McpServerStdio(
                    name="richman",
                    command="/usr/bin/env",
                    args=["-i", "HOME=" + temp, "TMPDIR=" + temp, "PATH=/usr/bin:/bin",
                          sys.executable, "-I", "-B", str(folder / "bridge.py"), *(["--precedents"] if precedents else [])],
                    env=[],
                )]
            system = (
                f"{instructions}\n\n"
                "你必须只输出一个 JSON 对象，不要 Markdown，不要解释。"
                f"JSON Schema 如下：\n{schema}"
            )
            env = {"TMPDIR": temp, "TEMP": temp, "TMP": temp, "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                   "ENABLE_TOOL_SEARCH": "false"}
            if replace_system or provider_env:
                # Task sessions must never inherit a local sign-in when the
                # configured gateway is absent. Direct public reads are separate.
                env.update(HOME=temp, CLAUDE_CONFIG_DIR=str(folder / ".claude"))
            if provider_env:
                env.update({key: provider_env[key] for key in (
                    "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_DEFAULT_HAIKU_MODEL",
                ) if key in provider_env})
                if model := env.get("ANTHROPIC_DEFAULT_HAIKU_MODEL"):
                    # Older agents select a built-in family after session/new.
                    # Keep every such alias on the selected gateway model.
                    env.update(ANTHROPIC_MODEL=model, ANTHROPIC_DEFAULT_SONNET_MODEL=model,
                               ANTHROPIC_DEFAULT_OPUS_MODEL=model)
            started = monotonic()
            try:
                async with asyncio.timeout(timeout), spawn_agent_process(
                    client, executable, *args, cwd=folder, env=env, use_unstable_protocol=True,
                    transport_kwargs={"stderr": asyncio.subprocess.DEVNULL, "limit": MAX_RESPONSE_BYTES},
                ) as (connection, _process):
                    initialized = await connection.initialize(protocol_version=PROTOCOL_VERSION)
                    session = await connection.new_session(
                        cwd=str(folder), mcp_servers=servers,
                        **_session_options(initialized, system, replace_system, provider_env,
                                           with_tools=with_tools, precedents=precedents),
                    )
                    client.select_model(session.config_options)
                    response = await connection.prompt(
                        session_id=session.session_id, prompt=[TextContentBlock(text=prompt)],
                    )
                    return client.result(response, int((monotonic() - started) * 1000))
            except TimeoutError:
                raise ClaudeError("claude_timeout") from None
            except ClaudeError:
                raise
            except (RequestError, OSError, RuntimeError, ValueError, TypeError):
                raise ClaudeError("claude_unavailable") from None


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
    provider_env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    return asyncio.run(run_session_async(
        executable, args, prompt, instructions, schema, exchange,
        precedents=precedents, with_tools=with_tools, timeout=timeout, provider_env=provider_env,
    ))


class ACPResearchModel:
    """Adapt a real ACP Claude session to the local autonomous-task model API."""

    reports_usage = True

    def __init__(self, executable: str, args: tuple[str, ...] = (), *, timeout: float = 180):
        self.executable = executable
        self.args = args
        self.timeout = timeout
        self.name = "claude-agent-acp"
        self.provider_env: dict[str, str] = {}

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
        override = config.get("RICHMAN_CLAUDE_MODEL")
        instance.provider_env = _gateway_env(override)
        instance.name = instance.provider_env.get("ANTHROPIC_DEFAULT_HAIKU_MODEL") or override or instance.name
        return instance

    def _record(self, receipt: AgentModelCall | None, usage: dict, micros: int | None):
        if receipt is None:
            return
        model = usage.get("model")
        token = self.provider_env.get("ANTHROPIC_AUTH_TOKEN")
        if _model_id(model) and not (token and token in model):
            receipt.reportedModel = model
        receipt.inputTokens = usage.get("inputs")
        receipt.outputTokens = usage.get("outputs")
        receipt.cacheReadTokens = usage.get("read")
        receipt.cacheWriteTokens = usage.get("write")
        receipt.estimatedUsd = micros / 1_000_000 if micros is not None else None

    async def complete_json(self, system: str, payload: dict, *, receipt: AgentModelCall | None = None) -> str:
        from .research_orchestrator import AgentTurn

        schema = json.dumps(AgentTurn.model_json_schema(), ensure_ascii=False, separators=(",", ":"))
        prompt = (
            "只返回一个符合约定的 JSON 对象，不要 Markdown。根据研究问题选择合适的工具。"
            "所有结论必须引用本轮 evidence 的 E 编号，资料不足时明确说明缺口。"
            "当前回合输入如下：" + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        )
        instructions = (
            f"{system}\n\n主机负责执行 tools 中的工具。不要请求文件、链接或其他工具权限。"
        )
        try:
            response = await run_session_async(
                self.executable, self.args, prompt, instructions, schema, lambda _action, _key: {},
                with_tools=False, timeout=self.timeout,
                replace_system=True, provider_env=self.provider_env,
            )
            self._record(receipt, _reported_usage(response), _micros(response))
            return json.dumps(response["structured_output"], ensure_ascii=False)
        except ClaudeError as error:
            self._record(receipt, error.usage, error.cost)
            status = {
                "claude_timeout": "timeout",
                "claude_invalid_response": "invalid_json",
            }.get(str(error), "connection_failed")
            raise ModelReadError(status) from None
