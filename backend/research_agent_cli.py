"""Single, cost-reserved Claude Code session with narrowly scoped public MCP tools."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socketserver
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread

from .research_agent_models import MAX_AGENT_TURNS
from .research_claude import ClaudeError, TIMEOUT, _terminal, cli_budget


SUPPORTED = os.name == "posix" and hasattr(socketserver, "UnixStreamServer")


def mcp_tool_names(precedents: bool) -> list[str]:
    """Only the known functions of our explicitly installed read-only server."""
    functions = ["evidence", "previous", "web_fetch", "trajectory", "sensitivity"]
    if precedents:
        functions.append("precedents")
    return ["mcp__richman__" + name for name in functions]


class _PublicRequest(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(2)
        try:
            line = self.rfile.readline(768)
            request = json.loads(line)
            if not (isinstance(request, list) and len(request) == 2 and all(type(v) is str for v in request)):
                return
            result = self.server.exchange(*request)
            self.wfile.write(json.dumps(result, separators=(",", ":"), ensure_ascii=False,
                                        allow_nan=False).encode() + b"\n")
        except (ValueError, TypeError, OSError, RecursionError):
            pass


class _PublicServer(getattr(socketserver, "UnixStreamServer", socketserver.BaseServer)):
    def handle_error(self, request, client_address):
        # Do not log MCP messages, gateway errors or provider exceptions.
        pass


@contextmanager
def _bridge(folder, exchange, *, precedents=False):
    name = "richman"
    script = folder / "bridge.py"
    shutil.copyfile(Path(__file__).with_name("research_agent_mcp.py"), script)
    # Claude Code runs the MCP server with a restricted environment. Also clear it
    # explicitly before Python imports third-party code.
    spec = {"command": "/usr/bin/env", "args": [
        "-i", "HOME=" + str(folder), "TMPDIR=" + str(folder), "PATH=/usr/bin:/bin",
        sys.executable, "-I", "-B", str(script), *(["--precedents"] if precedents else []),
    ]}
    with _PublicServer(str(folder / "public.sock"), _PublicRequest) as server:
        server.exchange = exchange
        worker = Thread(target=server.serve_forever, args=(.05,), daemon=True)
        worker.start()
        try:
            yield json.dumps({"mcpServers": {name: spec}})
        finally:
            server.shutdown()
            worker.join()


def _native_fetch(folder):
    hook = folder / "verify.py"
    shutil.copyfile(Path(__file__).with_name("research_agent_hook.py"), hook)
    command = shlex.join(["/usr/bin/env", "-i", "PATH=/usr/bin:/bin", sys.executable, "-I", "-S", str(hook)])
    config = {"permissions": {"deny": ["Agent(web-fetch)"]}, "hooks": {
        event: [{"matcher": "^WebFetch$", "hooks": [{"type": "command", "command": command, "timeout": 5}]}]
        for event in ("PreToolUse", "PostToolUse", "PostToolUseFailure")
    }}
    return ["--tools", "WebFetch", "--settings", json.dumps(config)]


def run_session(config, prompt, instructions, schema, exchange, *, native=False, precedents=False):
    if config.enabled and config.acp_executable:
        from .research_agent_acp import run_session as run_acp_session
        return run_acp_session(
            config.acp_executable,
            config.acp_args,
            prompt,
            instructions,
            schema,
            exchange,
            precedents=precedents, provider_env=config.provider_env,
            timeout=TIMEOUT,
        )
    if not SUPPORTED or config.profile != "local_gateway" or not config.configured or not config.executable:
        raise ClaudeError("claude_disabled")
    try:
        with TemporaryDirectory(prefix="richman-agent-", dir="/tmp") as temp:
            with _bridge(Path(temp), exchange, precedents=precedents) as spec:
                builtin = _native_fetch(Path(temp)) if native else ["--tools", ""]
                command = [
                    config.executable, "--print", "--model", config.model,
                    "--output-format", "json", "--json-schema", schema, "--max-turns", str(MAX_AGENT_TURNS),
                    "--restricted", *builtin, "--disable-slash-commands", "--setting-sources", "",
                    "--permission-mode", "dontAsk", "--strict-mcp-config", "--mcp-config", spec,
                    "--allowedTools", *mcp_tool_names(precedents),
                    "--no-session-persistence", *cli_budget(config),
                    "--system-prompt", instructions,
                ]
                env = dict(PATH="/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", HOME=temp, TMPDIR=temp,
                           TEMP=temp, TMP=temp, CLAUDE_CONFIG_DIR=temp + "/.claude",
                           CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
                           CLAUDE_CODE_MAX_RETRIES="0", MAX_STRUCTURED_OUTPUT_RETRIES="1",
                           CLAUDE_CODE_WEBFETCH_DEADLINE_MS="8000", ENABLE_TOOL_SEARCH="false", **config.provider_env)
                with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      cwd=temp, env=env, start_new_session=True) as process:
                    try:
                        raw, _ = process.communicate(prompt.encode(), timeout=TIMEOUT)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.communicate()
                        raise ClaudeError("claude_timeout") from None
                    return _terminal(raw, process.returncode)
    except OSError:
        raise ClaudeError("claude_unavailable") from None
    except (ValueError, RecursionError):
        raise ClaudeError("claude_invalid_response") from None
