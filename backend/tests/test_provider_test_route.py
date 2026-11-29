"""T-024: POST /v1/providers/{kind}/test (mocked provider, temp SQLite, no network)."""

import asyncio
import io
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

from voicelab.api.health import get_livekit_probe
from voicelab.api.main import create_app
from voicelab.api.providers import get_probe_client
from voicelab.core.config import Settings
from voicelab.core.logs import configure_logging
from voicelab.core.models import ProviderConfig
from voicelab.core.providers.probe import is_probe_running

KEY = "k" * 40
AUTH = {"Authorization": f"Bearer {KEY}"}
LLM_KEY = "".join(["fake", "-llm-", "key-", "111222333"])
TTS_KEY = "".join(["fake", "-tts-", "key-", "444555666"])

SSE = 'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\ndata: [DONE]\n\n'


class Provider:
    """Mutable fake provider: tests swap `respond` and read `requests`."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.respond: Callable[[httpx.Request], httpx.Response] = self.default

    def default(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/chat/completions"):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=SSE)
        if path.endswith("/audio/transcriptions"):
            return httpx.Response(200, json={"text": ""})
        return httpx.Response(200, headers={"content-type": "audio/pcm"}, content=b"\x00" * 100)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.respond(request)


@pytest.fixture
def provider() -> Provider:
    return Provider()


@pytest.fixture
def log_stream() -> io.StringIO:
    return io.StringIO()


@pytest.fixture
async def app(
    tmp_path: Path, provider: Provider, log_stream: io.StringIO
) -> AsyncIterator[FastAPI]:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url=f"sqlite+aiosqlite:///{tmp_path / 't.db'}",
        admin_api_key=KEY,
        llm_api_key=LLM_KEY,
        tts_api_key=TTS_KEY,
        llm_base_url="http://llm.test/v1",
        llm_model="llm-m",
        stt_base_url="http://stt.test",
        stt_model="stt-m",
        tts_base_url="http://tts.test/v1/",
        tts_model="tts-m",
        tts_voice="ff_siwis",
    )
    app = create_app(settings)
    configure_logging("test", stream=log_stream)

    async def ok_probe(url: str) -> None:
        return None

    async def client_dep() -> AsyncIterator[httpx.AsyncClient]:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(provider.handler), follow_redirects=False
        ) as c:
            yield c

    app.dependency_overrides[get_livekit_probe] = lambda: ok_probe
    app.dependency_overrides[get_probe_client] = client_dep
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=AUTH) as c:
        yield c


async def test_requires_auth_and_valid_kind(app: FastAPI, client: httpx.AsyncClient) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as anon:
        response = await anon.post("/v1/providers/llm/test")
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    bad = await client.post("/v1/providers/nope/test")
    assert bad.status_code == 422
    assert bad.json()["code"] == "validation_error"


@pytest.mark.parametrize("kind", ["llm", "stt", "tts"])
async def test_success_is_persisted_and_visible(
    kind: str, client: httpx.AsyncClient, provider: Provider, app: FastAPI
) -> None:
    response = await client.post(f"/v1/providers/{kind}/test")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["error"] is None
    assert isinstance(body["latency_ms"], int)
    assert body["at"].endswith(("Z", "+00:00"))

    listed = {p["kind"]: p for p in (await client.get("/v1/providers")).json()["providers"]}
    assert listed[kind]["last_test"]["ok"] is True
    assert listed[kind]["last_test"]["at"] == body["at"]
    one = (await client.get(f"/v1/providers/{kind}")).json()
    assert one["last_test"]["latency_ms"] == body["latency_ms"]
    status = {p["kind"]: p for p in (await client.get("/v1/status")).json()["providers"]}
    assert status[kind]["last_test"]["ok"] is True

    async with app.state.session_factory() as session:
        row = await session.get(ProviderConfig, kind)
        assert row is not None
        assert row.last_test is not None
        assert set(row.last_test) == {
            "ok",
            "latency_ms",
            "first_byte_ms",
            "at",
            "error",
            "detail",
        }
    # Never configured through PUT: the row is created with the read-view default preset.
    assert one["preset"] == "cloud-start"
    assert one["updated_at"] is not None


async def test_urls_keys_and_models_come_from_effective_config(
    client: httpx.AsyncClient, provider: Provider
) -> None:
    for kind in ("llm", "stt", "tts"):
        await client.post(f"/v1/providers/{kind}/test")
    llm, stt, tts = provider.requests
    assert str(llm.url) == "http://llm.test/v1/chat/completions"
    assert str(stt.url) == "http://stt.test/audio/transcriptions"
    assert str(tts.url) == "http://tts.test/v1/audio/speech"
    assert llm.headers["authorization"] == f"Bearer {LLM_KEY}"
    assert "authorization" not in stt.headers  # STT_API_KEY unset: still called
    assert tts.headers["authorization"] == f"Bearer {TTS_KEY}"


async def test_database_override_wins_and_updated_at_is_kept(
    client: httpx.AsyncClient, provider: Provider
) -> None:
    put = await client.put(
        "/v1/providers/llm",
        json={"preset": "local", "base_url": "http://ollama:11434/v1", "model": "qwen"},
    )
    before = put.json()["updated_at"]
    await client.post("/v1/providers/llm/test")
    assert str(provider.requests[0].url) == "http://ollama:11434/v1/chat/completions"
    after = (await client.get("/v1/providers/llm")).json()
    assert after["updated_at"] == before
    assert after["last_test"]["ok"] is True
    assert after["preset"] == "local"


async def test_provider_failure_is_200_ok_false_and_sanitised(
    client: httpx.AsyncClient, provider: Provider, log_stream: io.StringIO
) -> None:
    provider.respond = lambda r: httpx.Response(
        401, json={"error": f"invalid key {r.headers['authorization']}"}
    )
    response = await client.post("/v1/providers/llm/test")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["error"] == "HTTP 401 Unauthorized"
    stored = (await client.get("/v1/providers/llm")).json()["last_test"]
    assert stored["ok"] is False
    assert stored["error"] == "HTTP 401 Unauthorized"
    everything = response.text + str((await client.get("/v1/status")).text) + log_stream.getvalue()
    assert LLM_KEY not in everything
    assert TTS_KEY not in everything


async def test_connection_refused_and_timeout(
    client: httpx.AsyncClient, provider: Provider
) -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    provider.respond = refused
    body = (await client.post("/v1/providers/tts/test")).json()
    assert (body["ok"], body["error"]) == (False, "connection failed")

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    provider.respond = slow
    body = (await client.post("/v1/providers/stt/test")).json()
    assert (body["ok"], body["error"]) == (False, "timeout")


async def test_concurrent_probe_of_same_kind_gets_409(
    client: httpx.AsyncClient, provider: Provider
) -> None:
    release = asyncio.Event()
    gate = asyncio.Event()
    async_handler_calls = 0

    def default(request: httpx.Request) -> httpx.Response:
        return Provider().default(request)

    class Blocking(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            nonlocal async_handler_calls
            async_handler_calls += 1
            gate.set()
            await release.wait()
            yield SSE.encode()

    provider.respond = lambda r: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=Blocking()
    )
    first = asyncio.create_task(client.post("/v1/providers/llm/test"))
    await asyncio.wait_for(gate.wait(), 5)
    assert is_probe_running("llm")
    second = await client.post("/v1/providers/llm/test")
    assert second.status_code == 409
    assert second.headers["content-type"].startswith("application/problem+json")
    assert second.json()["code"] == "conflict"
    # Another kind is not blocked.
    provider.respond = default
    other = await client.post("/v1/providers/tts/test")
    assert other.status_code == 200
    release.set()
    done = await first
    assert done.status_code == 200
    assert done.json()["ok"] is True
    assert async_handler_calls == 1


async def test_float_latency_stored_is_read(app: FastAPI, client: httpx.AsyncClient) -> None:
    async with app.state.session_factory() as session:
        row = await session.get(ProviderConfig, "stt")
        assert row is not None
        row.last_test = {"ok": True, "latency_ms": 12.4, "at": None}
        await session.commit()
    body = (await client.get("/v1/providers/stt")).json()
    assert body["last_test"]["latency_ms"] == 12


@pytest.mark.parametrize("stored", ['["junk"]', '"junk"', "42"])
async def test_non_dict_stored_last_test_loads_and_api_works(
    app: FastAPI, client: httpx.AsyncClient, stored: str
) -> None:
    async with app.state.session_factory() as session:
        await session.execute(
            text("UPDATE provider_config SET last_test = :v WHERE kind = 'stt'"), {"v": stored}
        )
        await session.commit()
    assert (await client.get("/v1/providers/stt")).json()["last_test"] is None
    assert (await client.get("/v1/providers")).status_code == 200
    assert (await client.get("/v1/status")).status_code == 200
    assert (await client.put("/v1/providers/stt", json={"preset": "custom"})).status_code == 200
    assert (await client.post("/v1/providers/stt/test")).json()["ok"] is True
    assert (await client.get("/v1/providers/stt")).json()["last_test"]["ok"] is True


async def test_result_not_stored_if_configuration_changed_meanwhile(
    client: httpx.AsyncClient, provider: Provider
) -> None:
    release = asyncio.Event()
    gate = asyncio.Event()

    class Blocking(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            gate.set()
            await release.wait()
            yield SSE.encode()

    provider.respond = lambda r: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=Blocking()
    )
    task = asyncio.create_task(client.post("/v1/providers/llm/test"))
    await asyncio.wait_for(gate.wait(), 5)
    put = await client.put(
        "/v1/providers/llm", json={"preset": "local", "base_url": "http://other.test/v1"}
    )
    assert put.status_code == 200
    release.set()
    body = (await task).json()
    assert body["ok"] is True
    assert "configuration changed during the test" in body["detail"]
    assert (await client.get("/v1/providers/llm")).json()["last_test"] is None


async def test_probe_client_ignores_proxy_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    async with asynccontextmanager(get_probe_client)() as probe_client:
        assert not probe_client._mounts  # pyright: ignore[reportPrivateUsage]
        assert probe_client.follow_redirects is False
