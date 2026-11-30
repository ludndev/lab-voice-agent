"""Application settings, read from the environment (and an optional .env file)."""

from __future__ import annotations

import ipaddress
import re
from functools import lru_cache
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BeforeValidator,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

DEV_ADMIN_API_KEY = "change-me"
DEV_LIVEKIT_API_KEY = "devkey"
DEV_LIVEKIT_API_SECRET = "devsecret-change-me-at-least-32-chars"  # noqa: S105 (public dev default)
MIN_LIVEKIT_SECRET_LENGTH = 32
MIN_ADMIN_API_KEY_LENGTH = 32
DEFAULT_DATABASE_URL = "sqlite+aiosqlite:///./data/voicelab.db"

_URL_PREFIXES = {
    "postgres://": "postgresql+asyncpg://",
    "postgresql://": "postgresql+asyncpg://",
    "sqlite://": "sqlite+aiosqlite://",
}
_SUPPORTED_URL_PREFIXES = ("postgresql+asyncpg://", "sqlite+aiosqlite://")


def normalize_database_url(url: str) -> str:
    """Map common plain schemes to the async drivers; reject anything else (value not echoed)."""
    for prefix, replacement in _URL_PREFIXES.items():
        if url.startswith(prefix):
            url = replacement + url[len(prefix) :]
            break
    if not url.startswith(_SUPPORTED_URL_PREFIXES):
        raise ValueError(
            "DATABASE_URL must start with sqlite+aiosqlite:// or postgresql+asyncpg:// "
            "(postgres:// and postgresql:// are accepted and converted)"
        )
    return url


def _split_comma(value: Any) -> Any:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


# NoDecode: pydantic-settings would otherwise try to parse the value as JSON.
CommaSeparated = Annotated[list[str], NoDecode, BeforeValidator(_split_comma)]


