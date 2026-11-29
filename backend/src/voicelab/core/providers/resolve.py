"""Effective provider settings: database (admin) values win, the environment is the fallback."""

from __future__ import annotations

from dataclasses import dataclass

from voicelab.core.config import Settings
from voicelab.core.models import ProviderConfig, ProviderKind


@dataclass(frozen=True)
class ResolvedProvider:
    base_url: str | None
    model: str | None
    voice: str | None


def resolve_provider(
    kind: ProviderKind | str, row: ProviderConfig | None, settings: Settings
) -> ResolvedProvider:
    """Row value if not NULL, else the environment value (empty means None). API keys are
    never part of this: they come only from the environment."""
    kind = ProviderKind(kind)
    env = {
        ProviderKind.LLM: (settings.llm_base_url, settings.llm_model, ""),
        ProviderKind.STT: (settings.stt_base_url, settings.stt_model, ""),
        ProviderKind.TTS: (settings.tts_base_url, settings.tts_model, settings.tts_voice),
    }[kind]
    stored = (row.base_url, row.model, row.voice) if row else (None, None, None)
    base_url, model, voice = (
        s if s is not None else (e or None) for s, e in zip(stored, env, strict=True)
    )
    return ResolvedProvider(base_url=base_url, model=model, voice=voice)
