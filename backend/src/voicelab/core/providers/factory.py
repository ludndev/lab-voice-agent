"""Provider factory: effective LLM, STT and TTS settings, and the LiveKit objects built from them.

Layers (see docs/providers.md):

1. `resolve_all` reads the `provider_config` rows and the environment: row value, else
   environment value, else the documented preset default (`PRESET_DEFAULTS`). Nothing is cached.
2. `ResolvedProviderSet` is plain data without any key. The API puts it in the dispatch metadata
   (`to_dispatch_metadata`); the agent worker reads it back (`from_dispatch_metadata`).
3. `build_livekit_providers` turns the resolved set into LiveKit Agents objects. API keys come
   only from the environment of the process that builds them.

This module imports neither FastAPI nor any chat channel. LiveKit is imported lazily, so the API
process can resolve and serialise without loading the plugins.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlparse

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
)
from sqlalchemy.ext.asyncio import AsyncSession

from voicelab.core.agent_profile import AgentLanguage
from voicelab.core.config import Settings
from voicelab.core.models import ProviderConfig, ProviderKind, ProviderPreset
from voicelab.core.providers.resolve import (
    DEFAULT_LANGUAGE,
    effective_preset,
    env_overrides_local_preset,
    has_forbidden_chars,
    is_local_url,
    normalize_base_url,
    resolve_provider,
)

if TYPE_CHECKING:
    from livekit.plugins import openai as lk_openai

METADATA_VERSION = 1
# Same limits as the `provider_config` columns.
MAX_BASE_URL_LEN = 500
MAX_MODEL_LEN = 200
MAX_VOICE_LEN = 100
MAX_PRESET_LEN = 32
# Sent to endpoints that ignore the key (Ollama, Speaches...). Not a secret.
KEYLESS_PLACEHOLDER = "not-needed"


class ProviderBuildError(Exception):
    """A provider cannot be resolved or built. The message never contains a secret value."""


@dataclass(frozen=True)
class ResolvedEndpoint:
    """One provider (llm, stt or tts) after resolution. `has_key` only says a key exists."""

    kind: str
    preset: str
    base_url: str | None
    model: str | None
    voice: str | None  # tts only
    language: str
    has_key: bool
    # Not part of the dispatch metadata: the preset is local but LLM_BASE_URL (environment)
    # overrides it with a non-local URL.
    env_overrides_local: bool = False

    def problems(self) -> list[str]:
        out: list[str] = []
        if not self.base_url:
            out.append(f"{self.kind}: base_url is not set")
        else:
            try:
                normalize_base_url(self.base_url)
            except ValueError as exc:  # messages never contain the value
                out.append(f"{self.kind}: {exc}")
        if not self.model:
            out.append(f"{self.kind}: model is not set")
        if self.env_overrides_local:
            out.append(
                f"{self.kind}: preset is local but LLM_BASE_URL (environment) points to a "
                "non-local endpoint; blank LLM_BASE_URL or set the URL in the admin"
            )
        return out


@dataclass(frozen=True)
class ResolvedProviderSet:
    language: str
    llm: ResolvedEndpoint
    stt: ResolvedEndpoint
    tts: ResolvedEndpoint

    def problems(self) -> list[str]:
        return [p for e in (self.llm, self.stt, self.tts) for p in e.problems()]

    def to_dispatch_metadata(self) -> dict[str, Any]:
        """JSON-compatible dict for the dispatch metadata. Contains no key, by construction."""
        return {
            "version": METADATA_VERSION,
            "language": self.language,
            "llm": _endpoint_dict(self.llm),
            "stt": _endpoint_dict(self.stt),
            "tts": _endpoint_dict(self.tts),
        }

    @classmethod
    def from_dispatch_metadata(cls, data: Mapping[str, Any]) -> ResolvedProviderSet:
        """Strict inverse of `to_dispatch_metadata`: unknown fields, wrong types and oversized
        values raise `ProviderBuildError`."""
        try:
            model = _MetadataModel.model_validate(dict(data))
        except (ValidationError, TypeError, ValueError) as exc:
            if isinstance(exc, ValidationError):
                # Field paths and messages only: input values may be anything.
                details = exc.errors(include_input=False, include_context=False, include_url=False)
                where = "; ".join(
                    # Unknown field names are caller-controlled: do not echo them.
                    "unknown field not allowed"
                    if e["type"] == "extra_forbidden"
                    else f"{'.'.join(str(p) for p in e['loc']) or 'metadata'}: {e['msg']}"
                    for e in details
                )
            else:
                where = "not a mapping"
            raise ProviderBuildError(f"invalid provider metadata: {where}") from None
        return cls(
            language=model.language,
            llm=_endpoint_from(ProviderKind.LLM, model.language, model.llm),
            stt=_endpoint_from(ProviderKind.STT, model.language, model.stt),
            tts=_endpoint_from(ProviderKind.TTS, model.language, model.tts),
        )


@dataclass(frozen=True)
class LiveKitProviders:
    llm: lk_openai.LLM
    stt: lk_openai.STT
    tts: lk_openai.TTS


# --- dispatch metadata schema -------------------------------------------------------------


class _EndpointModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    preset: StrictStr = Field(max_length=MAX_PRESET_LEN)
    base_url: StrictStr | None = Field(max_length=MAX_BASE_URL_LEN)
    model: StrictStr | None = Field(max_length=MAX_MODEL_LEN)
    voice: StrictStr | None = Field(max_length=MAX_VOICE_LEN)
    has_key: StrictBool

    @field_validator("preset")
    @classmethod
    def _check_preset(cls, value: str) -> str:
        if value not in {p.value for p in ProviderPreset}:
            raise ValueError("preset is not a known preset")
        return value

    @field_validator("base_url")
    @classmethod
    def _check_base_url(cls, value: str | None) -> str | None:
        return normalize_base_url(value)

    @field_validator("model", "voice")
    @classmethod
    def _no_control_chars(cls, value: str | None) -> str | None:
        if value is not None and has_forbidden_chars(value):
            raise ValueError("value must not contain control characters")
        return value


class _MetadataModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    version: StrictInt

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: int) -> int:
        if value != METADATA_VERSION:
            raise ValueError("unsupported metadata version")
        return value

    language: Literal["fr", "en"]
    llm: _EndpointModel
    stt: _EndpointModel
    tts: _EndpointModel


def _endpoint_dict(e: ResolvedEndpoint) -> dict[str, Any]:
    return {
        "preset": e.preset,
        "base_url": e.base_url,
        "model": e.model,
        "voice": e.voice,
        "has_key": e.has_key,
    }


def _endpoint_from(kind: ProviderKind, language: str, m: _EndpointModel) -> ResolvedEndpoint:
    if kind is not ProviderKind.TTS and m.voice is not None:
        raise ProviderBuildError(f"invalid provider metadata: {kind.value}.voice: only tts has one")
    return ResolvedEndpoint(
        kind=kind.value,
        preset=m.preset,
        base_url=m.base_url,
        model=m.model,
        voice=m.voice,
        language=language,
        has_key=m.has_key,
    )


# --- resolution ---------------------------------------------------------------------------


def _check_language(language: str) -> str:
    value = language.strip().lower() if isinstance(language, str) else ""
    if value not in {lang.value for lang in AgentLanguage}:
        supported = ", ".join(lang.value for lang in AgentLanguage)
        raise ProviderBuildError(f"unsupported language (supported: {supported})")
    return value


def _endpoint(
    kind: ProviderKind,
    row: ProviderConfig | None,
    settings: Settings,
    language: str,
) -> ResolvedEndpoint:
    # Same three-layer resolution as the admin view (row, environment, preset default).
    r = resolve_provider(kind, row, settings, language)
    try:
        base_url = normalize_base_url(r.base_url)
    except ValueError:
        base_url = r.base_url  # reported by `problems()`, without the value
    return ResolvedEndpoint(
        kind=kind.value,
        preset=effective_preset(row).value,
        base_url=base_url,
        model=r.model,
        voice=r.voice,
        language=language,
        has_key=settings.provider_key_present(kind.value),
        env_overrides_local=env_overrides_local_preset(kind, row, settings),
    )


async def resolve_all(
    session: AsyncSession, settings: Settings, language: str = DEFAULT_LANGUAGE
) -> ResolvedProviderSet:
    """Read the three `provider_config` rows now and merge them with the environment.

    Precedence per field: row value, then environment, then `PRESET_DEFAULTS` (resolve.py).
    Blank counts as unset. Nothing is cached: call it at the start of every call to honour
    admin changes.
    """
    lang = _check_language(language)
    endpoints: dict[ProviderKind, ResolvedEndpoint] = {}
    for kind in (ProviderKind.LLM, ProviderKind.STT, ProviderKind.TTS):
        # populate_existing: a stale instance in the session must not hide a change made elsewhere.
        row = await session.get(ProviderConfig, kind.value, populate_existing=True)
        endpoints[kind] = _endpoint(kind, row, settings, lang)
    return ResolvedProviderSet(
        language=lang,
        llm=endpoints[ProviderKind.LLM],
        stt=endpoints[ProviderKind.STT],
        tts=endpoints[ProviderKind.TTS],
    )


# --- LiveKit objects ----------------------------------------------------------------------


def _api_key(endpoint: ResolvedEndpoint, settings: Settings, env_name: str) -> str:
    key = getattr(settings, f"{endpoint.kind}_api_key").get_secret_value().strip()
    assert endpoint.base_url is not None
    local = is_local_url(endpoint.base_url)
    if key:
        if not local and urlparse(endpoint.base_url).scheme != "https":
            raise ProviderBuildError(
                f"{endpoint.kind}: {env_name} would be sent over plain http to a non-local "
                "endpoint; use https, or a private/local address, or a name ending in "
                ".local, .internal, .lan, .home.arpa or .localdomain"
            )
        return key
    if local:
        return KEYLESS_PLACEHOLDER
    raise ProviderBuildError(
        f"{endpoint.kind}: {env_name} is not set in the environment (a key is optional only "
        "for local endpoints: private address or local-suffix name)"
    )


def build_livekit_providers(
    resolved: ResolvedProviderSet,
    settings: Settings,
    language: str | None = None,
    llm_read_timeout_s: float | None = None,
) -> LiveKitProviders:
    """Build the LiveKit Agents LLM, STT and TTS (OpenAI-compatible) for `resolved`.

    Keys are read from `settings` (the environment of this process). A missing base_url, model
    or non-local key raises `ProviderBuildError`. `language` overrides `resolved.language`
    (STT language; it also selects the TTS default voice at resolution time, not here).
    `llm_read_timeout_s` raises the LLM read timeout (plugin default 5 s) for slow CPU-only local
    models; the STT and TTS plugins do not expose their timeouts.
    """
    if llm_read_timeout_s is not None and (
        isinstance(llm_read_timeout_s, bool)
        or not isinstance(llm_read_timeout_s, int | float)
        or not math.isfinite(llm_read_timeout_s)
        or llm_read_timeout_s <= 0
    ):
        raise ProviderBuildError("llm_read_timeout_s must be a finite number greater than 0")
    lang = _check_language(language) if language is not None else resolved.language
    if language is not None and lang != resolved.language:
        resolved = replace(
            resolved,
            language=lang,
            llm=replace(resolved.llm, language=lang),
            stt=replace(resolved.stt, language=lang),
            tts=replace(resolved.tts, language=lang),
        )
    problems = resolved.problems()
    if not resolved.tts.voice:
        problems.append("tts: voice is not set")
    if problems:
        raise ProviderBuildError("; ".join(problems))

    llm_key = _api_key(resolved.llm, settings, "LLM_API_KEY")
    stt_key = _api_key(resolved.stt, settings, "STT_API_KEY")
    tts_key = _api_key(resolved.tts, settings, "TTS_API_KEY")

    # The plugin types its timeout with `httpx2` (a transitive dependency), not `httpx`.
    import httpx2
    from livekit.plugins import openai  # lazy: heavy, and not needed by the API process

    assert resolved.llm.base_url and resolved.llm.model
    assert resolved.stt.base_url and resolved.stt.model
    assert resolved.tts.base_url and resolved.tts.model and resolved.tts.voice
    try:
        return LiveKitProviders(
            llm=openai.LLM(
                model=resolved.llm.model,
                base_url=resolved.llm.base_url,
                api_key=llm_key,
                timeout=(
                    httpx2.Timeout(connect=15.0, read=llm_read_timeout_s, write=5.0, pool=5.0)
                    if llm_read_timeout_s is not None
                    else None
                ),
            ),
            stt=openai.STT(
                model=resolved.stt.model,
                base_url=resolved.stt.base_url,
                api_key=stt_key,
                language=resolved.stt.language,
            ),
            tts=openai.TTS(
                model=resolved.tts.model,
                voice=resolved.tts.voice,
                base_url=resolved.tts.base_url,
                api_key=tts_key,
            ),
        )
    except ValueError as exc:
        # The library message may quote arguments: report only the exception type.
        raise ProviderBuildError(
            f"the LiveKit provider rejected its configuration ({type(exc).__name__})"
        ) from None
