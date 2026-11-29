"""Job metadata validation (offline). The golden dict is the shape the API sends (T-039)."""

from __future__ import annotations

import copy
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from livekit_fakes import FakeLiveKit, make_settings
from voicelab.agent.metadata import MetadataError, parse_job_metadata
from voicelab.core.db import create_engine, create_session_factory
from voicelab.core.models import Base, Call
from voicelab.core.seed import seed_defaults
from voicelab.core.services.livekit import MAX_DISPATCH_METADATA_BYTES, LiveKitRoomManager


def _endpoint(voice: str | None = None) -> dict[str, Any]:
    return {
        "preset": "cloud-start",
        "base_url": "https://llm.example.org/v1",
        "model": "m",
        "voice": voice,
        "has_key": True,
    }


GOLDEN: dict[str, Any] = {
    "version": 1,
    "call_id": "01JABCDEF0123456789ABCDEFG",
    "reason": "Rappeler le client",
    "language": "fr",
    "agent": {
        "system_prompt": "Tu es un assistant.",
        "greeting": "Bonjour",
        "max_duration_s": 600,
        "tools": ["end_call", "get_current_time"],
    },
    "providers": {
        "version": 1,
        "language": "fr",
        "llm": _endpoint(),
        "stt": _endpoint(),
        "tts": _endpoint("v1"),
    },
}


def meta(**changes: Any) -> str:
    data = copy.deepcopy(GOLDEN)
    for key, value in changes.items():
        data[key] = value
    return json.dumps(data)


def test_valid_metadata() -> None:
    parsed = parse_job_metadata(meta())
    assert parsed.call_id == GOLDEN["call_id"]
    assert parsed.reason == "Rappeler le client"
    assert parsed.language == "fr"
    assert parsed.agent.max_duration_s == 600
    assert parsed.agent.tools == ("end_call", "get_current_time")
    assert parsed.providers.tts.voice == "v1"


def test_reason_may_be_null() -> None:
    assert parse_job_metadata(meta(reason=None)).reason is None


@pytest.mark.parametrize("raw", [None, "", "   ", "not json", "[]", "3", '"x"', "{"])
def test_empty_or_not_an_object(raw: str | None) -> None:
    with pytest.raises(MetadataError):
        parse_job_metadata(raw)


@pytest.mark.parametrize(
    "missing", ["version", "call_id", "reason", "language", "agent", "providers"]
)
def test_missing_top_level_field(missing: str) -> None:
    data = copy.deepcopy(GOLDEN)
    del data[missing]
    with pytest.raises(MetadataError):
        parse_job_metadata(json.dumps(data))


@pytest.mark.parametrize("missing", ["system_prompt", "greeting", "max_duration_s", "tools"])
def test_missing_agent_field(missing: str) -> None:
    data = copy.deepcopy(GOLDEN)
    del data["agent"][missing]
    with pytest.raises(MetadataError):
        parse_job_metadata(json.dumps(data))


def test_extra_fields_are_refused_without_echo() -> None:
    data = copy.deepcopy(GOLDEN)
    data["sneaky-field-name"] = 1
    with pytest.raises(MetadataError) as exc:
        parse_job_metadata(json.dumps(data))
    assert "sneaky" not in str(exc.value)
    data = copy.deepcopy(GOLDEN)
    data["agent"]["extra"] = True
    with pytest.raises(MetadataError):
        parse_job_metadata(json.dumps(data))


@pytest.mark.parametrize(
    "path",
    [("llm",), ("stt",), ("tts",)],
)
def test_api_key_in_providers_is_rejected_and_not_echoed(path: tuple[str, ...]) -> None:
    secret = "-".join(["sk", "z" * 20])
    data = copy.deepcopy(GOLDEN)
    data["providers"][path[0]]["api_key"] = secret
    with pytest.raises(MetadataError) as exc:
        parse_job_metadata(json.dumps(data))
    assert secret not in str(exc.value)
    data = copy.deepcopy(GOLDEN)
    data["api_key"] = secret
    with pytest.raises(MetadataError) as exc:
        parse_job_metadata(json.dumps(data))
    assert secret not in str(exc.value)


