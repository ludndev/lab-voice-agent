"""Opt-in test against a real LiveKit server (skipped unless LIVEKIT_TEST_URL is set).

    LIVEKIT_TEST_URL=ws://localhost:7880 LIVEKIT_TEST_API_KEY=... LIVEKIT_TEST_API_SECRET=... \
        uv run pytest tests/test_livekit_server.py

Passes against the pinned server (livekit/livekit-server v1.13.11).
Uses the client and manager of `voicelab.core.services.livekit` only: no agent worker needed.
"""

import os
import uuid

import pytest

from voicelab.core.services.livekit import (
    ROOM_MAX_PARTICIPANTS,
    LiveKitNotFound,
    RealLiveKitClient,
)

URL = os.environ.get("LIVEKIT_TEST_URL")
KEY = os.environ.get("LIVEKIT_TEST_API_KEY", "")
SECRET = os.environ.get("LIVEKIT_TEST_API_SECRET", "")

pytestmark = pytest.mark.skipif(not URL, reason="LIVEKIT_TEST_URL is not set")


async def test_room_lifecycle_against_a_real_server() -> None:
    assert URL
    client = RealLiveKitClient(URL, KEY, SECRET)
    name = f"call-test-{uuid.uuid4().hex[:12]}"
    try:
        await client.create_room(
            name=name,
            empty_timeout=30,
            departure_timeout=10,
            max_participants=ROOM_MAX_PARTICIPANTS,
        )
        assert await client.list_room_names([name]) == {name}
        await client.create_dispatch(room=name, agent_name="voice-agent", metadata='{"t":1}')
        await client.delete_room(name)
        assert await client.list_room_names([name]) == set()
        with pytest.raises(LiveKitNotFound):
            await client.delete_room(name)
    finally:
        await client.aclose()
