"""Shared fakes for the LiveKit tests: an in-memory `LiveKitClient` and test settings."""

from collections.abc import Sequence
from typing import Any

from voicelab.core.config import Settings
from voicelab.core.services.livekit import LiveKitNotFound

# Fabricated at runtime: no credential-shaped literal in the repository.
LK_KEY = "lk" + "key" + "x" * 6
LK_SECRET = "".join(["s", "3", "c"]) * 14
LLM_KEY = "-".join(["llm", "k" * 12, "marker"])
STT_KEY = "-".join(["stt", "k" * 12, "marker"])
TTS_KEY = "-".join(["tts", "k" * 12, "marker"])


def make_settings(**kw: Any) -> Settings:
    base: dict[str, Any] = {
        "livekit_url": "ws://livekit.test:7880",
        "livekit_api_key": LK_KEY,
        "livekit_api_secret": LK_SECRET,
        "llm_base_url": "https://llm.example.org/v1",
        "llm_model": "llm-model",
        "llm_api_key": LLM_KEY,
        "stt_base_url": "https://stt.example.org/v1",
        "stt_model": "stt-model",
        "stt_api_key": STT_KEY,
        "tts_base_url": "https://tts.example.org/v1",
        "tts_model": "tts-model",
        "tts_voice": "voice-1",
        "tts_api_key": TTS_KEY,
    }
    return Settings(_env_file=None, **{**base, **kw})  # type: ignore[call-arg]


class FakeLiveKit:
    """In-memory LiveKitClient. `fail` maps an operation to the exception it raises."""

    def __init__(self) -> None:
        self.rooms: dict[str, dict[str, int]] = {}
        self.deleted: list[str] = []
        self.dispatches: list[dict[str, str]] = []
        self.fail: dict[str, Exception] = {}
        self.closed = False

    def _maybe_fail(self, op: str) -> None:
        if op in self.fail:
            raise self.fail[op]

    async def create_room(
        self, *, name: str, empty_timeout: int, departure_timeout: int, max_participants: int
    ) -> None:
        self._maybe_fail("create_room")
        self.rooms[name] = {
            "empty_timeout": empty_timeout,
            "departure_timeout": departure_timeout,
            "max_participants": max_participants,
        }

    async def delete_room(self, name: str) -> None:
        self._maybe_fail("delete_room")
        self.deleted.append(name)
        if name not in self.rooms:
            raise LiveKitNotFound("delete_room", code="not_found", status=404)
        del self.rooms[name]

    async def list_room_names(self, names: Sequence[str]) -> set[str]:
        self._maybe_fail("list_rooms")
        return {n for n in names if n in self.rooms} if names else set(self.rooms)

    async def create_dispatch(self, *, room: str, agent_name: str, metadata: str) -> str:
        self._maybe_fail("create_dispatch")
        self.dispatches.append({"room": room, "agent_name": agent_name, "metadata": metadata})
        return f"AD_{len(self.dispatches)}"

    async def aclose(self) -> None:
        self.closed = True
