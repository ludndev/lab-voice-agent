"""Session end rules with an injected clock: no real waiting."""

from __future__ import annotations

import asyncio

import pytest

from agent_fakes import FakeClock
from voicelab.agent.lifecycle import (
    EndReason,
    LifecycleConfig,
    SessionLifecycle,
    warning_lead_s,
)


class Recorder:
    def __init__(self) -> None:
        self.ends: list[EndReason] = []
        self.warnings: list[int] = []
        self.end_delay: float = 0.0
        self.fail_end = False
        self.fail_warning = False
        self.clock: FakeClock | None = None

    async def on_end(self, reason: EndReason) -> None:
        self.ends.append(reason)
        if self.fail_end:
            raise RuntimeError("boom")
        if self.end_delay:
            await asyncio.sleep(self.end_delay)

    async def on_warning(self, seconds_left: int) -> None:
        self.warnings.append(seconds_left)
        if self.fail_warning:
            raise RuntimeError("boom")


def make(
    max_duration_s: int = 600, **config: float
) -> tuple[SessionLifecycle, FakeClock, Recorder]:
    clock, rec = FakeClock(), Recorder()
    lc = SessionLifecycle(
        LifecycleConfig(max_duration_s=max_duration_s, **config),
        on_warning=rec.on_warning,
        on_end=rec.on_end,
        clock=clock,
    )
    return lc, clock, rec


def test_warning_lead() -> None:
    assert warning_lead_s(600) == 60
    assert warning_lead_s(240) == 60
    assert warning_lead_s(120) == 30
    assert warning_lead_s(30) == 7
    assert warning_lead_s(8) == 5


async def test_nobody_joins_within_60s() -> None:
    lc, clock, rec = make()
    lc.start()
    await clock.advance(59)
    assert rec.ends == [] and not lc.is_ending
    await clock.advance(1.5)
    assert rec.ends == [EndReason.NO_HUMAN_JOINED]
    await asyncio.wait_for(lc.wait_ended(), 1)


async def test_join_cancels_the_no_join_timer() -> None:
    lc, clock, rec = make()
    lc.start()
    await clock.advance(30)
    lc.human_joined()
    await clock.advance(120)
    assert rec.ends == []
    assert lc.human_present


async def test_last_human_leaves_then_10s() -> None:
    lc, clock, rec = make()
    lc.start()
    lc.human_joined()
    await clock.advance(100)
    lc.human_left()
    await clock.advance(9.5)
    assert rec.ends == []
    await clock.advance(1)
    assert rec.ends == [EndReason.HUMAN_LEFT]


async def test_rejoin_within_grace_cancels_the_leave_timer() -> None:
    lc, clock, rec = make()
    lc.start()
    lc.human_joined()
    lc.human_left()
    await clock.advance(5)
    lc.human_joined()  # same identity reconnects
    await clock.advance(60)
    assert rec.ends == []
    lc.human_left()
    await clock.advance(10.1)
    assert rec.ends == [EndReason.HUMAN_LEFT]


async def test_left_before_ever_being_counted_is_ignored() -> None:
    lc, clock, rec = make()
    lc.start()
    lc.human_left()  # never joined: nothing to arm
    await clock.advance(30)
    assert rec.ends == []
    await clock.advance(31)
    assert rec.ends == [EndReason.NO_HUMAN_JOINED]


async def test_warning_then_end_at_max_duration() -> None:
    lc, clock, rec = make(max_duration_s=600)
    lc.start()
    await clock.advance(5)
    lc.human_joined()
    await clock.advance(539)
    assert rec.warnings == []
    await clock.advance(2)
    assert rec.warnings == [60]
    assert rec.ends == []
    await clock.advance(58)
    assert rec.ends == []
    await clock.advance(2)
    assert rec.ends == [EndReason.MAX_DURATION]


async def test_short_duration_gets_a_proportionate_warning() -> None:
    lc, clock, rec = make(max_duration_s=30)
    lc.start()
    lc.human_joined()
    await clock.advance(22.5)
    assert rec.warnings == []
    await clock.advance(1)
    assert rec.warnings == [7]
    await clock.advance(7)
    assert rec.ends == [EndReason.MAX_DURATION]


async def test_max_duration_counts_from_the_first_join_not_from_reconnections() -> None:
    lc, clock, rec = make(max_duration_s=100)
    lc.start()
    lc.human_joined()
    await clock.advance(50)
    lc.human_left()
    await clock.advance(5)
    lc.human_joined()  # reconnect: timers are NOT re-armed
    await clock.advance(46)
    assert rec.ends == [EndReason.MAX_DURATION]
    assert rec.warnings == [25]  # once


async def test_no_warning_after_the_end_was_requested() -> None:
    lc, clock, rec = make(max_duration_s=600)
    lc.start()
    lc.human_joined()
    await clock.advance(100)
    assert lc.request_end(EndReason.END_CALL) is True
    await clock.advance(1000)
    assert rec.warnings == []
    assert rec.ends == [EndReason.END_CALL]


