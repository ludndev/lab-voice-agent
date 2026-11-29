"""`GET/PUT /v1/agent`: the single agent profile. Read from the database on every request."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import Body
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from voicelab.api.auth import v1_router
from voicelab.api.deps import DbSession
from voicelab.api.errors import ApiError, ErrorCode, ProblemDetail
from voicelab.core.agent_profile import (
    MAX_DURATION_MAX_S,
    MAX_DURATION_MIN_S,
    AgentLanguage,
    AgentTool,
)
from voicelab.core.models import AgentProfile, utcnow

router = v1_router(tags=["agent"])

_EXAMPLE = {
    "name": "Assistant",
    "language": "fr",
    "system_prompt": "Tu es un assistant vocal au téléphone. Réponds en une à trois phrases.",
    "greeting": "Bonjour, je suis votre assistant vocal. Comment puis-je vous aider ?",
    "max_duration_s": 600,
    "tools": ["end_call", "get_current_time"],
}


class AgentProfileIn(BaseModel):
    """Full replacement of the agent profile (PUT)."""

    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [_EXAMPLE]})

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    language: AgentLanguage
    system_prompt: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20000)
    ]
    greeting: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
    ]
    max_duration_s: int = Field(ge=MAX_DURATION_MIN_S, le=MAX_DURATION_MAX_S)
    tools: list[AgentTool] = Field(
        description="Active tools, a subset of the known tools. Duplicates are merged."
    )

    @field_validator("tools")
    @classmethod
    def _dedupe_tools(cls, value: list[AgentTool]) -> list[AgentTool]:
        return list(dict.fromkeys(value))


class AgentProfileOut(AgentProfileIn):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"examples": [{**_EXAMPLE, "updated_at": "2026-01-01T10:00:00Z"}]},
    )

    updated_at: datetime


def _to_out(row: AgentProfile) -> AgentProfileOut:
    known = set(AgentTool)
    tools = [AgentTool(t) for t in row.tools if t in known]  # ignore legacy unknown names
    return AgentProfileOut(
        name=row.name,
        language=AgentLanguage(row.language),
        system_prompt=row.system_prompt,
        greeting=row.greeting,
        max_duration_s=row.max_duration_s,
        tools=tools,
        updated_at=row.updated_at,
    )


async def _load(session: DbSession) -> AgentProfile:
    row = await session.get(AgentProfile, "default")
    if row is None:  # the lifespan seeds it: only reachable on a broken database
        raise ApiError(404, ErrorCode.NOT_FOUND, "Agent profile not found.")
    return row


@router.get(
    "/agent",
    operation_id="getAgent",
    summary="Get the agent profile",
    response_model=AgentProfileOut,
)
async def get_agent(session: DbSession) -> AgentProfileOut:
    """Name, language, system prompt, greeting, maximum duration and active tools."""
    return _to_out(await _load(session))


@router.put(
    "/agent",
    operation_id="updateAgent",
    summary="Replace the agent profile",
    response_model=AgentProfileOut,
    responses={404: {"model": ProblemDetail, "description": "Profile missing (`not_found`)."}},
)
async def update_agent(
    body: Annotated[AgentProfileIn, Body()], session: DbSession
) -> AgentProfileOut:
    """Replaces every field. Applied from the next call, no restart needed."""
    row = await _load(session)
    row.name = body.name
    row.language = body.language.value
    row.system_prompt = body.system_prompt
    row.greeting = body.greeting
    row.max_duration_s = body.max_duration_s
    row.tools = [t.value for t in body.tools]
    row.updated_at = utcnow()  # explicit: `onupdate` does not fire when nothing changed
    await session.commit()
    await session.refresh(row)
    return _to_out(row)
