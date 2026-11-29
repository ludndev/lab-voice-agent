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

from collections.abc import Mapping
from dataclasses import dataclass, replace
from ipaddress import ip_address
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from voicelab.core.agent_profile import AgentLanguage
from voicelab.core.config import Settings
from voicelab.core.models import ProviderConfig, ProviderKind
from voicelab.core.providers.resolve import ResolvedProvider, resolve_provider

if TYPE_CHECKING:
    from livekit.plugins import openai as lk_openai

DEFAULT_LANGUAGE = AgentLanguage.FR.value
METADATA_VERSION = 1
# Same limits as the `provider_config` columns.
MAX_BASE_URL_LEN = 500
MAX_MODEL_LEN = 200
MAX_VOICE_LEN = 100
MAX_PRESET_LEN = 32
# Sent to endpoints that ignore the key (Ollama, Speaches...). Not a secret.
KEYLESS_PLACEHOLDER = "not-needed"

# Defaults used only when neither the database row nor the environment gives a value.
# Data, easy to edit. Keys: preset -> kind -> {"base_url", "model", "voice": {language: voice}}.
# `cloud-start` has no STT/TTS default: the owner has not chosen the cloud provider yet
# (T-000, see docs/providers.md). `mixed` and `custom` have no defaults on purpose.
PRESET_DEFAULTS: dict[str, dict[str, dict[str, Any]]] = {
    "cloud-start": {
        "llm": {"base_url": "https://openrouter.ai/api/v1"},
        # PLACEHOLDER (owner decision pending): no stt/tts base_url or model.
        "tts": {"voice": {"fr": "alloy", "en": "alloy"}},
    },
    "local": {
        # PLACEHOLDER(T-061): service names and models are to be confirmed against the compose
        # profile `local-models` and measured on the owner's hardware (T-060).
        "llm": {"base_url": "http://ollama:11434/v1"},
        "stt": {"base_url": "http://speaches:8000/v1"},
        "tts": {
            "base_url": "http://speaches:8000/v1",
            # PLACEHOLDER(T-061): voice ids depend on the TTS server (Kokoro, Piper).
            "voice": {"fr": "ff_siwis", "en": "af_heart"},
        },
    },
    "mixed": {},
    "custom": {},
}

_LOOPBACK_NAMES = {"localhost", "host.docker.internal"}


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

    def problems(self) -> list[str]:
        out: list[str] = []
        if not self.base_url:
            out.append(f"{self.kind}: base_url is not set")
        elif not _valid_url(self.base_url):
            out.append(f"{self.kind}: base_url must be an http(s) URL")
        if not self.model:
            out.append(f"{self.kind}: model is not set")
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
                    f"{'.'.join(str(p) for p in e['loc']) or 'metadata'}: {e['msg']}"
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


class _MetadataModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    version: Literal[1]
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


def _valid_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.hostname)


def _check_language(language: str) -> str:
    value = language.strip().lower() if isinstance(language, str) else ""
    if value not in {lang.value for lang in AgentLanguage}:
        supported = ", ".join(lang.value for lang in AgentLanguage)
        raise ProviderBuildError(f"unsupported language (supported: {supported})")
    return value


def _preset_default(preset: str, kind: ProviderKind, field: str, language: str) -> str | None:
    value = PRESET_DEFAULTS.get(preset, {}).get(kind.value, {}).get(field)
    if isinstance(value, dict):
        value = value.get(language)
    return value if isinstance(value, str) and value else None


def _endpoint(
    kind: ProviderKind,
    row: ProviderConfig | None,
    settings: Settings,
    language: str,
) -> ResolvedEndpoint:
    preset = (row.preset if row and row.preset else "custom").strip() or "custom"
    r: ResolvedProvider = resolve_provider(kind, row, settings)
    base_url = r.base_url or _preset_default(preset, kind, "base_url", language)
    model = r.model or _preset_default(preset, kind, "model", language)
    voice = None
    if kind is ProviderKind.TTS:
        voice = r.voice or _preset_default(preset, kind, "voice", language)
    return ResolvedEndpoint(
        kind=kind.value,
        preset=preset,
        base_url=base_url,
        model=model,
        voice=voice,
        language=language,
        has_key=settings.provider_key_present(kind.value),
    )


async def resolve_all(
    session: AsyncSession, settings: Settings, language: str = DEFAULT_LANGUAGE
) -> ResolvedProviderSet:
    """Read the three `provider_config` rows now and merge them with the environment.

    Precedence per field: row value, then environment, then `PRESET_DEFAULTS`. Blank counts as
    unset. Nothing is cached: call it at the start of every call to honour admin changes.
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


def _is_local_endpoint(base_url: str) -> bool:
    """Loopback, private IPs and single-label hosts (compose service names): no key expected."""
    host = (urlparse(base_url).hostname or "").lower()
    if host in _LOOPBACK_NAMES or "." not in host:
        return bool(host)
    try:
        ip = ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


def _api_key(endpoint: ResolvedEndpoint, settings: Settings, env_name: str) -> str:
    key = getattr(settings, f"{endpoint.kind}_api_key").get_secret_value().strip()
    if key:
        return key
    assert endpoint.base_url is not None
    if _is_local_endpoint(endpoint.base_url):
        return KEYLESS_PLACEHOLDER
    raise ProviderBuildError(f"{endpoint.kind}: {env_name} is not set in the environment")


def build_livekit_providers(
    resolved: ResolvedProviderSet, settings: Settings, language: str | None = None
) -> LiveKitProviders:
    """Build the LiveKit Agents LLM, STT and TTS (OpenAI-compatible) for `resolved`.

    Keys are read from `settings` (the environment of this process). A missing base_url, model
    or non-local key raises `ProviderBuildError`. `language` overrides `resolved.language`
    (STT language; it also selects the TTS default voice at resolution time, not here).
    """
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

    from livekit.plugins import openai  # lazy: heavy, and not needed by the API process

    assert resolved.llm.base_url and resolved.llm.model
    assert resolved.stt.base_url and resolved.stt.model
    assert resolved.tts.base_url and resolved.tts.model and resolved.tts.voice
    try:
        return LiveKitProviders(
            llm=openai.LLM(
                model=resolved.llm.model, base_url=resolved.llm.base_url, api_key=llm_key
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
