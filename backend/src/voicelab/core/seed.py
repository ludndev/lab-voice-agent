"""Idempotent default rows. Existing rows (possibly edited in the admin) are never touched."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from voicelab.core.config import Settings
from voicelab.core.models import AgentProfile, ProviderConfig, ProviderKind

DEFAULT_SYSTEM_PROMPT = (
    "Tu es un assistant vocal au téléphone. Tu réponds toujours en français, de façon "
    "claire, chaleureuse et concise : une à trois phrases courtes par réponse. "
    "Ton texte est lu à voix haute : n'utilise jamais de markdown, d'émojis, de listes, "
    "de tirets ni de symboles, et écris les nombres et les heures comme on les prononce. "
    "Si tu n'as pas compris, demande poliment de répéter. "
    "Quand la conversation est terminée, dis au revoir puis utilise l'outil end_call."
)
DEFAULT_GREETING = "Bonjour, je suis votre assistant vocal. Comment puis-je vous aider ?"


async def seed_defaults(session: AsyncSession, settings: Settings) -> None:
    if await session.get(AgentProfile, "default") is None:
        session.add(
            AgentProfile(
                id="default",
                name="Assistant",
                language="fr",
                system_prompt=DEFAULT_SYSTEM_PROMPT,
                greeting=DEFAULT_GREETING,
                max_duration_s=600,
                tools=["end_call", "get_current_time"],
            )
        )

    env = {
        ProviderKind.LLM: (settings.llm_base_url, settings.llm_model, ""),
        ProviderKind.STT: (settings.stt_base_url, settings.stt_model, ""),
        ProviderKind.TTS: (settings.tts_base_url, settings.tts_model, settings.tts_voice),
    }
    for kind, (base_url, model, voice) in env.items():
        if await session.get(ProviderConfig, kind.value) is None:
            session.add(
                ProviderConfig(
                    kind=kind.value,
                    preset="cloud-start",
                    base_url=base_url or None,
                    model=model or None,
                    voice=voice or None,
                )
            )
    await session.commit()
