"""Real provider probes (T-024): a tiny LLM completion, a sample transcription, a short synthesis.

No FastAPI import: the API route and, later, the agent worker can both call it.

Rules enforced here:
- The API key comes only from the `api_key` argument, goes only into the `Authorization` header
  of the request to the configured `base_url`, and never appears in a result or a log.
- Redirects are never followed (the key must not leave the configured host).
- Errors are sanitised: a fixed phrase, an HTTP status and its standard reason, never a response
  body, a URL or an exception message (any of them can echo a credential).
- Response bodies are read with a byte cap; audio is streamed and counted, not buffered.
- One probe at a time per kind: a second concurrent call raises `ProbeBusy`.
"""

from __future__ import annotations

import asyncio
import io
import json
import math
import struct
import time
import wave
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any

import httpx

from voicelab.core.models import ProviderKind
from voicelab.core.providers.resolve import ResolvedProvider
from voicelab.core.providers.results import ProviderTestResult

CONNECT_TIMEOUT_S = 5.0
TOTAL_TIMEOUT_S = 30.0
MAX_BODY_BYTES = 1024 * 1024  # LLM and STT responses
MAX_AUDIO_BYTES = 2 * 1024 * 1024  # TTS: read and counted up to here, then the stream is closed
MAX_LINE_BYTES = 64 * 1024  # LLM stream: longest accepted line (an event is a few hundred bytes)

TTS_PHRASE = "Bonjour, ceci est un test de synthèse vocale."
LLM_PROMPT = "Reply with one short word."
LLM_MAX_TOKENS = 8
SAMPLE_RATE_HZ = 16000

_TIMEOUT = httpx.Timeout(TOTAL_TIMEOUT_S, connect=CONNECT_TIMEOUT_S)
_running: set[ProviderKind] = set()


class ProbeBusy(Exception):
    """A probe for this kind is already running."""


class _Failure(Exception):
    """A probe failed with an already sanitised message."""


def is_probe_running(kind: ProviderKind | str) -> bool:
    return ProviderKind(kind) in _running


def build_sample_wav(duration_s: float = 0.5, rate: int = SAMPLE_RATE_HZ) -> bytes:
    """A quiet 440 Hz tone as 16-bit mono PCM WAV, generated with the standard library."""
    frames = b"".join(
        struct.pack("<h", int(3000 * math.sin(2 * math.pi * 440 * i / rate)))
        for i in range(int(duration_s * rate))
    )
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)
    return buf.getvalue()


def _url(base_url: str, path: str) -> str:
    """`https://host/v1/` + `/chat/completions` -> `https://host/v1/chat/completions`."""
    return f"{base_url.rstrip('/')}/{path.lstrip('/')}"


def _status_error(code: int) -> str:
    try:
        phrase = HTTPStatus(code).phrase
    except ValueError:
        phrase = "Unknown"
    note = " (redirect not followed)" if 300 <= code < 400 else ""
    return f"HTTP {code} {phrase}{note}"


@asynccontextmanager
async def _open(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], **kwargs: Any
) -> AsyncIterator[httpx.Response]:
    """POST and stream; anything but a 200 is a sanitised failure (the body is not read)."""
    # identity: the byte caps then apply to what is actually received (no compression bomb).
    headers = {**headers, "Accept-Encoding": "identity"}
    async with client.stream(
        "POST", url, headers=headers, timeout=_TIMEOUT, follow_redirects=False, **kwargs
    ) as response:
        if response.status_code != 200:
            raise _Failure(_status_error(response.status_code))
        encoding = response.headers.get("content-encoding", "identity").strip().lower()
        if encoding not in ("", "identity"):
            # Refused before reading, so no body is ever decompressed (bytes read = wire bytes).
            raise _Failure("unsupported content encoding")
        yield response


async def _read_capped(response: httpx.Response, cap: int = MAX_BODY_BYTES) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > cap:
            raise _Failure("response too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _is_json(response: httpx.Response) -> bool:
    return "json" in response.headers.get("content-type", "").lower()


def _ms(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)


_DONE = object()


def _parse_sse_line(line: bytes) -> dict[str, Any] | object | None:
    """One SSE line: None (ignored), `_DONE`, or a valid chat chunk; else a sanitised failure."""
    text = line.decode("utf-8", errors="replace").strip()
    if not text.startswith("data:"):
        return None
    data = text[5:].strip()
    if data == "[DONE]":
        return _DONE
    try:
        event = json.loads(data)
    except ValueError:
        raise _Failure("malformed stream event") from None
    if not isinstance(event, dict):
        raise _Failure("unexpected response format")
    if "error" in event:
        raise _Failure("provider reported an error in the stream")
    if not isinstance(event.get("choices"), list):
        raise _Failure("unexpected response format")
    return event


def _has_content(event: Any) -> bool:
    for choice in event["choices"]:
        delta = choice.get("delta") if isinstance(choice, dict) else None
        if isinstance(delta, dict) and delta.get("content"):
            return True
    return False


async def _probe_llm(
    client: httpx.AsyncClient, base_url: str, headers: dict[str, str], model: str
) -> tuple[int | None, str]:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": LLM_PROMPT}],
        "max_tokens": LLM_MAX_TOKENS,
        "stream": True,
    }
    start = time.perf_counter()
    async with _open(client, _url(base_url, "chat/completions"), headers, json=payload) as resp:
        if _is_json(resp):  # a server that ignores `stream`
            try:
                body = json.loads(await _read_capped(resp))
            except ValueError:
                raise _Failure("malformed JSON response") from None
            if not isinstance(body, dict) or not isinstance(body.get("choices"), list):
                raise _Failure("unexpected response format")
            return None, "non-streaming response"
        first_token: int | None = None
        chunks = 0
        received = 0
        pending = b""
        done = False
        async for raw in resp.aiter_bytes():
            received += len(raw)
            if received > MAX_BODY_BYTES:
                raise _Failure("response too large")
            pending += raw
            *lines, pending = pending.split(b"\n")
            if len(pending) > MAX_LINE_BYTES:
                raise _Failure("response too large")
            for line in lines:
                event = _parse_sse_line(line)
                if event is _DONE:
                    done = True
                    break
                if event is None:
                    continue
                chunks += 1
                if first_token is None and _has_content(event):
                    first_token = _ms(start)
            if done:
                break
        if not done and pending.strip():
            event = _parse_sse_line(pending)
            if isinstance(event, dict):
                chunks += 1
        if chunks == 0:
            raise _Failure("empty or unexpected response")
        return first_token, f"{chunks} stream chunk(s)"


