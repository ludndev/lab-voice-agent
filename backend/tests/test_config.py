import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from voicelab.core.config import DEV_LIVEKIT_API_SECRET, Settings, SettingsError, get_settings

ENV_EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"
# Read by deploy/docker-compose.yml only (not application settings).
COMPOSE_ONLY = {
    "DOCKER_DATABASE_URL",
    "API_PUBLISH_ADDR",
    "API_PUBLISH_PORT",
    "LIVEKIT_HOST_PORT_SIGNAL",
    "LIVEKIT_HOST_PORT_TCP",
    "LIVEKIT_HOST_PORT_UDP",
}
PROD_OK = {
    "app_env": "prod",
    "public_base_url": "https://voice.example.com",
    "admin_api_key": "k" * 40,
    "livekit_public_url": "wss://lk.example.com",
    "livekit_api_key": "APIreal",
    "livekit_api_secret": "x" * 40,
}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in Settings.model_fields:
        monkeypatch.delenv(key.upper(), raising=False)


def make(**kwargs: object) -> Settings:
    return Settings(_env_file=None, **kwargs)  # type: ignore[arg-type]


def test_defaults_match_dev_setup() -> None:
    s = make()
    assert s.app_env == "dev"
    assert s.get_database_url().startswith("sqlite+aiosqlite:")
    assert s.cors_origins == []
    assert s.transcript_retention_days == 30
    for bad in (-1, 36501):
        with pytest.raises(ValueError):
            Settings(_env_file=None, transcript_retention_days=bad)  # type: ignore[call-arg]
    assert Settings(_env_file=None, transcript_retention_days=36500)  # type: ignore[call-arg]


def test_comma_lists_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ORIGINS", "https://a.example, https://b.example ,")
    monkeypatch.setenv("SLACK_ALLOWED_USER_IDS", "U1,U2")
    s = make()
    assert s.cors_origins == ["https://a.example", "https://b.example"]
    assert s.slack_allowed_user_ids == ["U1", "U2"]


def test_empty_env_values_use_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ORIGINS", "")
    monkeypatch.setenv("LLM_MODEL", "")
    s = make()
    assert s.cors_origins == []
    assert s.llm_model == ""


def test_provider_key_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    s = make()
    assert s.provider_key_present("llm")
    assert not s.provider_key_present("stt")
    assert not s.provider_key_present("tts")


def test_prod_accepts_real_values() -> None:
    assert make(**PROD_OK).app_env == "prod"


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"admin_api_key": "change-me"}, "ADMIN_API_KEY"),
        ({"admin_api_key": "short"}, "ADMIN_API_KEY must be at least 32"),
        ({"admin_api_key": " change-me "}, "ADMIN_API_KEY"),
        ({"livekit_api_key": " devkey"}, "LIVEKIT_API_KEY"),
        ({"livekit_api_secret": "  " + DEV_LIVEKIT_API_SECRET}, "LIVEKIT_API_SECRET"),
        ({"livekit_public_url": "ws://lk.example.com"}, "wss://"),
        ({"livekit_api_key": "devkey"}, "LIVEKIT_API_KEY"),
        ({"livekit_api_secret": DEV_LIVEKIT_API_SECRET}, "LIVEKIT_API_SECRET"),
        ({"livekit_api_secret": "short"}, "at least 32"),
        ({"public_base_url": "http://voice.example.com"}, "https"),
    ],
)
def test_prod_refuses_dev_defaults(override: dict[str, str], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        make(**{**PROD_OK, **override})


def test_dev_allows_dev_defaults() -> None:
    make(app_env="dev", admin_api_key="change-me", livekit_api_key="devkey")


def test_no_secret_in_repr_or_str() -> None:
    secrets = {
        "admin_api_key": "adm-secret-value",
        "slack_bot_token": "xoxb-secret-value",
        "slack_app_token": "xapp-secret-value",
        "slack_signing_secret": "sign-secret-value",
        "livekit_api_secret": "lk-secret-value",
        "llm_api_key": "llm-secret-value",
        "stt_api_key": "stt-secret-value",
        "tts_api_key": "tts-secret-value",
        "database_url": "postgresql+asyncpg://u:db-secret-value@h/db",
    }
    s = make(**secrets)
    text = repr(s) + str(s)
    assert "secret-value" not in text


def test_env_example_and_settings_in_sync() -> None:
    keys = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]*)=", ENV_EXAMPLE.read_text(), re.MULTILINE))
    fields = {name.upper() for name in Settings.model_fields}
    assert keys - COMPOSE_ONLY == fields
    assert keys >= COMPOSE_ONLY


def test_failing_prod_config_never_shows_secrets() -> None:
    secrets = {
        "slack_bot_token": "xoxb-secret-value",
        "tts_api_key": "tts-secret-value",
        "llm_api_key": "llm-secret-value",
        "database_url": "postgresql+asyncpg://u:db-secret-value@h/db",
        "livekit_api_secret": "lk-secret-value",
    }
    with pytest.raises(ValidationError) as info:
        make(**{**PROD_OK, **secrets, "admin_api_key": "change-me"})
    assert "secret-value" not in str(info.value) + repr(info.value)


def test_database_url_normalised_and_hidden() -> None:
    s = make(database_url="postgres://u:pw-secret-value@h/db")
    assert s.get_database_url() == "postgresql+asyncpg://u:pw-secret-value@h/db"
    assert (
        make(database_url="postgresql://u@h/db")
        .get_database_url()
        .startswith("postgresql+asyncpg://")
    )
    assert "pw-secret-value" not in repr(s) + repr(s.model_dump()) + s.model_dump_json()


def test_unsupported_database_url_scheme() -> None:
    with pytest.raises(ValidationError, match="DATABASE_URL must start with") as info:
        make(database_url="mysql://u:pw-secret-value@h/db")
    assert "pw-secret-value" not in str(info.value)


def test_get_settings_raises_sanitized_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("TTS_API_KEY", "tts-secret-value")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-secret-value")
    monkeypatch.setenv("ADMIN_API_KEY", "change-me")
    get_settings.cache_clear()
    try:
        with pytest.raises(SettingsError, match="ADMIN_API_KEY") as info:
            get_settings()
    finally:
        get_settings.cache_clear()
    text = str(info.value) + repr(info.value) + repr(info.value.__cause__)
    assert "secret-value" not in text
    assert info.value.__suppress_context__


@pytest.mark.parametrize(
    "value",
    ["10.0.0.0/8", "127.0.0.1, ::1", "fd00::/8", "2001:db8::1", "10.1.2.3/16, 192.168.0.1"],
)
def test_trusted_proxy_ips_accepts_addresses_and_networks(value: str) -> None:
    assert make(trusted_proxy_ips=value).trusted_proxy_ips == [e.strip() for e in value.split(",")]


@pytest.mark.parametrize(
    "value", ["*", "10.0.0/8", "proxy.internal", '["10.0.0.1"]', "10.0.0.1, *", "10.0.0.0/99"]
)
def test_trusted_proxy_ips_rejects_wildcards_and_garbage(value: str) -> None:
    with pytest.raises(ValidationError) as info:
        make(trusted_proxy_ips=value)
    text = str(info.value)
    assert "TRUSTED_PROXY_IPS" in text
    assert "proxy.internal" not in text