class Settings(BaseSettings):
    """One field per variable of `.env.example` (names are matched case-insensitively)."""

    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        # Never echo input values (they may be secrets) in validation errors.
        hide_input_in_errors=True,
    )

    # App
    app_env: Literal["dev", "test", "prod"] = "dev"
    public_base_url: str = "http://localhost:8000"
    admin_api_key: SecretStr = SecretStr(DEV_ADMIN_API_KEY)
    # May embed a password (Postgres): SecretStr hides it from repr and model_dump.
    # Use `get_database_url()` to read the real value.
    database_url: SecretStr = SecretStr(DEFAULT_DATABASE_URL)
    cors_origins: CommaSeparated = []
    # Reverse proxies (IPs or CIDRs) whose X-Forwarded-For / X-Forwarded-Proto uvicorn may trust.
    # Empty (default): forwarded headers are ignored and the client is the socket peer.
    trusted_proxy_ips: CommaSeparated = []
    transcript_retention_days: int = Field(default=30, ge=0)
    # Directory of the admin static export; empty = <repo>/admin/out (T-035).
    admin_dist_dir: str = ""

    # Slack
    slack_bot_token: SecretStr = SecretStr("")
    slack_app_token: SecretStr = SecretStr("")
    slack_signing_secret: SecretStr = SecretStr("")
    slack_allowed_user_ids: CommaSeparated = []
    # socket (default, needs SLACK_APP_TOKEN) or http (Events API on POST /slack/events, needs
    # SLACK_SIGNING_SECRET). See docs/slack-adapter.md.
    slack_mode: Literal["socket", "http"] = "socket"
    # `created_by` of calls.add: `requester` (the person called) or a fixed Slack user id.
    slack_call_created_by: str = "requester"
    # Send the called person in calls.add `users` (pre-registered participant).
    slack_call_invite_user: bool = True

    # LiveKit
    livekit_url: str = "ws://livekit:7880"
    livekit_public_url: str = "ws://localhost:7880"
    livekit_node_ip: str | None = None
    livekit_api_key: str = DEV_LIVEKIT_API_KEY
    livekit_api_secret: SecretStr = SecretStr(DEV_LIVEKIT_API_SECRET)

    # Models (OpenAI-compatible endpoints)
    # Empty by default: the preset supplies it (cloud-start: OpenRouter, local: Ollama).
    llm_base_url: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = ""
    stt_base_url: str = ""
    stt_api_key: SecretStr = SecretStr("")
    stt_model: str = ""
    tts_base_url: str = ""
    tts_api_key: SecretStr = SecretStr("")
    tts_model: str = ""
    tts_voice: str = ""
    local_llm_model: str = "qwen2.5:1.5b"

    @field_validator("slack_call_created_by")
    @classmethod
    def _check_slack_call_created_by(cls, value: str) -> str:
        value = value.strip()
        if value.lower() == "requester":
            return "requester"
        value = value.upper()
        if not re.fullmatch(r"[UW][A-Z0-9]{2,31}", value):
            raise ValueError("SLACK_CALL_CREATED_BY must be `requester` or a Slack user id")
        return value

    @field_validator("trusted_proxy_ips")
    @classmethod
    def _check_trusted_proxy_ips(cls, value: list[str]) -> list[str]:
        for entry in value:
            try:
                ipaddress.ip_network(entry, strict=False)
            except ValueError:
                raise ValueError(
                    "TRUSTED_PROXY_IPS entries must be IP addresses or CIDR networks "
                    "(for example 10.0.0.0/8 or fd00::/8); '*' and host names are refused"
                ) from None
        return value

    # Agent worker (T-033). Read by the agent process only.
    # auto: use the multilingual turn detector when its model files are already downloaded
    # (`download-files`), else VAD endpointing. vad: always VAD. multilingual: require it.
    agent_turn_detector: Literal["auto", "vad", "multilingual"] = "auto"
    # Raises the LLM read timeout (plugin default 5 s) for slow local models. Unset: default.
    agent_llm_read_timeout_s: float | None = Field(default=None, gt=0, le=120)

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_database_url(cls, value: Any) -> Any:
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        if isinstance(value, str):
            return normalize_database_url(value)
        return value

    def get_database_url(self) -> str:
        return self.database_url.get_secret_value()

    @model_validator(mode="after")
    def _refuse_dev_defaults_in_prod(self) -> Self:
        if self.app_env != "prod":
            return self
        problems: list[str] = []
        admin_key = self.admin_api_key.get_secret_value().strip()
        if admin_key == DEV_ADMIN_API_KEY:
            problems.append("ADMIN_API_KEY must not be the dev default")
        elif len(admin_key) < MIN_ADMIN_API_KEY_LENGTH:
            problems.append(f"ADMIN_API_KEY must be at least {MIN_ADMIN_API_KEY_LENGTH} chars")
        if self.livekit_api_key.strip() == DEV_LIVEKIT_API_KEY:
            problems.append("LIVEKIT_API_KEY must not be the dev default")
        secret = self.livekit_api_secret.get_secret_value().strip()
        if secret.startswith("devsecret"):
            problems.append("LIVEKIT_API_SECRET must not be the dev default")
        elif len(secret) < MIN_LIVEKIT_SECRET_LENGTH:
            problems.append(
                f"LIVEKIT_API_SECRET must be at least {MIN_LIVEKIT_SECRET_LENGTH} chars"
            )
        if not self.public_base_url.startswith("https://"):
            problems.append("PUBLIC_BASE_URL must use https:// in production")
        if not self.livekit_public_url.startswith("wss://"):
            problems.append("LIVEKIT_PUBLIC_URL must use wss:// in production")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def provider_key_present(self, kind: str) -> bool:
        """True when the API key of a provider (`llm`, `stt`, `tts`) is set in the environment."""
        keys = {"llm": self.llm_api_key, "stt": self.stt_api_key, "tts": self.tts_api_key}
        return bool(keys[kind].get_secret_value().strip())


class SettingsError(ValueError):
    """Invalid configuration. Lists field names and messages, never the input values."""


@lru_cache
def get_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        details = exc.errors(include_input=False, include_context=False, include_url=False)
        lines = [f"{'.'.join(str(p) for p in e['loc']) or 'settings'}: {e['msg']}" for e in details]
        raise SettingsError("invalid settings: " + "; ".join(lines)) from None
