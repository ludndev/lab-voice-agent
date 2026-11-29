"""`/v1/providers`: preset, base URL, model and voice of the LLM, STT and TTS providers.

The API accepts and returns no API key: keys live in the environment only, and the API says
whether one is present. Values are read from the database on every request.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
from fastapi import Body, Depends
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from voicelab.api.auth import v1_router
from voicelab.api.deps import AppSettings, DbSession
from voicelab.api.errors import ApiError, ErrorCode, ProblemDetail
from voicelab.core.config import Settings
from voicelab.core.models import ProviderConfig, ProviderKind, ProviderPreset, utcnow
from voicelab.core.providers.probe import ProbeBusy, probe_provider
from voicelab.core.providers.resolve import resolve_provider
from voicelab.core.providers.results import ProviderTestResult, parse_last_test

router = v1_router(tags=["providers"])

MAX_URL_LEN = 500
MAX_MODEL_LEN = 200
MAX_VOICE_LEN = 100


def normalize_base_url(value: str | None) -> str | None:
    """http(s) only, no userinfo, query or fragment; lowercase scheme and host; no trailing
    slash. Blank means unset. Error messages never contain the value."""
    if value is None or not value.strip():
        return None
    value = value.strip()
    if len(value) > MAX_URL_LEN:
        raise ValueError(f"base_url must be at most {MAX_URL_LEN} characters")
    if any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError("base_url must not contain spaces or control characters")
    try:
        parts = urlsplit(value)
        _ = parts.port  # raises on an invalid port
    except ValueError:
        raise ValueError("base_url is not a valid URL") from None
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError("base_url must start with http:// or https://")
    if not parts.hostname:
        raise ValueError("base_url must contain a host")
    if "@" in parts.netloc:
        raise ValueError("base_url must not contain credentials")
    if parts.query or parts.fragment:
        raise ValueError("base_url must not contain a query string or a fragment")
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}"


def _blank_to_none(value: str | None, name: str, max_len: int) -> str | None:
    if value is None or not value.strip():
        return None
    value = value.strip()
    if len(value) > max_len:
        raise ValueError(f"{name} must be at most {max_len} characters")
    if any(ord(c) < 32 for c in value):
        raise ValueError(f"{name} must not contain control characters")
    return value


class ProviderIn(BaseModel):
    """Full replacement of one provider configuration. There is no API key field."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "preset": "cloud-start",
                    "base_url": "https://openrouter.ai/api/v1",
                    "model": "openai/gpt-4o-mini",
                    "voice": None,
                }
            ]
        },
    )

    preset: ProviderPreset
    base_url: str | None = Field(
        default=None,
        description="http(s) URL without credentials. Empty or null: use the environment value.",
    )
    model: str | None = Field(default=None, description="Empty or null: use the environment.")
    voice: str | None = Field(default=None, description="TTS only. Empty or null: environment.")

    @field_validator("base_url")
    @classmethod
    def _check_base_url(cls, value: str | None) -> str | None:
        return normalize_base_url(value)

    @field_validator("model")
    @classmethod
    def _check_model(cls, value: str | None) -> str | None:
        return _blank_to_none(value, "model", MAX_MODEL_LEN)

    @field_validator("voice")
    @classmethod
    def _check_voice(cls, value: str | None) -> str | None:
        return _blank_to_none(value, "voice", MAX_VOICE_LEN)


class EffectiveProvider(BaseModel):
    """Values the agent will use: database value, else environment. Never a key."""

    base_url: str | None
    model: str | None
    voice: str | None


_OUT_EXAMPLE = {
    "kind": "llm",
    "preset": "cloud-start",
    "base_url": None,
    "model": None,
    "voice": None,
    "key_present": True,
    "effective": {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "openai/gpt-4o-mini",
        "voice": None,
    },
    "last_test": {
        "ok": True,
        "latency_ms": 420,
        "at": "2026-01-01T10:00:00Z",
        "error": None,
    },
    "updated_at": "2026-01-01T10:00:00Z",
}


class ProviderOut(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [_OUT_EXAMPLE]})

    kind: ProviderKind
    preset: ProviderPreset
    base_url: str | None = Field(description="Stored value (null: environment fallback).")
    model: str | None
    voice: str | None
    key_present: bool = Field(description="Whether the API key is set in the environment.")
    effective: EffectiveProvider
    last_test: ProviderTestResult | None
    updated_at: datetime | None


class ProviderList(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{"providers": [_OUT_EXAMPLE]}]})

    providers: list[ProviderOut]


def provider_view(
    kind: ProviderKind, row: ProviderConfig | None, settings: Settings
) -> ProviderOut:
    resolved = resolve_provider(kind, row, settings)
    try:
        preset = ProviderPreset(row.preset) if row else ProviderPreset.CLOUD_START
    except ValueError:
        preset = ProviderPreset.CUSTOM
    return ProviderOut(
        kind=kind,
        preset=preset,
        base_url=row.base_url if row else None,
        model=row.model if row else None,
        voice=row.voice if row else None,
        key_present=settings.provider_key_present(kind.value),
        effective=EffectiveProvider(
            base_url=resolved.base_url, model=resolved.model, voice=resolved.voice
        ),
        last_test=parse_last_test(row.last_test) if row else None,
        updated_at=row.updated_at if row else None,
    )


_EXAMPLES: dict[str, Any] = {
    "cloud": {
        "summary": "Cloud (OpenRouter)",
        "value": {
            "preset": "cloud-start",
            "base_url": "https://openrouter.ai/api/v1",
            "model": "openai/gpt-4o-mini",
        },
    },
    "local": {
        "summary": "Local (Ollama)",
        "value": {
            "preset": "local",
            "base_url": "http://ollama:11434/v1",
            "model": "qwen2.5:1.5b",
        },
    },
    "env": {
        "summary": "Use the environment values",
        "value": {"preset": "custom", "base_url": None, "model": None},
    },
}


