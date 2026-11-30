"""T-022: status, agent, providers and settings routes (httpx ASGITransport, temp SQLite)."""

import io
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from voicelab.api.deps import get_db_session
from voicelab.api.health import get_livekit_probe
from voicelab.api.main import create_app
from voicelab.api.status import get_channel_status_provider
from voicelab.core.agent_profile import KNOWN_TOOLS
from voicelab.core.channel_status import ChannelStatus
from voicelab.core.config import Settings
from voicelab.core.logs import configure_logging
from voicelab.core.models import ProviderConfig, ProviderKind
from voicelab.core.providers.resolve import resolve_provider

KEY = "k" * 40
AUTH = {"Authorization": f"Bearer {KEY}"}
SECRET_LLM_KEY = "sk-llm-secret-value-123"
SECRET_TTS_KEY = "sk-tts-secret-value-456"
SLACK_BOT = "xoxb-secret-bot-token"

AGENT_BODY: dict[str, Any] = {
    "name": "Camille",
    "language": "en",
    "system_prompt": "Be brief.",
    "greeting": "Hello there.",
    "max_duration_s": 300,
    "tools": ["end_call"],
}

ALL_ROUTES = [
    ("GET", "/v1/status"),
    ("GET", "/v1/agent"),
    ("PUT", "/v1/agent"),
    ("GET", "/v1/providers"),
    ("GET", "/v1/providers/llm"),
    ("PUT", "/v1/providers/llm"),
    ("GET", "/v1/settings"),
]


class FakeChannels:
    async def statuses(self) -> list[ChannelStatus]:
        return [ChannelStatus(name="slack", connected=True, detail="socket mode")]


@pytest.fixture
def log_stream() -> io.StringIO:
    return io.StringIO()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'cfg.db'}",
        admin_api_key=KEY,
        llm_api_key=SECRET_LLM_KEY,
        tts_api_key=SECRET_TTS_KEY,
        llm_base_url="https://env-llm.example.com/v1",
        llm_model="env-model",
        tts_voice="env-voice",
        slack_bot_token=SLACK_BOT,
        slack_allowed_user_ids="U1,U2",
        livekit_public_url="wss://lk.example.com",
        transcript_retention_days=14,
    )


@pytest.fixture
async def app(settings: Settings, log_stream: io.StringIO) -> AsyncIterator[FastAPI]:
    app = create_app(settings)
    configure_logging("test", stream=log_stream)

    async def ok_probe(url: str) -> None:
        return None

    app.dependency_overrides[get_livekit_probe] = lambda: ok_probe
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=AUTH) as c:
        yield c


