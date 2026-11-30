"""A scripted LLM for the LiveKit AgentSession testing utilities (livekit-agents 1.9.0 ships
no mock LLM: the testing guide uses real models). Each `chat` call plays the next step."""

from __future__ import annotations

import asyncio
import heapq
import json
from dataclasses import dataclass, field
from typing import Any

from livekit.agents import APIConnectOptions, llm
from livekit.agents.llm import ChatChunk, ChoiceDelta, FunctionToolCall
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS


@dataclass
class Step:
    text: str | None = None
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)


class _ScriptedStream(llm.LLMStream):
    def __init__(self, llm_: ScriptedLLM, step: Step, **kw: Any) -> None:
        super().__init__(llm_, **kw)
        self._step = step

    async def _run(self) -> None:
        step = self._step
        if step.text:
            self._event_ch.send_nowait(
                ChatChunk(id="c", delta=ChoiceDelta(role="assistant", content=step.text))
            )
        if step.tool:
            self._event_ch.send_nowait(
                ChatChunk(
                    id="c",
                    delta=ChoiceDelta(
                        role="assistant",
                        tool_calls=[
                            FunctionToolCall(
                                name=step.tool, arguments=json.dumps(step.args), call_id="call_1"
                            )
                        ],
                    ),
                )
            )


class ScriptedLLM(llm.LLM):
    def __init__(self, steps: list[Step]) -> None:
        super().__init__()
        self.steps = list(steps)
        self.seen: list[llm.ChatContext] = []

    @property
    def model(self) -> str:
        return "scripted"

    @property
    def provider(self) -> str:
        return "test"

    def chat(
        self,
        *,
        chat_ctx: llm.ChatContext,
        tools: list[llm.Tool] | None = None,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        **_: Any,
    ) -> llm.LLMStream:
        self.seen.append(chat_ctx.copy())
        step = self.steps.pop(0) if self.steps else Step(text="...")
        return _ScriptedStream(
            self, step, chat_ctx=chat_ctx, tools=list(tools or []), conn_options=conn_options
        )


class FakeClock:
    """Virtual time: `advance` wakes the sleepers in deadline order."""

    def __init__(self) -> None:
        self.t = 0.0
        self._heap: list[tuple[float, int, asyncio.Future[None]]] = []
        self._seq = 0

    def now(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._seq += 1
        heapq.heappush(self._heap, (self.t + seconds, self._seq, fut))
        await fut

    async def _settle(self) -> None:
        for _ in range(10):
            await asyncio.sleep(0)

    async def advance(self, seconds: float) -> None:
        target = self.t + seconds
        await self._settle()
        while self._heap and self._heap[0][0] <= target:
            deadline, _, fut = heapq.heappop(self._heap)
            if fut.done():
                continue
            self.t = deadline
            fut.set_result(None)
            await self._settle()
        self.t = target
        await self._settle()
