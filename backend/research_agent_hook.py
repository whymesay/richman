"""Claude Code WebFetch permission hook, copied into the isolated session."""
import json
from pathlib import Path
import socket
import sys


def dispatch(event):
    name = event["hook_event_name"]
    tool_input = event["tool_input"]
    url = tool_input["url"]
    if event["tool_name"] != "WebFetch" or not isinstance(url, str) or len(url) > 420:
        raise ValueError
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(3)
        client.connect(str(Path(__file__).with_name("public.sock")))
        client.sendall(json.dumps([name, url]).encode() + b"\n")
        decision = json.loads(client.makefile("rb").readline(2048))
    if name != "PreToolUse":
        return {}
    if decision.get("allow") is not True or not isinstance(decision.get("prompt"), str):
        raise ValueError
    # Pin both arguments, including the question to the WebFetch background model.
    return {"hookSpecificOutput": {
        "hookEventName": name, "permissionDecision": "allow",
        "updatedInput": {"url": url, "prompt": decision["prompt"]},
    }}


if __name__ == "__main__":
    try:
        answer = dispatch(json.loads(sys.stdin.buffer.read(65536)))
    except (KeyError, TypeError, ValueError, OSError, RecursionError, AttributeError):
        answer = {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "Official source unavailable. Use Richman evidence.",
        }}
    print(json.dumps(answer))
