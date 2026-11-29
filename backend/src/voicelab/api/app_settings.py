"""`GET /v1/settings`: read-only public configuration for the admin settings and channels pages."""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import Request
from pydantic import BaseModel, ConfigDict

from voicelab.api.auth import v1_router
from voicelab.api.deps import AppSettings

router = v1_router(tags=["settings"])


def strip_userinfo(url: str) -> str:
    """Drop `user:password@` from a URL (defensive: public URLs should not have any)."""
    try:
        parts = urlsplit(url)
        if "@" not in parts.netloc:
            return url
        host = parts.netloc.rsplit("@", 1)[1]
        return parts._replace(netloc=host).geturl()
    except ValueError:
        return ""


class SlackEnvPresence(BaseModel):
    """Whether each Slack variable is set. Booleans only, never a value."""

    bot_token: bool
    app_token: bool
    signing_secret: bool


class SettingsResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "app_version": "0.1.0",
                    "app_env": "prod",
                    "public_base_url": "https://voice.example.com",
                    "livekit_public_url": "wss://livekit.example.com",
                    "transcript_retention_days": 30,
                    "channel_allowlist": ["U0123ABCD"],
                    "slack": {"bot_token": True, "app_token": True, "signing_secret": False},
                }
            ]
        }
    )

    app_version: str
    app_env: str
    public_base_url: str
    livekit_public_url: str
    transcript_retention_days: int
    channel_allowlist: list[str]
    slack: SlackEnvPresence


@router.get(
    "/settings",
    operation_id="getSettings",
    summary="Public settings",
    response_model=SettingsResponse,
)
async def get_settings_route(request: Request, settings: AppSettings) -> SettingsResponse:
    """Read-only, from the environment. No key or secret is returned, only presence flags."""
    return SettingsResponse(
        app_version=request.app.version,
        app_env=settings.app_env,
        public_base_url=strip_userinfo(settings.public_base_url),
        livekit_public_url=strip_userinfo(settings.livekit_public_url),
        transcript_retention_days=settings.transcript_retention_days,
        channel_allowlist=list(settings.slack_allowed_user_ids),
        slack=SlackEnvPresence(
            bot_token=bool(settings.slack_bot_token.get_secret_value()),
            app_token=bool(settings.slack_app_token.get_secret_value()),
            signing_secret=bool(settings.slack_signing_secret.get_secret_value()),
        ),
    )
