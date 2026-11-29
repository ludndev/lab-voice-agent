"""T-024: provider probes against mocked HTTP endpoints (httpx.MockTransport, no network)."""

import asyncio
import gzip
import io
import json
import wave
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest

from voicelab.core.providers import probe as probe_mod
from voicelab.core.providers.probe import (
    MAX_AUDIO_BYTES,
    ProbeBusy,
    build_sample_wav,
    is_probe_running,
    probe_provider,
)
from voicelab.core.providers.resolve import ResolvedProvider
from voicelab.core.providers.results import ProviderTestResult, parse_last_test

# Fabricated at runtime: never a literal that looks like a real credential.
KEY = "".join(["fake", "-provider-", "key-", "0123456789"])
BASE = "http://provider.test/v1"

Handler = Callable[[httpx.Request], Any]


def make_client(handler: Handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)


def resolved(
    base_url: str | None = BASE, model: str | None = "m1", voice: str | None = "v1"
) -> ResolvedProvider:
    return ResolvedProvider(base_url=base_url, model=model, voice=voice)


SSE = (
    'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n'
    'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'
    "data: [DONE]\n\n"
)


def sse_response(body: str = SSE) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)


# --- wav ---------------------------------------------------------------------------------


def test_sample_wav_is_valid() -> None:
    data = build_sample_wav()
    with wave.open(io.BytesIO(data), "rb") as w:
        assert w.getnchannels() == 1
        assert w.getsampwidth() == 2
        assert w.getframerate() == 16000
        assert w.getnframes() == 8000
        assert any(w.readframes(100))  # a tone, not silence


# --- llm ---------------------------------------------------------------------------------


async def test_llm_success_streaming() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return sse_response()

    async with make_client(handler) as client:
        result = await probe_provider("llm", resolved(), KEY, client=client)
    assert result.ok is True
    assert result.error is None
    assert result.latency_ms is not None
    assert result.first_byte_ms is not None
    assert result.at is not None
    request = seen[0]
    assert request.url.path == "/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    payload = json.loads(request.content)
    assert payload["model"] == "m1"
    assert payload["max_tokens"] <= 16
    assert payload["stream"] is True
    assert KEY not in result.model_dump_json()


async def test_llm_non_streaming_json_accepted() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "Hi"}}]})

    async with make_client(handler) as client:
        result = await probe_provider("llm", resolved(), KEY, client=client)
    assert result.ok is True
    assert result.first_byte_ms is None


async def test_llm_malformed_json_and_stream() -> None:
    def bad_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "application/json"}, content="{nope")

    async with make_client(bad_json) as client:
        result = await probe_provider("llm", resolved(), KEY, client=client)
    assert (result.ok, result.error) == (False, "malformed JSON response")

    async with make_client(lambda r: sse_response("data: {broken\n\n")) as client:
        result = await probe_provider("llm", resolved(), KEY, client=client)
    assert (result.ok, result.error) == (False, "malformed stream event")

    async with make_client(lambda r: sse_response("")) as client:
        result = await probe_provider("llm", resolved(), KEY, client=client)
    assert result.ok is False


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, "HTTP 401 Unauthorized"), (500, "HTTP 500 Internal Server Error"), (429, "HTTP 429")],
)
async def test_http_errors_are_sanitised(status: int, expected: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        # The provider echoes the credential and the URL in its error body.
        return httpx.Response(
            status, json={"error": {"message": f"bad key {KEY} for {request.url}"}}
        )

    for kind in ("llm", "stt", "tts"):
        async with make_client(handler) as client:
            result = await probe_provider(kind, resolved(), KEY, client=client)
        assert result.ok is False
        assert result.error is not None
        assert result.error.startswith(expected)
        dumped = result.model_dump_json()
        assert KEY not in dumped
        assert "provider.test" not in dumped
        assert "bad key" not in dumped


async def test_timeout_connection_refused_and_unexpected() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timed out {KEY}")

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused http://user:{KEY}@host")

    def other(request: httpx.Request) -> httpx.Response:
        raise httpx.DecodingError(f"boom {KEY}")

    def bug(request: httpx.Request) -> httpx.Response:
        raise RuntimeError(f"bug {KEY}")

    expected = [
        (timeout, "timeout"),
        (refused, "connection failed"),
        (other, "network error (DecodingError)"),
        (bug, "unexpected error (RuntimeError)"),
    ]
    for handler, message in expected:
        async with make_client(handler) as client:
            result = await probe_provider("llm", resolved(), KEY, client=client)
        assert (result.ok, result.error) == (False, message)
        assert KEY not in result.model_dump_json()


async def test_total_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(probe_mod, "TOTAL_TIMEOUT_S", 0.05)

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            await asyncio.sleep(5)
            yield b"x"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=Slow())

    async with make_client(handler) as client:
        result = await probe_provider("tts", resolved(), KEY, client=client)
    assert (result.ok, result.error) == (False, "timeout")


