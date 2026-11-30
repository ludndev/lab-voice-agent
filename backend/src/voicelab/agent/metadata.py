"""Strict parsing of the dispatch metadata received by the worker (job metadata).

The API builds it with `voicelab.core.services.livekit.build_dispatch_metadata` (schema in
docs/livekit-integration.md). The worker re-validates everything: the metadata is a string that
crosses a process boundary, so it is treated as untrusted input. Unknown fields, wrong types,
oversized values and any API key are refused (`MetadataError`); messages never contain a
received value.

Pure module: no LiveKit import.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
)

from voicelab.core.agent_profile import MAX_DURATION_MAX_S, MAX_DURATION_MIN_S
from voicelab.core.providers.factory import ProviderBuildError, ResolvedProviderSet
from voicelab.core.services.livekit import (
    DISPATCH_METADATA_VERSION,
    MAX_DISPATCH_METADATA_BYTES,
)

MAX_CALL_ID_LEN = 64
MAX_SYSTEM_PROMPT_LEN = 20000  # same as the admin profile
MAX_GREETING_LEN = 1000  # same as the admin profile
# The API caps the reason at 200 characters; anything much larger did not come from it.
MAX_RAW_REASON_LEN = 1000
MAX_TOOLS = 32
MAX_TOOL_NAME_LEN = 64
_CALL_ID = re.compile(r"^[A-Za-z0-9_-]+$")


class MetadataError(Exception):
    """The job metadata is unusable. The message never contains a received value."""


class _AgentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    system_prompt: StrictStr = Field(min_length=1, max_length=MAX_SYSTEM_PROMPT_LEN)
    greeting: StrictStr = Field(max_length=MAX_GREETING_LEN)
    max_duration_s: StrictInt = Field(ge=MAX_DURATION_MIN_S, le=MAX_DURATION_MAX_S)
    tools: list[StrictStr] = Field(max_length=MAX_TOOLS)

    @field_validator("tools")
    @classmethod
    def _tool_names(cls, value: list[str]) -> list[str]:
        if any(not name or len(name) > MAX_TOOL_NAME_LEN for name in value):
            raise ValueError("tool names must be 1 to 64 characters")
        return value


class _JobModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    version: StrictInt
    call_id: StrictStr = Field(min_length=1, max_length=MAX_CALL_ID_LEN)
    reason: StrictStr | None = Field(max_length=MAX_RAW_REASON_LEN)
    language: Literal["fr", "en"]
    agent: _AgentModel
    providers: dict[str, Any]

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: int) -> int:
        if value != DISPATCH_METADATA_VERSION:
            raise ValueError("unsupported metadata version")
        return value

    @field_validator("call_id")
    @classmethod
    def _check_call_id(cls, value: str) -> str:
        if not _CALL_ID.fullmatch(value):
            raise ValueError("call_id has forbidden characters")
        return value


@dataclass(frozen=True)
class AgentProfileData:
    """The profile subset the worker needs."""

    system_prompt: str
    greeting: str
    max_duration_s: int
    tools: tuple[str, ...]


@dataclass(frozen=True)
class JobMetadata:
    call_id: str
    reason: str | None  # raw: `prompt.clean_reason` sanitises it again
    language: str
    agent: AgentProfileData
    providers: ResolvedProviderSet


def parse_job_metadata(raw: str | None) -> JobMetadata:
    """Parse and validate the job metadata string. Raises `MetadataError` (non-secret message)."""
    if not raw or not isinstance(raw, str):
        raise MetadataError("job metadata is empty")
    if len(raw.encode("utf-8", errors="replace")) > MAX_DISPATCH_METADATA_BYTES:
        raise MetadataError("job metadata is too large")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise MetadataError("job metadata is not valid JSON") from None
    if not isinstance(data, dict):
        raise MetadataError("job metadata is not a JSON object")
    try:
        model = _JobModel.model_validate(data)
    except ValidationError as exc:
        details = exc.errors(include_input=False, include_context=False, include_url=False)
        where = "; ".join(
            "unknown field not allowed"  # field names are caller-controlled: not echoed
            if e["type"] == "extra_forbidden"
            else f"{'.'.join(str(p) for p in e['loc']) or 'metadata'}: {e['msg']}"
            for e in details
        )
        raise MetadataError(f"invalid job metadata: {where}") from None
    try:
        providers = ResolvedProviderSet.from_dispatch_metadata(model.providers)
    except ProviderBuildError as exc:  # message already free of values
        raise MetadataError(f"invalid job metadata: providers: {exc}") from None
    if providers.language != model.language:
        raise MetadataError("invalid job metadata: language differs between agent and providers")
    return JobMetadata(
        call_id=model.call_id,
        reason=model.reason,
        language=model.language,
        agent=AgentProfileData(
            system_prompt=model.agent.system_prompt,
            greeting=model.agent.greeting,
            max_duration_s=model.agent.max_duration_s,
            tools=tuple(model.agent.tools),
        ),
        providers=providers,
    )