async def _probe_stt(
    client: httpx.AsyncClient, base_url: str, headers: dict[str, str], model: str
) -> tuple[int | None, str]:
    wav = build_sample_wav()
    async with _open(
        client,
        _url(base_url, "audio/transcriptions"),
        headers,
        files={"file": ("sample.wav", wav, "audio/wav")},
        data={"model": model, "response_format": "json"},
    ) as resp:
        raw = await _read_capped(resp)
        if _is_json(resp):
            try:
                body = json.loads(raw)
            except ValueError:
                raise _Failure("malformed JSON response") from None
            if not isinstance(body, dict) or not isinstance(body.get("text"), str):
                raise _Failure("unexpected response format")
            length = len(body["text"].strip())
        else:
            length = len(raw.decode("utf-8", errors="replace").strip())
    # A tone is not speech: an empty transcript is a success, the endpoint answered.
    if length == 0:
        return None, "empty transcript (expected for a synthetic sample)"
    return None, f"transcript of {length} character(s)"


async def _probe_tts(
    client: httpx.AsyncClient, base_url: str, headers: dict[str, str], model: str, voice: str
) -> tuple[int | None, str]:
    payload = {"model": model, "input": TTS_PHRASE, "voice": voice, "response_format": "pcm"}
    start = time.perf_counter()
    async with _open(client, _url(base_url, "audio/speech"), headers, json=payload) as resp:
        content_type = resp.headers.get("content-type", "").lower()
        if "json" in content_type or content_type.startswith("text/"):
            raise _Failure("response is not audio")
        first_byte: int | None = None
        total = 0
        async for chunk in resp.aiter_bytes():
            if not chunk:
                continue
            if first_byte is None:
                first_byte = _ms(start)
            total += len(chunk)
            if total >= MAX_AUDIO_BYTES:
                break
    if total == 0:
        raise _Failure("empty audio response")
    capped = " (read capped)" if total >= MAX_AUDIO_BYTES else ""
    return first_byte, f"{total} audio byte(s){capped}"


async def probe_provider(
    kind: ProviderKind | str,
    resolved: ResolvedProvider,
    api_key: str | None,
    *,
    client: httpx.AsyncClient,
) -> ProviderTestResult:
    """Run one real test and return its outcome; a provider failure is `ok=False`, not an
    exception. Raises `ProbeBusy` if a probe of the same kind is already running.

    `client` must not follow redirects (the caller builds it with `follow_redirects=False`; the
    probe also passes it per request). Each request uses connect 5 s and an overall cap of 30 s.
    """
    kind = ProviderKind(kind)
    if kind in _running:
        raise ProbeBusy(kind.value)
    _running.add(kind)
    try:
        return await _run(kind, resolved, api_key, client)
    finally:
        _running.discard(kind)


async def _run(
    kind: ProviderKind,
    resolved: ResolvedProvider,
    api_key: str | None,
    client: httpx.AsyncClient,
) -> ProviderTestResult:
    start = time.perf_counter()
    detail = "api key present" if api_key else "key absent: no Authorization header sent"
    first_byte: int | None = None
    error: str | None = None

    base_url = resolved.base_url
    if not base_url or not base_url.lower().startswith(("http://", "https://")):
        error = "base_url is not configured or not http(s)"
    elif not resolved.model:
        error = "model is not configured"
    elif kind is ProviderKind.TTS and not resolved.voice:
        error = "voice is not configured"
    else:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        try:
            async with asyncio.timeout(TOTAL_TIMEOUT_S):
                if kind is ProviderKind.LLM:
                    first_byte, info = await _probe_llm(client, base_url, headers, resolved.model)
                elif kind is ProviderKind.STT:
                    first_byte, info = await _probe_stt(client, base_url, headers, resolved.model)
                else:
                    assert resolved.voice is not None
                    first_byte, info = await _probe_tts(
                        client, base_url, headers, resolved.model, resolved.voice
                    )
            detail = f"{detail}; {info}"
        except _Failure as exc:
            error = str(exc)
        except (TimeoutError, httpx.TimeoutException):
            error = "timeout"
        except httpx.ConnectError:
            error = "connection failed"
        except httpx.HTTPError as exc:
            error = f"network error ({type(exc).__name__})"
        except Exception as exc:  # never let a probe bug become a 500 or leak a message
            error = f"unexpected error ({type(exc).__name__})"

    return ProviderTestResult(
        ok=error is None,
        latency_ms=_ms(start),
        first_byte_ms=first_byte,
        at=datetime.now(UTC),
        error=error,
        detail=detail,
    )