# --- key handling, config, urls --------------------------------------------------------


async def test_no_key_still_calls_without_authorization() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return sse_response()

    async with make_client(handler) as client:
        result = await probe_provider("llm", resolved(), None, client=client)
    assert result.ok is True
    assert "authorization" not in seen[0].headers
    assert result.detail is not None
    assert "key absent" in result.detail


async def test_missing_configuration_makes_no_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    async with make_client(handler) as client:
        no_url = await probe_provider("llm", resolved(base_url=None), KEY, client=client)
        bad_url = await probe_provider("llm", resolved(base_url="ftp://x"), KEY, client=client)
        no_model = await probe_provider("llm", resolved(model=None), KEY, client=client)
        no_voice = await probe_provider("tts", resolved(voice=None), KEY, client=client)
    assert all(not r.ok and r.error for r in (no_url, bad_url, no_model, no_voice))


@pytest.mark.parametrize(
    ("base", "path"),
    [
        ("http://h/v1", "/v1/chat/completions"),
        ("http://h/v1/", "/v1/chat/completions"),
        ("http://h", "/chat/completions"),
        ("http://h/", "/chat/completions"),
        ("http://h/api/v1//", "/api/v1/chat/completions"),
    ],
)
async def test_base_url_joining(base: str, path: str) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return sse_response()

    async with make_client(handler) as client:
        await probe_provider("llm", resolved(base_url=base), KEY, client=client)
    assert seen == [path]


async def test_redirect_is_not_followed_and_key_not_forwarded() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(307, headers={"location": "http://evil.test/steal"})

    async with make_client(handler) as client:
        result = await probe_provider("llm", resolved(), KEY, client=client)
    assert len(seen) == 1
    assert result.ok is False
    assert result.error == "HTTP 307 Temporary Redirect (redirect not followed)"
    assert "evil.test" not in result.model_dump_json()


# --- stt ---------------------------------------------------------------------------------


async def test_stt_success_empty_transcript_is_fine() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"text": ""})

    async with make_client(handler) as client:
        result = await probe_provider("stt", resolved(), KEY, client=client)
    assert result.ok is True
    assert result.detail is not None
    assert "empty transcript" in result.detail
    request = seen[0]
    assert request.url.path == "/v1/audio/transcriptions"
    assert request.headers["content-type"].startswith("multipart/form-data")
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = request.content
    assert b'name="model"' in body and b"m1" in body
    assert b'name="file"' in body and b"RIFF" in body


async def test_stt_plain_text_and_failures() -> None:
    async with make_client(lambda r: httpx.Response(200, text="bonjour")) as client:
        result = await probe_provider("stt", resolved(), KEY, client=client)
    assert result.ok is True

    bad = httpx.Response(200, headers={"content-type": "application/json"}, content="{x")
    async with make_client(lambda r: bad) as client:
        result = await probe_provider("stt", resolved(), KEY, client=client)
    assert (result.ok, result.error) == (False, "malformed JSON response")

    async with make_client(lambda r: httpx.Response(200, json=["no"])) as client:
        result = await probe_provider("stt", resolved(), KEY, client=client)
    assert (result.ok, result.error) == (False, "unexpected response format")


async def test_stt_oversized_body_is_refused() -> None:
    big = b"a" * (probe_mod.MAX_BODY_BYTES + 1)
    async with make_client(lambda r: httpx.Response(200, content=big)) as client:
        result = await probe_provider("stt", resolved(), KEY, client=client)
    assert (result.ok, result.error) == (False, "response too large")


# --- tts ---------------------------------------------------------------------------------


async def test_tts_success_counts_bytes() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, headers={"content-type": "audio/pcm"}, content=b"\x01" * 4000)

    async with make_client(handler) as client:
        result = await probe_provider("tts", resolved(), KEY, client=client)
    assert result.ok is True
    assert result.first_byte_ms is not None
    assert result.detail is not None
    assert "4000 audio byte(s)" in result.detail
    request = seen[0]
    assert request.url.path == "/v1/audio/speech"
    payload = json.loads(request.content)
    assert payload["model"] == "m1"
    assert payload["voice"] == "v1"
    assert "synthèse" in payload["input"]


