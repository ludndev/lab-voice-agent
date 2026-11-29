from voicelab.core.config import Settings
from voicelab.core.models import ProviderConfig
from voicelab.core.providers.resolve import resolve_provider


def settings(**kwargs: str) -> Settings:
    return Settings(_env_file=None, **kwargs)  # type: ignore[call-arg, arg-type]


def test_env_is_the_fallback_when_row_is_null() -> None:
    row = ProviderConfig(kind="tts", preset="cloud-start")
    r = resolve_provider("tts", row, settings(tts_base_url="https://t", tts_voice="alloy"))
    assert (r.base_url, r.model, r.voice) == ("https://t", None, "alloy")


def test_row_wins_over_env() -> None:
    row = ProviderConfig(kind="llm", preset="custom", base_url="http://x", model="m")
    r = resolve_provider("llm", row, settings(llm_model="env-model"))
    assert (r.base_url, r.model, r.voice) == ("http://x", "m", None)


def test_env_change_is_honoured_and_missing_row_works() -> None:
    assert resolve_provider("llm", None, settings(llm_model="a")).model == "a"
    assert resolve_provider("llm", None, settings(llm_model="b")).model == "b"
    assert resolve_provider("stt", None, settings()).base_url is None


def test_voice_only_for_tts() -> None:
    assert resolve_provider("llm", None, settings(tts_voice="alloy")).voice is None


def test_blank_values_fall_back_to_env_and_to_none() -> None:
    row = ProviderConfig(kind="tts", preset="custom", base_url="  ", model="", voice="\t")
    r = resolve_provider("tts", row, settings(tts_base_url="https://t", tts_model="  "))
    assert (r.base_url, r.model, r.voice) == ("https://t", None, None)