@pytest.mark.parametrize(
    "field,value",
    [
        ("version", 2),
        ("version", "1"),
        ("version", True),
        ("call_id", ""),
        ("call_id", "x" * 65),
        ("call_id", "bad id!"),
        ("call_id", 5),
        ("language", "de"),
        ("language", None),
        ("reason", "x" * 1001),
        ("reason", 5),
    ],
)
def test_bad_top_level_values(field: str, value: Any) -> None:
    with pytest.raises(MetadataError):
        parse_job_metadata(meta(**{field: value}))


@pytest.mark.parametrize(
    "field,value",
    [
        ("system_prompt", ""),
        ("system_prompt", "x" * 20001),
        ("greeting", "x" * 1001),
        ("max_duration_s", 29),
        ("max_duration_s", 3601),
        ("max_duration_s", "600"),
        ("max_duration_s", 600.5),
        ("tools", "end_call"),
        ("tools", [""]),
        ("tools", ["x" * 65]),
        ("tools", [f"t{i}" for i in range(33)]),
        ("tools", [1]),
    ],
)
def test_bad_agent_values(field: str, value: Any) -> None:
    data = copy.deepcopy(GOLDEN)
    data["agent"][field] = value
    with pytest.raises(MetadataError):
        parse_job_metadata(json.dumps(data))


def test_unknown_tool_names_are_kept_for_the_registry_to_ignore() -> None:
    data = copy.deepcopy(GOLDEN)
    data["agent"]["tools"] = ["end_call", "launch_missiles"]
    assert parse_job_metadata(json.dumps(data)).agent.tools == ("end_call", "launch_missiles")


def test_oversized_metadata() -> None:
    with pytest.raises(MetadataError, match="too large"):
        parse_job_metadata(" " * (MAX_DISPATCH_METADATA_BYTES + 1))


def test_unknown_preset_and_bad_provider_url() -> None:
    data = copy.deepcopy(GOLDEN)
    data["providers"]["llm"]["preset"] = "nope"
    with pytest.raises(MetadataError):
        parse_job_metadata(json.dumps(data))
    data = copy.deepcopy(GOLDEN)
    data["providers"]["llm"]["base_url"] = "ftp://x/y"
    with pytest.raises(MetadataError):
        parse_job_metadata(json.dumps(data))


def test_language_must_match_between_agent_and_providers() -> None:
    data = copy.deepcopy(GOLDEN)
    data["providers"]["language"] = "en"
    with pytest.raises(MetadataError, match="language differs"):
        parse_job_metadata(json.dumps(data))


def test_voice_on_non_tts_endpoint_is_rejected() -> None:
    data = copy.deepcopy(GOLDEN)
    data["providers"]["llm"]["voice"] = "v"
    with pytest.raises(MetadataError):
        parse_job_metadata(json.dumps(data))


def test_deeply_nested_json_is_a_metadata_error() -> None:
    with pytest.raises(MetadataError):
        parse_job_metadata("[" * 100000)


# --- the real API output is accepted -------------------------------------------------------


@pytest.fixture
async def factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'm.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    f = create_session_factory(engine)
    async with f() as s:
        await seed_defaults(s)
    yield f
    await engine.dispose()


async def test_metadata_built_by_the_api_is_accepted(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with factory() as s, s.begin():
        call = Call(channel="web", channel_user_id="U1", room_name="call-x", reason="  a\nb ")
        s.add(call)
        await s.flush()
        call.room_name = f"call-{call.id}"
    fake = FakeLiveKit()
    await LiveKitRoomManager(fake, factory, make_settings()).dispatch_agent(call.room_name, call.id)
    parsed = parse_job_metadata(fake.dispatches[0]["metadata"])
    assert parsed.call_id == call.id
    assert parsed.reason == "a b"
    assert parsed.language == "fr"
    assert set(parsed.agent.tools) == {"end_call", "get_current_time"}