async def test_tts_empty_and_not_audio() -> None:
    async with make_client(lambda r: httpx.Response(200, content=b"")) as client:
        result = await probe_provider("tts", resolved(), KEY, client=client)
    assert (result.ok, result.error) == (False, "empty audio response")

    async with make_client(lambda r: httpx.Response(200, json={"ok": 1})) as client:
        result = await probe_provider("tts", resolved(), KEY, client=client)
    assert (result.ok, result.error) == (False, "response is not audio")


async def test_tts_unbounded_audio_is_capped() -> None:
    produced = 0
    chunk = b"\x00" * 65536

    class Endless(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            nonlocal produced
            for _ in range(10_000):
                produced += 1
                yield chunk

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "audio/wav"}, stream=Endless())

    async with make_client(handler) as client:
        result = await probe_provider("tts", resolved(), KEY, client=client)
    assert result.ok is True
    assert result.detail is not None
    assert "read capped" in result.detail
    assert produced * len(chunk) < MAX_AUDIO_BYTES + 2 * len(chunk)


# --- concurrency -------------------------------------------------------------------------


async def test_one_probe_at_a_time_per_kind() -> None:
    release = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        await release.wait()
        return sse_response()

    async with make_client(handler) as client:
        first = asyncio.create_task(probe_provider("llm", resolved(), KEY, client=client))
        await asyncio.sleep(0.01)
        assert is_probe_running("llm")
        assert not is_probe_running("stt")
        with pytest.raises(ProbeBusy):
            await probe_provider("llm", resolved(), KEY, client=client)
        release.set()
        assert (await first).ok is True
        assert not is_probe_running("llm")
        again = await probe_provider("llm", resolved(), KEY, client=client)
        assert again.ok is True


async def test_probe_is_released_after_failure() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("x")

    async with make_client(boom) as client:
        await probe_provider("stt", resolved(), KEY, client=client)
    assert not is_probe_running("stt")


# --- stored shape ------------------------------------------------------------------------


def test_parse_last_test_is_tolerant() -> None:
    assert parse_last_test(None) is None
    assert parse_last_test([1, 2]) is None
    assert parse_last_test("x") is None
    assert parse_last_test({}) is None
    assert parse_last_test({"ok": "maybe-not"}) is None
    assert parse_last_test({"latency_ms": 3}) is None
    float_latency = parse_last_test({"ok": True, "latency_ms": 12.6, "first_byte_ms": 3.2})
    assert float_latency is not None
    assert (float_latency.latency_ms, float_latency.first_byte_ms) == (13, 3)
    assert parse_last_test({"ok": True, "latency_ms": "slow"}) is None
    assert parse_last_test({"ok": True, "at": "not a date"}) is None


def test_stored_shape_round_trips() -> None:
    result = ProviderTestResult(ok=False, latency_ms=10, error="timeout")
    stored = result.model_dump(mode="json")
    assert set(stored) == {"ok", "latency_ms", "first_byte_ms", "at", "error", "detail"}
    assert parse_last_test(stored) == result


# --- memory bounds and encodings -----------------------------------------------------------


async def test_llm_stream_without_newline_is_bounded() -> None:
    produced = 0
    chunk = b"d" * 65536

    class NoNewline(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            nonlocal produced
            yield b"data: "
            for _ in range(100_000):  # would be 6 GiB if consumed
                produced += 1
                yield chunk

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=NoNewline()
        )

    async with make_client(handler) as client:
        result = await probe_provider("llm", resolved(), KEY, client=client)
    assert (result.ok, result.error) == (False, "response too large")
    assert produced * len(chunk) <= 2 * probe_mod.MAX_LINE_BYTES + len(chunk)


async def test_llm_many_small_lines_total_is_capped() -> None:
    line = b": keep-alive\n" * 1000

    class Many(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(10_000):
                yield line

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Many())

    async with make_client(handler) as client:
        result = await probe_provider("llm", resolved(), KEY, client=client)
    assert (result.ok, result.error) == (False, "response too large")


@pytest.mark.parametrize("kind", ["llm", "stt", "tts"])
async def test_identity_encoding_requested_and_compressed_answer_refused(kind: str) -> None:
    seen: list[httpx.Request] = []
    bomb = gzip.compress(bytes(50 * 1024 * 1024))

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            headers={"content-encoding": "gzip", "content-type": "application/octet-stream"},
            content=bomb,
        )

    async with make_client(handler) as client:
        result = await probe_provider(kind, resolved(), KEY, client=client)
    assert seen[0].headers["accept-encoding"] == "identity"
    assert (result.ok, result.error) == (False, "unsupported content encoding")
