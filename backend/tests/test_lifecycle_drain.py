"""Regression: `CallLifecycle.drain()` spun forever on a finished task still in `_background`.

On Python 3.12, awaiting `gather()` of tasks that are already done never yields to the event
loop. The old `while self._background: await gather(...)` therefore froze the whole process when
a finished task's done-callback had not discarded it yet. A frozen loop cannot be interrupted by
`wait_for` or a pytest timeout, so the scenario runs in a child process with a hard guard."""

from __future__ import annotations

import subprocess
import sys
import textwrap

SCRIPT = textwrap.dedent(
    """
    import asyncio
    from voicelab.core.services.lifecycle import CallLifecycle

    async def main() -> None:
        lc = CallLifecycle(None, None, None)  # type: ignore[arg-type]

        async def noop() -> None:
            return None

        task = asyncio.create_task(noop())
        await task  # finished; its done-callback (discard) has NOT been registered: stuck entry
        lc._background.add(task)  # type: ignore[arg-type]
        await asyncio.wait_for(lc.drain(), timeout=5)
        print("drained")

    asyncio.run(main())
    """
)


def test_drain_ignores_finished_tasks_and_never_spins() -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", SCRIPT], capture_output=True, text=True, timeout=10, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "drained" in result.stdout


async def test_drain_is_bounded_when_a_task_never_ends() -> None:
    import asyncio

    from voicelab.core.services.lifecycle import CallLifecycle

    lc = CallLifecycle(None, None, None)  # type: ignore[arg-type]
    never = asyncio.Event()
    task = asyncio.create_task(never.wait())
    lc._background.add(task)  # type: ignore[arg-type]
    try:
        await asyncio.wait_for(lc.drain(timeout=0.05), timeout=2)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
