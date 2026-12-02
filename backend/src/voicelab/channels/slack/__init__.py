"""Slack channel adapter. The only package of the project that imports `slack_sdk`/`slack_bolt`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from voicelab.channels.slack.adapter import SlackChannel

if TYPE_CHECKING:
    from voicelab.core.channels import ChannelRegistry
    from voicelab.core.config import Settings

__all__ = ["SlackChannel", "register_slack_channel", "slack_configured"]


def slack_configured(settings: Settings) -> bool:
    """Tokens needed by the selected mode: bot + app token (socket) or bot + signing secret."""
    if not settings.slack_bot_token.get_secret_value().strip():
        return False
    needed = (
        settings.slack_signing_secret if settings.slack_mode == "http" else settings.slack_app_token
    )
    return bool(needed.get_secret_value().strip())


def register_slack_channel(registry: ChannelRegistry, settings: Settings) -> SlackChannel | None:
    """Build and register the adapter when configured; None (nothing registered) otherwise."""
    if not slack_configured(settings):
        return None
    channel = SlackChannel.from_settings(settings)
    registry.register(channel)
    return channel