@router.get(
    "/providers",
    operation_id="listProviders",
    summary="List the three providers",
    response_model=ProviderList,
)
async def list_providers(session: DbSession, settings: AppSettings) -> ProviderList:
    """LLM, STT and TTS with their effective values, key presence and last test."""
    out: list[ProviderOut] = []
    for kind in ProviderKind:
        out.append(provider_view(kind, await session.get(ProviderConfig, kind.value), settings))
    return ProviderList(providers=out)


@router.get(
    "/providers/{kind}",
    operation_id="getProvider",
    summary="Get one provider",
    response_model=ProviderOut,
)
async def get_provider(
    kind: ProviderKind, session: DbSession, settings: AppSettings
) -> ProviderOut:
    """`kind` is `llm`, `stt` or `tts` (anything else is a 422)."""
    return provider_view(kind, await session.get(ProviderConfig, kind.value), settings)


@router.put(
    "/providers/{kind}",
    operation_id="updateProvider",
    summary="Replace one provider configuration",
    response_model=ProviderOut,
)
async def update_provider(
    kind: ProviderKind,
    body: Annotated[ProviderIn, Body(openapi_examples=_EXAMPLES)],
    session: DbSession,
    settings: AppSettings,
) -> ProviderOut:
    """Replaces preset, base URL, model and voice. The API key is never accepted here."""
    if body.voice is not None and kind is not ProviderKind.TTS:
        raise RequestValidationError(
            [
                {
                    "type": "value_error",
                    "loc": ("body", "voice"),
                    "msg": "voice is only supported for the tts provider",
                    "input": None,
                }
            ]
        )
    row = await session.get(ProviderConfig, kind.value)
    if row is None:
        row = ProviderConfig(kind=kind.value)
        session.add(row)
    row.preset = body.preset.value
    row.base_url = body.base_url
    row.model = body.model
    row.voice = body.voice
    row.updated_at = utcnow()
    await session.commit()
    await session.refresh(row)
    return provider_view(kind, row, settings)


async def get_probe_client() -> AsyncIterator[httpx.AsyncClient]:
    """HTTP client of the provider probes. Never follows redirects (the key must stay on the
    configured host) and ignores proxy environment variables (`trust_env=False`): the probe goes
    straight to the configured URL. Overridden in tests with a mock transport."""
    async with httpx.AsyncClient(follow_redirects=False, trust_env=False) as client:
        yield client


ProbeClient = Annotated[httpx.AsyncClient, Depends(get_probe_client)]


@router.post(
    "/providers/{kind}/test",
    operation_id="testProvider",
    summary="Test one provider for real",
    response_model=ProviderTestResult,
    responses={
        409: {
            "model": ProblemDetail,
            "description": "A test of this provider is already running (`code`: `conflict`).",
        }
    },
)
async def run_provider_test(
    kind: ProviderKind, session: DbSession, settings: AppSettings, client: ProbeClient
) -> ProviderTestResult:
    """Sends a real request to the configured provider: a tiny chat completion (`llm`), the
    transcription of a generated 0.5 s tone (`stt`) or the synthesis of a short French phrase
    (`tts`). The key is read from the environment (`LLM_API_KEY`, `STT_API_KEY`, `TTS_API_KEY`);
    when it is absent the call is still made without `Authorization` (local servers need none)
    and the result says so in `detail`.

    A provider failure is **not** an HTTP error: the answer is `200` with `ok: false` and a
    sanitised `error` (status code and short reason). The result is stored in `last_test`.
    A concurrent test of the same kind gets `409`.
    """
    row = await session.get(ProviderConfig, kind.value)
    resolved = resolve_provider(kind, row, settings)
    await session.rollback()  # end the read transaction: no connection held during the probe
    key = getattr(settings, f"{kind.value}_api_key").get_secret_value().strip() or None
    try:
        result = await probe_provider(kind, resolved, key, client=client)
    except ProbeBusy:
        raise ApiError(
            409, ErrorCode.CONFLICT, f"A test of the {kind.value} provider is already running."
        ) from None
    # Re-read the configuration: a PUT during the probe makes the result describe another target.
    current = await session.get(ProviderConfig, kind.value, populate_existing=True)
    if resolve_provider(kind, current, settings) != resolved:
        note = "configuration changed during the test, result not stored"
        await session.rollback()
        return result.model_copy(
            update={"detail": f"{result.detail}; {note}" if result.detail else note}
        )
    stored = result.model_dump(mode="json")
    await session.rollback()
    if not await _store_last_test(session, kind, stored):
        # The row appeared between our update and insert (concurrent PUT): update it instead.
        await _store_last_test(session, kind, stored)
    return result


async def _store_last_test(session: DbSession, kind: ProviderKind, stored: dict[str, Any]) -> bool:
    """Set only `last_test` (and keep `updated_at`, which tracks configuration changes), in one
    statement so a concurrent PUT is never overwritten. Inserts the row if it does not exist.
    Returns False when the insert lost a race."""
    outcome = await session.execute(
        update(ProviderConfig)
        .where(ProviderConfig.kind == kind.value)
        .values(last_test=stored, updated_at=ProviderConfig.updated_at)
    )
    if getattr(outcome, "rowcount", 0) > 0:
        await session.commit()
        return True
    # Same default preset as the read view for a provider that was never configured.
    session.add(
        ProviderConfig(kind=kind.value, preset=ProviderPreset.CLOUD_START.value, last_test=stored)
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return False
    return True
