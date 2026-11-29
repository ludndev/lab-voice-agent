import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from voicelab.core.config import DEV_LIVEKIT_API_SECRET, Settings

ENV_EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"
PROD_OK = {
    "app_env": "prod",
    "public_base_url": "https://voice.example.com",
    "admin_api_key": "a-real-admin-key",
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
    assert s.database_url.startswith("sqlite+aiosqlite:")
    assert s.cors_origins == []
    assert s.transcript_retention_days == 30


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
    assert keys == fields