async def test_request_end_first_reason_wins_and_is_idempotent() -> None:
    lc, clock, rec = make()
    lc.start()
    lc.human_joined()
    assert lc.request_end(EndReason.END_CALL)
    assert not lc.request_end(EndReason.MAX_DURATION)
    assert not lc.request_end(EndReason.END_CALL)
    await clock.advance(1)
    assert rec.ends == [EndReason.END_CALL]
    assert lc.end_reason is EndReason.END_CALL


async def test_end_call_and_leave_timer_race_has_one_winner() -> None:
    lc, clock, rec = make()
    lc.start()
    lc.human_joined()
    lc.human_left()
    await clock.advance(9.99)
    lc.request_end(EndReason.END_CALL)
    await clock.advance(5)
    assert rec.ends == [EndReason.END_CALL]


async def test_join_after_end_is_ignored() -> None:
    lc, clock, rec = make()
    lc.start()
    await clock.advance(61)
    assert rec.ends == [EndReason.NO_HUMAN_JOINED]
    lc.human_joined()
    lc.human_left()
    await clock.advance(1000)
    assert rec.ends == [EndReason.NO_HUMAN_JOINED]


async def test_cancelling_timers_cannot_interrupt_a_running_end_callback() -> None:
    lc, clock, rec = make()
    rec.end_delay = 0.05
    lc.start()
    lc.human_joined()
    lc.human_left()
    await clock.advance(10.1)
    assert lc.is_ending
    lc.human_joined()  # arrives while the end callback runs
    lc.stop()
    await asyncio.wait_for(lc.wait_ended(), 1)
    assert rec.ends == [EndReason.HUMAN_LEFT]


async def test_stop_cancels_everything_without_calling_the_end_callback() -> None:
    lc, clock, rec = make()
    lc.start()
    lc.human_joined()
    lc.stop()
    await clock.advance(5000)
    assert rec.ends == [] and rec.warnings == []
    await asyncio.wait_for(lc.wait_ended(), 1)


async def test_hard_stop_if_nothing_else_fires() -> None:
    # A human who stays "present" forever still ends at no_join + max_duration + margin,
    # because max_duration itself is armed; check the hard stop is the backstop when the
    # max-duration timer was never armed (human_joined never called but join flag stuck).
    lc, clock, rec = make(max_duration_s=100, no_join_timeout_s=60, hard_stop_margin_s=30)
    lc._human_present = True  # simulates a lost "left" event with no max timer armed
    lc.start()
    await clock.advance(189)
    assert rec.ends == []
    await clock.advance(2)
    assert rec.ends == [EndReason.HARD_STOP]


async def test_a_hung_end_callback_cannot_hang_the_worker() -> None:
    lc, _clock, rec = make(end_timeout_s=0.05)
    rec.end_delay = 5
    lc.start()
    lc.request_end(EndReason.END_CALL)
    await asyncio.wait_for(lc.wait_ended(), 1)
    assert rec.ends == [EndReason.END_CALL]


async def test_a_failing_end_callback_still_completes() -> None:
    lc, _clock, rec = make()
    rec.fail_end = True
    lc.start()
    lc.request_end(EndReason.END_CALL)
    await asyncio.wait_for(lc.wait_ended(), 1)


async def test_a_failing_warning_does_not_stop_the_end() -> None:
    lc, clock, rec = make(max_duration_s=100)
    rec.fail_warning = True
    lc.start()
    lc.human_joined()
    await clock.advance(101)
    assert rec.warnings == [25]
    assert rec.ends == [EndReason.MAX_DURATION]


async def test_start_twice_arms_timers_once() -> None:
    lc, clock, rec = make()
    lc.start()
    lc.start()
    await clock.advance(61)
    assert rec.ends == [EndReason.NO_HUMAN_JOINED]


@pytest.mark.parametrize("duration", [30, 60, 600, 3600])
async def test_end_is_always_at_max_duration_after_join(duration: int) -> None:
    lc, clock, rec = make(max_duration_s=duration)
    lc.start()
    lc.human_joined()
    await clock.advance(duration - 0.5)
    assert rec.ends == []
    await clock.advance(1)
    assert rec.ends == [EndReason.MAX_DURATION]


async def test_leave_rejoin_leave_again_uses_a_fresh_10s_window() -> None:
    lc, clock, rec = make()
    lc.start()
    lc.human_joined()
    lc.human_left()
    await clock.advance(4)
    lc.human_joined()
    await clock.advance(1)
    lc.human_left()  # second departure at t=5
    await clock.advance(6)  # t=11: the FIRST leave timer (t=10) must be gone
    assert rec.ends == []
    await clock.advance(4.5)  # t=15.5: second timer fires at t=15
    assert rec.ends == [EndReason.HUMAN_LEFT]
