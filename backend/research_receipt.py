"""Allow-listed Claude Code request metadata. No raw CLI events, environment or paths."""

from hashlib import sha256
import json
from typing import Literal

from pydantic import Field

from .research_models import Input


class ResearchReceipt(Input):
    origin: Literal["recorded", "reconstructed"]
    profile: Literal["direct", "local_gateway"]
    configuredModel: str = Field(max_length=120)
    callLimitUsd: float | None = Field(gt=0, le=10)
    periodLimitUsd: float | None = Field(default=None, gt=0, le=310, exclude_if=lambda value: value is None)
    prompt: str = Field(max_length=12000)
    instructions: str = Field(max_length=4000)
    responseSchema: str = Field(max_length=16384)
    promptSha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    cacheReadTokens: int | None
    cacheWriteTokens: int | None
    durationMs: int | None


def counter(item, key):
    value = item.get(key) if isinstance(item, dict) else None
    return value if type(value) is int and 0 <= value <= 1_000_000_000 else None


def receipt(profile, model, reserved, prompt, instructions, schema, payload=None) -> ResearchReceipt:
    usage = payload.get("usage", {}) if payload is not None else {}
    return ResearchReceipt(
        origin="recorded" if payload is not None else "reconstructed", profile=profile,
        configuredModel=model, callLimitUsd=reserved / 1e6 if reserved else None,
        prompt=prompt, instructions=instructions, responseSchema=schema,
        promptSha256=sha256(prompt.encode()).hexdigest(),
        cacheReadTokens=counter(usage, "cache_read_input_tokens"),
        cacheWriteTokens=counter(usage, "cache_creation_input_tokens"),
        durationMs=counter(payload or {}, "duration_ms"),
    )


def _digest(packet: str, data: dict) -> str:
    # Consistency check for accidental archive corruption, not a signature.
    return sha256(json.dumps([packet, data], sort_keys=True, allow_nan=False).encode()).hexdigest()


def pack_result(packet: str, result: dict, request: ResearchReceipt) -> str:
    data = {**result, "receipt": request.model_dump(mode="json")}
    data["recordSha256"] = _digest(packet, data)
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def unpack_result(packet: str, raw: str) -> tuple[dict, ResearchReceipt | None]:
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("invalid_result")
    if "receipt" not in data and "recordSha256" not in data:
        return data, None
    checksum = data.pop("recordSha256", None)
    if checksum != _digest(packet, data):
        raise ValueError("invalid_record_digest")
    request = ResearchReceipt.model_validate(data.pop("receipt", None))
    if request.origin != "recorded" or sha256(request.prompt.encode()).hexdigest() != request.promptSha256:
        raise ValueError("invalid_prompt_digest")
    return data, request
