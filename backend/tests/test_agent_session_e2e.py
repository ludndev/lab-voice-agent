"""One conversational turn through the real AgentSession in text mode (no audio, no network),
using LiveKit's own testing API (`session.run`) with a scripted LLM."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from livekit.agents import Agent, AgentSession, llm

from agent_fakes import ScriptedLLM, Step
from voicelab.agent.prompt import build_context_message, build_instructions
from voicelab.agent.tools import ToolDeps, build_tools

REASON = "ZZZ-REASON-MARKER confirmer la livraison"
NOW = datetime(2026, 11, 29, 14, 5, tzinfo=UTC)


def bounded(fn: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
    """A stuck session must fail the test, never hang the suite."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> None:
        async with asyncio.timeout(60):
            await fn(*args, **kwargs)

    return wrapper


class Ender:
    def __init__(self) -> None:
        self.calls: list[bool] = []

    async def __call__(self, goodbye_needed: bool) -> bool:
        self.calls.append(goodbye_needed)
        return True


def make_agent(ender: Ender, tools: list[str]) -> Agent:
    chat_ctx = llm.ChatContext.empty()
    context = build_context_message(REASON, "fr")
    assert context is not None
    chat_ctx.add_message(role="user", content=context)
    return Agent(
        instructions=build_instructions("Tu es un assistant.", "fr"),
        chat_ctx=chat_ctx,
        tools=build_tools(tools, ToolDeps(language="fr", end_call=ender, now=lambda: NOW)),
    )


@bounded
async def test_tool_call_and_reply() -> None:
    ender = Ender()
    fake = ScriptedLLM(
        [
            Step(tool="get_current_time", args={"timezone": "UTC"}),
            Step(text="Il est quatorze heures."),
        ]
    )
    async with AgentSession(llm=fake) as session:
        await session.start(make_agent(ender, ["end_call", "get_current_time"]))
        result = await session.run(user_input="Quelle heure est-il ?")
        result.expect.next_event().is_function_call(name="get_current_time")
        result.expect.next_event().is_function_call_output()
        result.expect.next_event().is_message(role="assistant")
        result.expect.no_more_events()
    assert ender.calls == []


@bounded
async def test_reason_is_data_in_a_user_message_never_in_the_instructions() -> None:
    fake = ScriptedLLM([Step(text="D'accord.")])
    async with AgentSession(llm=fake) as session:
        await session.start(make_agent(Ender(), []))
        await session.run(user_input="Bonjour")
    items = fake.seen[0].items
    holders = [
        m for m in items if isinstance(m, llm.ChatMessage) and "ZZZ-REASON-MARKER" in str(m.content)
    ]
    assert [m.role for m in holders] == ["user"]
    assert "<call_reason>" in str(holders[0].content)


@bounded
async def test_end_call_tool_asks_the_worker_to_end_once() -> None:
    ender = Ender()
    fake = ScriptedLLM([Step(text="Au revoir !", tool="end_call")])
    async with AgentSession(llm=fake) as session:
        await session.start(make_agent(ender, ["end_call"]))
        result = await session.run(user_input="Merci, c'est tout.")
        result.expect.contains_function_call(name="end_call")
    assert len(ender.calls) == 1


@bounded
async def test_disabled_tool_is_not_offered_to_the_model() -> None:
    fake = ScriptedLLM([Step(text="ok")])
    seen_tools: list[list[str]] = []
    original = fake.chat

    def spy(**kw):  # type: ignore[no-untyped-def]
        seen_tools.append([t.id for t in kw.get("tools") or []])
        return original(**kw)

    fake.chat = spy  # type: ignore[method-assign]
    async with AgentSession(llm=fake) as session:
        await session.start(make_agent(Ender(), ["get_current_time"]))
        await session.run(user_input="Salut")
    assert seen_tools[0] == ["get_current_time"]