def assert_problem(response: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["code"] == code
    assert body["status"] == status
    assert body["type"] == f"urn:voicelab:problem:{code}"
    return body


# --- auth -------------------------------------------------------------------------------


@pytest.mark.parametrize(("method", "path"), ALL_ROUTES)
async def test_auth_required(app: FastAPI, method: str, path: str) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as anon:
        missing = await anon.request(method, path, json={})
        bad = await anon.request(method, path, json={}, headers={"Authorization": "Bearer nope"})
    assert_problem(missing, 401, "unauthorized")
    assert_problem(bad, 401, "unauthorized")


# --- status -----------------------------------------------------------------------------


async def test_status_default(client: httpx.AsyncClient) -> None:
    response = await client.get("/v1/status")
    assert response.status_code == 200
    body = response.json()
    assert body["api"]["database_ok"] is True
    assert body["api"]["version"] == "0.1.0"
    assert body["api"]["uptime_s"] >= 0
    assert body["livekit"] == {"reachable": True}
    assert body["channels"] == [{"name": "slack", "connected": None, "detail": "not_configured"}]
    assert [p["kind"] for p in body["providers"]] == ["llm", "stt", "tts"]
    by_kind = {p["kind"]: p for p in body["providers"]}
    assert by_kind["llm"]["key_present"] is True
    assert by_kind["stt"]["key_present"] is False
    assert by_kind["tts"]["key_present"] is True
    assert all(p["last_test"] is None for p in body["providers"])


async def test_status_livekit_down_and_channels(app: FastAPI, client: httpx.AsyncClient) -> None:
    async def failing_probe(url: str) -> None:
        raise ConnectionError(f"cannot reach {url} user:hunter2@host")

    app.dependency_overrides[get_livekit_probe] = lambda: failing_probe
    app.dependency_overrides[get_channel_status_provider] = lambda: FakeChannels()
    response = await client.get("/v1/status")
    assert response.status_code == 200
    body = response.json()
    assert body["livekit"] == {"reachable": False}
    assert body["channels"] == [{"name": "slack", "connected": True, "detail": "socket mode"}]
    assert "hunter2" not in response.text
    assert "livekit:7880" not in response.text


async def test_status_reports_last_test(app: FastAPI, client: httpx.AsyncClient) -> None:
    async with app.state.session_factory() as session:
        row = await session.get(ProviderConfig, "llm")
        assert row is not None
        row.last_test = {
            "ok": True,
            "latency_ms": 321,
            "at": "2026-01-01T10:00:00+00:00",
            "error": None,
            "api_key": "sk-leak",
        }
        await session.commit()
    body = (await client.get("/v1/status")).json()
    llm = body["providers"][0]["last_test"]
    assert llm["ok"] is True
    assert llm["latency_ms"] == 321
    assert "sk-leak" not in json.dumps(body)


async def test_status_database_down(app: FastAPI, client: httpx.AsyncClient) -> None:
    class Broken:
        async def execute(self, *a: Any, **k: Any) -> None:
            raise RuntimeError("db password is hunter2")

        async def get(self, *a: Any, **k: Any) -> None:
            raise RuntimeError("db password is hunter2")

    async def broken_session() -> AsyncIterator[Broken]:
        yield Broken()

    app.dependency_overrides[get_db_session] = broken_session
    response = await client.get("/v1/status")
    assert response.status_code == 200
    body = response.json()
    assert body["api"]["database_ok"] is False
    assert all(p["last_test"] is None for p in body["providers"])
    assert "hunter2" not in response.text


# --- agent ------------------------------------------------------------------------------


async def test_agent_get_default(client: httpx.AsyncClient) -> None:
    body = (await client.get("/v1/agent")).json()
    assert body["language"] == "fr"
    assert body["max_duration_s"] == 600
    assert body["tools"] == list(KNOWN_TOOLS)
    assert body["updated_at"]


async def test_agent_put_replaces_and_is_idempotent(client: httpx.AsyncClient) -> None:
    first = await client.put("/v1/agent", json=AGENT_BODY)
    assert first.status_code == 200
    second = await client.put("/v1/agent", json=AGENT_BODY)
    assert second.status_code == 200
    a, b = first.json(), second.json()
    for field in AGENT_BODY:
        assert a[field] == b[field] == AGENT_BODY[field]
    assert b["updated_at"] >= a["updated_at"]
    assert (await client.get("/v1/agent")).json()["name"] == "Camille"


async def test_agent_put_dedupes_and_strips(client: httpx.AsyncClient) -> None:
    body = {**AGENT_BODY, "name": "  Zoe  ", "tools": ["end_call", "end_call"]}
    out = (await client.put("/v1/agent", json=body)).json()
    assert out["name"] == "Zoe"
    assert out["tools"] == ["end_call"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tools", ["end_call", "launch_missiles"]),
        ("max_duration_s", 29),
        ("max_duration_s", 3601),
        ("language", "de"),
        ("name", "   "),
        ("system_prompt", ""),
        ("unknown_field", 1),
    ],
)
async def test_agent_put_validation(client: httpx.AsyncClient, field: str, value: Any) -> None:
    secret = "zzz-do-not-echo"
    body = {**AGENT_BODY, field: value}
    if isinstance(value, str) and value.strip():
        body[field] = value + secret
    response = await client.put("/v1/agent", json=body)
    problem = assert_problem(response, 422, "validation_error")
    assert problem["errors"]
    assert secret not in response.text
    assert (await client.get("/v1/agent")).json()["name"] == "Assistant"


async def test_agent_bounds_accepted(client: httpx.AsyncClient) -> None:
    for value in (30, 3600):
        response = await client.put("/v1/agent", json={**AGENT_BODY, "max_duration_s": value})
        assert response.status_code == 200


async def test_agent_put_missing_field(client: httpx.AsyncClient) -> None:
    body = {k: v for k, v in AGENT_BODY.items() if k != "greeting"}
    assert_problem(await client.put("/v1/agent", json=body), 422, "validation_error")


# --- providers --------------------------------------------------------------------------


