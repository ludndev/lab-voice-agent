"""Constants of the agent profile: languages and tools. Adding a tool = adding a member."""

from __future__ import annotations

import enum

MAX_DURATION_MIN_S = 30
MAX_DURATION_MAX_S = 3600


class AgentLanguage(enum.StrEnum):
    FR = "fr"
    EN = "en"


class AgentTool(enum.StrEnum):
    """Tools the voice agent can call. The worker maps each name to an implementation."""

    END_CALL = "end_call"
    GET_CURRENT_TIME = "get_current_time"


KNOWN_TOOLS: tuple[str, ...] = tuple(t.value for t in AgentTool)
