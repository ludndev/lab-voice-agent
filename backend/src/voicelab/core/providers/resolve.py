"""Effective provider settings: database (admin) values win, then the environment, then the
documented defaults of the preset. One resolution used by the API views and by the agent."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from ipaddress import ip_address, ip_network
from typing import Any
from urllib.parse import urlsplit

from voicelab.core.agent_profile import AgentLanguage
from voicelab.core.config import Settings
from voicelab.core.models import ProviderConfig, ProviderKind, ProviderPreset

DEFAULT_LANGUAGE = "fr"
MAX_URL_LEN = 500
LOCAL_HOSTNAMES = frozenset({"localhost", "host.docker.internal"})
LOCAL_SUFFIXES = (".local", ".internal", ".lan", ".home.arpa", ".localdomain")
CGNAT_NETWORK = ip_network("100.64.0.0/10")

# Defaults used only when neither the database row nor the environment gives a value.
# Data, easy to edit. Keys: preset -> kind -> {"base_url", "model", "voice": {language: voice}}.
# `cloud-start` has only the LLM base_url: the owner has not chosen the cloud STT/TTS provider
# yet (T-000, see docs/providers.md), so nothing is coded for them. `mixed` and `custom` have no
# defaults on purpose.
PRESET_DEFAULTS: dict[str, dict[str, dict[str, Any]]] = {
    "cloud-start": {
        "llm": {"base_url": "https://openrouter.ai/api/v1"},
        # PLACEHOLDER (owner decision pending): no stt/tts base_url, model or voice.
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


@dataclass(frozen=True)
class ResolvedProvider:
    base_url: str | None
    model: str | None
    voice: str | None


_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})
_NUMERIC_LABEL = re.compile(r"^(0x[0-9a-f]*|[0-9]+)$", re.IGNORECASE)


def has_forbidden_chars(value: str) -> bool:
    """True for control, format (zero-width, bidi) and line or paragraph separator characters."""
    return any(unicodedata.category(c) in _FORBIDDEN_CATEGORIES for c in value)


def normalize_language(value: str | None) -> str:
    """Strip and lowercase; anything that is not a supported language becomes `fr`."""
    candidate = (value or "").strip().lower()
    return candidate if candidate in {lang.value for lang in AgentLanguage} else DEFAULT_LANGUAGE


def _is_noncanonical_ipv4(host: str) -> bool:
    """Hosts made only of digits or `0x` hex labels (`134744072`, `0x08080808`, `010.0.0.1`) that
    are not a canonical dotted IPv4: some resolvers read them as an address."""
    if not all(_NUMERIC_LABEL.match(label) for label in host.split(".")):
        return False
    try:
        ip_address(host)
    except ValueError:
        return True
    return False


def normalize_base_url(value: str | None) -> str | None:
    """http(s) only, no userinfo, query or fragment; lowercase scheme and host; no trailing
    slash. Blank means unset. Error messages never contain the value."""
    if value is None or not value.strip():
        return None
    value = value.strip()
    if len(value) > MAX_URL_LEN:
        raise ValueError(f"base_url must be at most {MAX_URL_LEN} characters")
    if any(c.isspace() for c in value) or has_forbidden_chars(value):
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
    if _is_noncanonical_ipv4(parts.hostname):
        raise ValueError("base_url host must be a name or a canonical IP address")
    if "@" in parts.netloc:
        raise ValueError("base_url must not contain credentials")
    if parts.query or parts.fragment:
        raise ValueError("base_url must not contain a query string or a fragment")
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}"


def _clean(value: str | None) -> str | None:
    """Blank or whitespace-only means unset."""
    return value.strip() or None if value is not None else None


def effective_preset(row: ProviderConfig | None) -> ProviderPreset:
    """A missing row is `cloud-start` (the seeded default); an unknown stored value is `custom`."""
    if row is None:
        return ProviderPreset.CLOUD_START
    try:
        return ProviderPreset(row.preset)
    except ValueError:
        return ProviderPreset.CUSTOM


def preset_default(
    preset: ProviderPreset | str, kind: ProviderKind | str, field: str, language: str
) -> str | None:
    value = PRESET_DEFAULTS.get(str(preset), {}).get(ProviderKind(kind).value, {}).get(field)
    if isinstance(value, dict):
        value = value.get(language)
    return value if isinstance(value, str) and value else None


def resolve_provider(
    kind: ProviderKind | str,
    row: ProviderConfig | None,
    settings: Settings,
    language: str = DEFAULT_LANGUAGE,
) -> ResolvedProvider:
    """Row value if not blank, else the environment value, else the preset default (blank means
    None). API keys are never part of this: they come only from the environment."""
    kind = ProviderKind(kind)
    language = normalize_language(language)
    env = {
        ProviderKind.LLM: (settings.llm_base_url, settings.llm_model, ""),
        ProviderKind.STT: (settings.stt_base_url, settings.stt_model, ""),
        ProviderKind.TTS: (settings.tts_base_url, settings.tts_model, settings.tts_voice),
    }[kind]
    stored = (row.base_url, row.model, row.voice) if row else (None, None, None)
    preset = effective_preset(row)
    base_url, model, voice = (
        _clean(s) or _clean(e) or preset_default(preset, kind, field, language)
        for s, e, field in zip(stored, env, ("base_url", "model", "voice"), strict=True)
    )
    if kind is not ProviderKind.TTS:
        voice = None
    return ResolvedProvider(base_url=base_url, model=model, voice=voice)


def is_local_url(base_url: str) -> bool:
    """Loopback, private, CGNAT (Tailscale) IP literals, dotless service names and local-suffix
    names (`.local`, `.internal`, `.lan`, `.home.arpa`, `.localdomain`): no key expected and
    plain http allowed. Public addresses and names are not local."""
    host = (urlsplit(base_url).hostname or "").lower().rstrip(".")
    if not host:
        return False
    try:
        ip = ip_address(host)
    except ValueError:
        return host in LOCAL_HOSTNAMES or "." not in host or host.endswith(LOCAL_SUFFIXES)
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None or ip.teredo is not None:
            return False
    if ip.is_global or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return False
    return ip.is_private or ip.is_loopback or (ip.version == 4 and ip in CGNAT_NETWORK)


def env_overrides_local_preset(
    kind: ProviderKind | str, row: ProviderConfig | None, settings: Settings
) -> bool:
    """True when the preset is `local` but the LLM URL comes from the environment layer and is
    not local (typically an old `.env` still holding the OpenRouter URL)."""
    if ProviderKind(kind) is not ProviderKind.LLM or effective_preset(row) is not (
        ProviderPreset.LOCAL
    ):
        return False
    if row is not None and _clean(row.base_url):
        return False
    env_url = _clean(settings.llm_base_url)
    return bool(env_url) and not is_local_url(env_url)