async def test_providers_list(client: httpx.AsyncClient) -> None:
    response = await client.get("/v1/providers")
    assert response.status_code == 200
    providers = response.json()["providers"]
    assert [p["kind"] for p in providers] == ["llm", "stt", "tts"]
    llm, stt, tts = providers
    assert llm["preset"] == "cloud-start"
    assert llm["base_url"] is None
    assert llm["effective"]["base_url"] == "https://env-llm.example.com/v1"
    assert llm["effective"]["model"] == "env-model"
    assert llm["key_present"] is True
    assert stt["key_present"] is False
    assert tts["effective"]["voice"] == "env-voice"


async def test_provider_put_and_effective(client: httpx.AsyncClient) -> None:
    body = {
        "preset": "local",
        "base_url": " HTTP://Ollama:11434/v1/ ",
        "model": "qwen2.5:1.5b",
    }
    response = await client.put("/v1/providers/llm", json=body)
    assert response.status_code == 200
    out = response.json()
    assert out["preset"] == "local"
    assert out["base_url"] == "http://ollama:11434/v1"
    assert out["effective"] == {
        "base_url": "http://ollama:11434/v1",
        "model": "qwen2.5:1.5b",
        "voice": None,
    }
    assert out["key_present"] is True
    again = await client.put("/v1/providers/llm", json=body)
    assert again.status_code == 200
    assert {k: v for k, v in again.json().items() if k != "updated_at"} == {
        k: v for k, v in out.items() if k != "updated_at"
    }
    assert (await client.get("/v1/providers/llm")).json()["base_url"] == "http://ollama:11434/v1"


async def test_provider_empty_values_fall_back_to_env(client: httpx.AsyncClient) -> None:
    await client.put(
        "/v1/providers/llm",
        json={"preset": "custom", "base_url": "http://x:1/v1", "model": "m"},
    )
    out = (
        await client.put(
            "/v1/providers/llm", json={"preset": "custom", "base_url": "  ", "model": ""}
        )
    ).json()
    assert out["base_url"] is None
    assert out["model"] is None
    assert out["effective"]["base_url"] == "https://env-llm.example.com/v1"
    assert out["effective"]["model"] == "env-model"


async def test_provider_tts_voice(client: httpx.AsyncClient) -> None:
    out = (
        await client.put("/v1/providers/tts", json={"preset": "mixed", "voice": "ff_siwis"})
    ).json()
    assert out["voice"] == "ff_siwis"
    assert out["effective"]["voice"] == "ff_siwis"
    assert out["key_present"] is True


@pytest.mark.parametrize("kind", ["llm", "stt"])
async def test_provider_voice_rejected_outside_tts(client: httpx.AsyncClient, kind: str) -> None:
    response = await client.put(f"/v1/providers/{kind}", json={"preset": "custom", "voice": "v"})
    problem = assert_problem(response, 422, "validation_error")
    assert problem["errors"][0]["loc"] == ["body", "voice"]
    # An empty voice is "unset" and therefore accepted.
    ok = await client.put(f"/v1/providers/{kind}", json={"preset": "custom", "voice": ""})
    assert ok.status_code == 200


@pytest.mark.parametrize(
    "url",
    [
        "ftp://host/v1",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "//host/v1",
        "http://user:pass@host/v1",
        "http://user@host/v1",
        "http://@host/v1",
        "http://host:99999/v1",
        "http://host/v1?api_key=abc",
        "http://host/v1#frag",
        "http://",
        "http://ho st/v1",
        "not a url",
    ],
)
async def test_provider_bad_urls(client: httpx.AsyncClient, url: str) -> None:
    response = await client.put("/v1/providers/llm", json={"preset": "custom", "base_url": url})
    assert_problem(response, 422, "validation_error")
    for part in ("pass", "api_key=abc"):
        if part in url:
            assert part not in response.text


@pytest.mark.parametrize("body", [{"preset": "bogus"}, {}, {"preset": "custom", "model": 5}])
async def test_provider_bad_body(client: httpx.AsyncClient, body: dict[str, Any]) -> None:
    assert_problem(await client.put("/v1/providers/llm", json=body), 422, "validation_error")


@pytest.mark.parametrize("field", ["api_key", "apiKey", "key", "token"])
async def test_provider_rejects_api_key_field(client: httpx.AsyncClient, field: str) -> None:
    response = await client.put(
        "/v1/providers/llm", json={"preset": "custom", field: "sk-should-not-be-here"}
    )
    assert_problem(response, 422, "validation_error")
    assert "sk-should-not-be-here" not in response.text


@pytest.mark.parametrize("method", ["GET", "PUT"])
async def test_provider_unknown_kind(client: httpx.AsyncClient, method: str) -> None:
    response = await client.request(method, "/v1/providers/video", json={"preset": "custom"})
    assert response.status_code in (404, 422)
    assert response.headers["content-type"].startswith("application/problem+json")


