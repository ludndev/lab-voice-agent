"""Tools the model can call, and the registry that exposes the ones enabled in the profile.

Adding a tool = one factory function decorated with `@tool_factory("name")` here, plus one
member in `voicelab.core.agent_profile.AgentTool` (so the admin can enable it). A test checks
that both lists stay equal.

The agent never touches the database or the call state. `end_call` only asks the worker to end
the session; the API finalises the call from the LiveKit webhooks (participant_left,
room_finished).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import structlog
from livekit.agents import RunContext, StopResponse, ToolError, function_tool, llm

log = structlog.get_logger("voicelab.agent.tools")

MAX_TIMEZONE_LEN = 64
_TZ_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_+-/")

_FR_DAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
_FR_MONTHS = (
    "janvier",
    "février",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "août",
    "septembre",
    "octobre",
    "novembre",
    "décembre",
)
_EN_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_EN_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


# --- pure helpers (unit-tested without LiveKit objects) -------------------------------------


class UnknownTimezone(ValueError):
    """The timezone name is not a valid IANA name. The message never echoes the input."""


def resolve_timezone(name: str | None) -> tzinfo:
    """`None` or blank: UTC. Otherwise a validated IANA name such as `Africa/Porto-Novo`."""
    if name is None or not name.strip():
        return UTC
    name = name.strip()
    if len(name) > MAX_TIMEZONE_LEN or not set(name) <= _TZ_CHARS or name.startswith("/"):
        raise UnknownTimezone("unknown timezone")
    if name.upper() == "UTC":
        return UTC
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise UnknownTimezone("unknown timezone") from None


def format_time(now: datetime, tz: tzinfo, tz_label: str, language: str) -> str:
    """Date and time as a sentence to read aloud, in the call language."""
    local = now.astimezone(tz)
    if language == "en":
        hour12 = local.hour % 12 or 12
        suffix = "AM" if local.hour < 12 else "PM"
        return (
            f"It is {hour12}:{local.minute:02d} {suffix} on {_EN_DAYS[local.weekday()]}, "
            f"{_EN_MONTHS[local.month - 1]} {local.day}, {local.year} ({tz_label})."
        )
    hours = f"{local.hour} heures" if local.hour != 1 else "1 heure"
    minutes = f" {local.minute:02d}" if local.minute else ""
    return (
        f"Il est {hours}{minutes}, le {_FR_DAYS[local.weekday()]} {local.day} "
        f"{_FR_MONTHS[local.month - 1]} {local.year} ({tz_label})."
    )


def assistant_spoke_since_user(items: Sequence[Any]) -> bool:
    """True when the last chat messages show an assistant message after the last user one.

    Used by `end_call` to say goodbye only if the model did not already do it in the same turn.
    Function calls and outputs are skipped; objects are read by attribute so any chat item works.
    """
    for item in reversed(items):
        if getattr(item, "type", None) != "message":
            continue
        role = getattr(item, "role", None)
        if role == "user":
            return False
        if role == "assistant" and (getattr(item, "text_content", None) or "").strip():
            return True
    return False


# --- registry ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolDeps:
    """What the tools need from the worker. Tests pass fakes."""

    language: str
    # Ask the worker to end the call. The argument tells it whether a goodbye must still be
    # spoken. Returns False when an end is already under way.
    end_call: Callable[[bool], Awaitable[bool]]
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))


ToolFactory = Callable[[ToolDeps], llm.Tool]
_FACTORIES: dict[str, ToolFactory] = {}


def tool_factory(name: str) -> Callable[[ToolFactory], ToolFactory]:
    """Register a tool under the name used in the agent profile."""

    def register(factory: ToolFactory) -> ToolFactory:
        if name in _FACTORIES:
            raise ValueError(f"tool {name!r} is registered twice")
        _FACTORIES[name] = factory
        return factory

    return register


def registered_tools() -> tuple[str, ...]:
    return tuple(_FACTORIES)


def build_tools(names: Iterable[str], deps: ToolDeps) -> list[llm.Tool | llm.Toolset]:
    """Tools for the names enabled in the profile. Unknown names are ignored with a log
    (the name is not echoed: it comes from the dispatch metadata). Duplicates are merged."""
    tools: list[llm.Tool | llm.Toolset] = []
    seen: set[str] = set()
    unknown = 0
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        factory = _FACTORIES.get(name)
        if factory is None:
            unknown += 1
            continue
        tools.append(factory(deps))
    if unknown:
        log.warning("agent.tools.unknown_ignored", count=unknown)
    return tools


# --- tools ------------------------------------------------------------------------------------


async def run_get_current_time(timezone: str | None, deps: ToolDeps) -> str:
    try:
        tz = resolve_timezone(timezone)
    except UnknownTimezone:
        raise ToolError(
            "Unknown timezone. Use an IANA name such as Africa/Porto-Novo or Europe/Paris, "
            "or leave it empty for UTC."
        ) from None
    label = "UTC" if tz is UTC else (timezone or "UTC").strip()
    return format_time(deps.now(), tz, label, deps.language)


async def run_end_call(context: RunContext, deps: ToolDeps) -> None:
    """Wait for what the model already said, ask the worker to end, and stay silent."""
    await context.wait_for_playout()
    needs_goodbye = not assistant_spoke_since_user(context.session.history.items)
    await deps.end_call(needs_goodbye)
    # No further model reply: the worker drains the session and leaves the room.
    raise StopResponse()


@tool_factory("get_current_time")
def _get_current_time(deps: ToolDeps) -> llm.Tool:
    @function_tool(name="get_current_time")
    async def get_current_time(timezone: str | None = None) -> str:
        """Get the current date and time, as a sentence ready to be read aloud.

        Args:
            timezone: Optional IANA timezone name such as Africa/Porto-Novo or Europe/Paris.
                Leave empty for UTC.
        """
        return await run_get_current_time(timezone, deps)

    return get_current_time


@tool_factory("end_call")
def _end_call(deps: ToolDeps) -> llm.Tool:
    @function_tool(name="end_call")
    async def end_call(context: RunContext) -> None:
        """End the phone call. Say goodbye to the user first, then call this tool. Use it
        only when the conversation is over or the user asks to hang up."""
        await run_end_call(context, deps)

    return end_call