# --- settings ---------------------------------------------------------------------------


async def test_settings(client: httpx.AsyncClient) -> None:
    response = await client.get("/v1/settings")
    assert response.status_code == 200
    assert response.json() == {
        "app_version": "0.1.0",
        "app_env": "dev",
        "public_base_url": "http://localhost:8000",
        "livekit_public_url": "wss://lk.example.com",
        "transcript_retention_days": 14,
        "channel_allowlist": ["U1", "U2"],
        "slack": {"bot_token": True, "app_token": False, "signing_secret": False},
    }


async def test_settings_strips_userinfo(tmp_path: Path) -> None:
    s = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url=f"sqlite+aiosqlite:///{tmp_path / 's.db'}",
        admin_api_key=KEY,
        public_base_url="https://bob:hunter2@voice.example.com",
    )
    app = create_app(s)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test", headers=AUTH
        ) as c:
            response = await c.get("/v1/settings")
    assert response.json()["public_base_url"] == "https://voice.example.com"
    assert "hunter2" not in response.text


# --- no secret anywhere -----------------------------------------------------------------


async def test_no_secret_in_responses_or_logs(
    client: httpx.AsyncClient, log_stream: io.StringIO, settings: Settings
) -> None:
    await client.put("/v1/agent", json=AGENT_BODY)
    await client.put("/v1/providers/tts", json={"preset": "custom", "voice": "v"})
    await client.put("/v1/providers/llm", json={"preset": "custom", "api_key": SECRET_LLM_KEY})
    texts = []
    for _, path in ALL_ROUTES:
        texts.append((await client.get(path)).text)
    texts.append((await client.get("/v1/providers/tts")).text)
    blob = "\n".join(texts) + log_stream.getvalue()
    for secret in (SECRET_LLM_KEY, SECRET_TTS_KEY, SLACK_BOT, KEY):
        assert secret not in blob
    assert "api_key" not in "\n".join(texts)


# --- no caching -------------------------------------------------------------------------


async def test_changes_visible_to_a_fresh_session(app: FastAPI, client: httpx.AsyncClient) -> None:
    from voicelab.core.models import AgentProfile

    await client.put("/v1/providers/llm", json={"preset": "custom", "model": "model-v2"})
    await client.put("/v1/agent", json={**AGENT_BODY, "system_prompt": "New prompt."})
    # What the agent worker does at the start of a call: a new session, no shared cache.
    async with app.state.session_factory() as session:
        row = await session.get(ProviderConfig, ProviderKind.LLM.value)
        resolved = resolve_provider(ProviderKind.LLM, row, app.state.settings)
        profile = await session.get(AgentProfile, "default")
    assert resolved.model == "model-v2"
    assert profile is not None
    assert profile.system_prompt == "New prompt."
    await client.put("/v1/providers/llm", json={"preset": "custom", "model": "model-v3"})
    assert (await client.get("/v1/providers/llm")).json()["effective"]["model"] == "model-v3"


# --- openapi ----------------------------------------------------------------------------


async def test_openapi_operations(client: httpx.AsyncClient) -> None:
    schema = (await client.get("/openapi.json")).json()
    expected = {
        "getStatus": ("get", "/v1/status"),
        "getAgent": ("get", "/v1/agent"),
        "updateAgent": ("put", "/v1/agent"),
        "listProviders": ("get", "/v1/providers"),
        "getProvider": ("get", "/v1/providers/{kind}"),
        "updateProvider": ("put", "/v1/providers/{kind}"),
        "getSettings": ("get", "/v1/settings"),
    }
    seen: list[str] = []
    for path, item in schema["paths"].items():
        for method, op in item.items():
            seen.append(op["operationId"])
            if op["operationId"] in expected:
                assert (method, path) == expected[op["operationId"]]
                assert op["summary"]
                assert op["tags"]
                assert {"401", "422"} <= set(op["responses"])
                for code in ("401", "422"):
                    assert "application/problem+json" in op["responses"][code]["content"]
    for op_id in expected:
        assert seen.count(op_id) == 1
    assert len(seen) == len(set(seen))
    # No api key field in any request or response model.
    for name in ("AgentProfileIn", "ProviderIn", "ProviderOut"):
        assert "api_key" not in schema["components"]["schemas"][name]["properties"]
    assert schema["components"]["schemas"]["ProviderOut"]["examples"]
