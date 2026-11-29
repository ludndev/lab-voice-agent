"""T-032: provider factory (offline: fake keys, no network, temp SQLite)."""

import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voicelab.api.providers import provider_view
from voicelab.core.config import Settings
from voicelab.core.db import create_engine, create_session_factory
from voicelab.core.models import Base, ProviderConfig, ProviderKind
from voicelab.core.providers.factory import (
    KEYLESS_PLACEHOLDER,
    MAX_BASE_URL_LEN,
    ProviderBuildError,
    ResolvedProviderSet,
    build_livekit_providers,
    resolve_all,
)
from voicelab.core.providers.resolve import (
    PRESET_DEFAULTS,
    has_forbidden_chars,
    is_local_url,
    normalize_base_url,
    normalize_language,
)

# Fake keys are built at runtime (never token-shaped literals in the source).
LLM_KEY = "-".join(["fake", "llm", "value", "1" * 12])
STT_KEY = "-".join(["fake", "stt", "value", "2" * 12])
TTS_KEY = "-".join(["fake", "tts", "value", "3" * 12])
ALL_KEYS = (LLM_KEY, STT_KEY, TTS_KEY)

Factory = async_sessionmaker[AsyncSession]


def make_settings(**kwargs: Any) -> Settings:
    base: dict[str, Any] = {
        "llm_base_url": "https://llm.example.com/v1",
        "llm_model": "env-llm",
        "stt_base_url": "https://stt.example.com/v1",
        "stt_model": "env-stt",
        "tts_base_url": "https://tts.example.com/v1",
        "tts_model": "env-tts",
        "tts_voice": "env-voice",
        "llm_api_key": LLM_KEY,
        "stt_api_key": STT_KEY,
        "tts_api_key": TTS_KEY,
    }
    base.update(kwargs)
    return Settings(_env_file=None, **base)  # type: ignore[call-arg, arg-type]


@pytest.fixture
async def factory(tmp_path: Path) -> AsyncIterator[Factory]:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'p.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield create_session_factory(engine)
    await engine.dispose()


async def put_row(factory: Factory, kind: str, **values: Any) -> None:
    async with factory() as s:
        row = await s.get(ProviderConfig, kind)
        if row is None:
            row = ProviderConfig(kind=kind)
            s.add(row)
        for k, v in values.items():
            setattr(row, k, v)
        await s.commit()


# --- resolution ---------------------------------------------------------------------------


async def test_env_only_without_rows(factory: Factory) -> None:
    async with factory() as s:
        r = await resolve_all(s, make_settings())
    assert (r.llm.base_url, r.llm.model, r.llm.voice) == (
        "https://llm.example.com/v1",
        "env-llm",
        None,
    )
    assert (r.stt.base_url, r.stt.model, r.stt.voice) == (
        "https://stt.example.com/v1",
        "env-stt",
        None,
    )
    assert (r.tts.base_url, r.tts.model, r.tts.voice) == (
        "https://tts.example.com/v1",
        "env-tts",
        "env-voice",
    )
    assert r.problems() == []
    assert (r.llm.has_key, r.stt.has_key, r.tts.has_key) == (True, True, True)


async def test_row_wins_blank_falls_back_voice_only_tts(factory: Factory) -> None:
    await put_row(
        factory, "llm", preset="custom", base_url="http://row-llm/v1", model="  ", voice="x"
    )
    await put_row(factory, "tts", preset="custom", model="row-tts", voice="row-voice")
    async with factory() as s:
        r = await resolve_all(s, make_settings())
    assert r.llm.base_url == "http://row-llm/v1"
    assert r.llm.model == "env-llm"  # blank row value -> env
    assert r.llm.voice is None  # voice exists for tts only
    assert (r.tts.model, r.tts.voice) == ("row-tts", "row-voice")
    assert r.tts.base_url == "https://tts.example.com/v1"


async def test_reread_on_every_call_without_caching(factory: Factory) -> None:
    await put_row(factory, "llm", preset="custom", model="first")
    async with factory() as s:  # one long-lived session, as a worker could hold
        assert (await resolve_all(s, make_settings())).llm.model == "first"
        await put_row(factory, "llm", model="second")
        assert (await resolve_all(s, make_settings())).llm.model == "second"
        # environment changes are honoured too
        assert (await resolve_all(s, make_settings(tts_voice="other"))).tts.voice == "other"


async def test_language_defaults_and_validation(factory: Factory) -> None:
    await put_row(factory, "tts", preset="local")
    await put_row(factory, "stt", preset="local")
    env = make_settings(tts_voice="")
    async with factory() as s:
        fr = await resolve_all(s, env)
        en = await resolve_all(s, env, "en")
        assert (fr.language, fr.stt.language) == ("fr", "fr")
        assert (en.language, en.stt.language, en.tts.language) == ("en", "en", "en")
        assert fr.tts.voice == PRESET_DEFAULTS["local"]["tts"]["voice"]["fr"]
        assert en.tts.voice == PRESET_DEFAULTS["local"]["tts"]["voice"]["en"]
        # an explicit voice stays overridable
        assert (await resolve_all(s, make_settings(tts_voice="mine"), "en")).tts.voice == "mine"
        with pytest.raises(ProviderBuildError, match="unsupported language"):
            await resolve_all(s, env, "de")


async def test_preset_defaults_are_the_last_layer(factory: Factory) -> None:
    empty = make_settings(llm_base_url="", llm_model="", stt_base_url="", stt_model="")
    await put_row(factory, "llm", preset="cloud-start")
    async with factory() as s:
        r = await resolve_all(s, empty)
    assert r.llm.base_url == PRESET_DEFAULTS["cloud-start"]["llm"]["base_url"]
    assert r.llm.model is None  # no default model: the owner/admin chooses
    assert r.stt.base_url is None


# --- building -----------------------------------------------------------------------------


async def test_build_mixed_arguments_reach_livekit_objects(factory: Factory) -> None:
    await put_row(factory, "tts", preset="mixed", model="tts-m", voice="v1")
    async with factory() as s:
        r = await resolve_all(s, make_settings(), "en")
    p = build_livekit_providers(r, make_settings())
    assert p.llm.model == "env-llm"
    assert p.llm._client.base_url.host == "llm.example.com"
    assert p.llm._client.api_key == LLM_KEY
    assert p.stt.model == "env-stt"
    assert p.stt._opts.languages == ["en"]
    assert p.stt._client.base_url.host == "stt.example.com"
    assert p.stt._client.api_key == STT_KEY
    assert p.tts.model == "tts-m"
    assert p.tts._opts.voice == "v1"
    assert p.tts._client.base_url.host == "tts.example.com"
    assert p.tts._client.api_key == TTS_KEY


async def test_language_override_at_build_time(factory: Factory) -> None:
    async with factory() as s:
        r = await resolve_all(s, make_settings())
    assert build_livekit_providers(r, make_settings()).stt._opts.languages == ["fr"]
    assert build_livekit_providers(r, make_settings(), "en").stt._opts.languages == ["en"]
    with pytest.raises(ProviderBuildError):
        build_livekit_providers(r, make_settings(), "xx")


async def test_build_local_preset_without_keys(factory: Factory) -> None:
    for kind in ("llm", "stt", "tts"):
        await put_row(factory, kind, preset="local", model=f"m-{kind}")
    env = make_settings(
        llm_base_url="",
        stt_base_url="",
        tts_base_url="",
        tts_voice="",
        llm_api_key="",
        stt_api_key="",
        tts_api_key="",
    )
    async with factory() as s:
        r = await resolve_all(s, env)
    assert not (r.llm.has_key or r.stt.has_key or r.tts.has_key)
    p = build_livekit_providers(r, env)
    assert p.llm._client.base_url.host == "ollama"
    assert p.llm._client.api_key == KEYLESS_PLACEHOLDER
    assert p.tts._opts.voice == PRESET_DEFAULTS["local"]["tts"]["voice"]["fr"]
    assert p.stt._opts.languages == ["fr"]


async def test_missing_values_raise_non_secret_errors(factory: Factory) -> None:
    async with factory() as s:
        r = await resolve_all(s, make_settings(stt_base_url="", llm_model="", tts_voice=""))
    with pytest.raises(ProviderBuildError) as exc:
        build_livekit_providers(r, make_settings())
    msg = str(exc.value)
    assert "stt: base_url is not set" in msg and "llm: model is not set" in msg
    assert not any(k in msg for k in ALL_KEYS)

    async with factory() as s:
        r = await resolve_all(s, make_settings(tts_voice=""))
    with pytest.raises(ProviderBuildError, match="tts: voice is not set"):
        build_livekit_providers(r, make_settings())


async def test_missing_key_for_remote_endpoint_and_bad_url(factory: Factory) -> None:
    async with factory() as s:
        r = await resolve_all(s, make_settings(stt_api_key=""))
        bad = await resolve_all(s, make_settings(llm_base_url="ftp://x"))
    with pytest.raises(ProviderBuildError, match="STT_API_KEY is not set"):
        build_livekit_providers(r, make_settings(stt_api_key=""))
    with pytest.raises(ProviderBuildError, match="llm: base_url must start with http"):
        build_livekit_providers(bad, make_settings())


# --- no key anywhere ----------------------------------------------------------------------


async def test_no_key_in_resolved_set_repr_or_metadata(factory: Factory) -> None:
    env = make_settings()
    async with factory() as s:
        r = await resolve_all(s, env)
    meta = r.to_dispatch_metadata()
    blob = json.dumps(meta) + repr(r) + str(r) + repr(r.llm)
    for key in ALL_KEYS:
        assert key not in blob
    assert set(meta) == {"version", "language", "llm", "stt", "tts"}
    for part in ("llm", "stt", "tts"):
        assert set(meta[part]) == {"preset", "base_url", "model", "voice", "has_key"}


# --- dispatch metadata --------------------------------------------------------------------


async def metadata(factory: Factory) -> dict[str, Any]:
    await put_row(factory, "tts", preset="cloud-start", voice="nova")
    async with factory() as s:
        return (await resolve_all(s, make_settings(), "en")).to_dispatch_metadata()


async def test_metadata_round_trip(factory: Factory) -> None:
    meta = await metadata(factory)
    back = ResolvedProviderSet.from_dispatch_metadata(json.loads(json.dumps(meta)))
    assert back.to_dispatch_metadata() == meta
    assert (back.language, back.stt.language, back.tts.voice, back.llm.voice) == (
        "en",
        "en",
        "nova",
        None,
    )
    # the worker builds from the round-tripped value with its own environment
    assert build_livekit_providers(back, make_settings()).tts._opts.voice == "nova"


async def test_metadata_rejections(factory: Factory) -> None:
    meta = await metadata(factory)

    def mutate(fn: Callable[[dict[str, Any]], object]) -> dict[str, Any]:
        copy = json.loads(json.dumps(meta))
        fn(copy)
        return copy

    bad: list[dict[str, Any]] = [
        mutate(lambda m: m.update(api_key="x")),
        mutate(lambda m: m["llm"].update(api_key="x")),
        mutate(lambda m: m["tts"].update(extra=1)),
        mutate(lambda m: m.pop("stt")),
        mutate(lambda m: m["llm"].pop("has_key")),
        mutate(lambda m: m.update(version=2)),
        mutate(lambda m: m.update(language="de")),
        mutate(lambda m: m["llm"].update(has_key="yes")),
        mutate(lambda m: m["llm"].update(model=5)),
        mutate(lambda m: m["llm"].update(base_url="h" * (MAX_BASE_URL_LEN + 1))),
        mutate(lambda m: m["tts"].update(voice="v" * 101)),
        mutate(lambda m: m["llm"].update(voice="not-for-llm")),
    ]
    for item in bad:
        with pytest.raises(ProviderBuildError, match="invalid provider metadata"):
            ResolvedProviderSet.from_dispatch_metadata(item)
    with pytest.raises(ProviderBuildError):
        ResolvedProviderSet.from_dispatch_metadata("nope")  # type: ignore[arg-type]


async def test_metadata_error_does_not_echo_values(factory: Factory) -> None:
    meta = await metadata(factory)
    meta["llm"]["model"] = 123456789
    meta["llm"]["leaked"] = LLM_KEY
    with pytest.raises(ProviderBuildError) as exc:
        ResolvedProviderSet.from_dispatch_metadata(meta)
    assert LLM_KEY not in str(exc.value) and "123456789" not in str(exc.value)


# --- presets table ------------------------------------------------------------------------


def test_preset_table_sanity() -> None:
    assert {"cloud-start", "local", "mixed", "custom"} <= set(PRESET_DEFAULTS)
    for kinds in PRESET_DEFAULTS.values():
        assert set(kinds) <= {"llm", "stt", "tts"}
        for kind, fields in kinds.items():
            assert set(fields) <= {"base_url", "model", "voice"}
            if "voice" in fields:
                assert kind == "tts"
                assert set(fields["voice"]) == {"fr", "en"}
            if "base_url" in fields:
                assert fields["base_url"].startswith(("http://", "https://"))
    assert PRESET_DEFAULTS["cloud-start"]["llm"]["base_url"] == "https://openrouter.ai/api/v1"
    # nothing is coded for the cloud STT/TTS until the owner chooses
    assert set(PRESET_DEFAULTS["cloud-start"]) == {"llm"}
    assert PRESET_DEFAULTS["mixed"] == {}


# --- one resolution for the admin view and the agent (review) -----------------------------

ENV_VARIANTS: list[dict[str, Any]] = [
    {},
    {
        "llm_base_url": "",
        "llm_model": "",
        "stt_base_url": "",
        "stt_model": "",
        "tts_base_url": "",
        "tts_model": "",
        "tts_voice": "",
    },
]


@pytest.mark.parametrize("env_kwargs", ENV_VARIANTS)
@pytest.mark.parametrize("preset", [None, "cloud-start", "local", "mixed", "custom", "weird"])
async def test_admin_effective_equals_factory_resolution(
    factory: Factory, preset: str | None, env_kwargs: dict[str, Any]
) -> None:
    """A missing row (preset=None) and every preset resolve identically in both places."""
    if preset is not None:
        for kind in ("llm", "stt", "tts"):
            await put_row(factory, kind, preset=preset)
    env = make_settings(**env_kwargs)
    async with factory() as s:
        r = await resolve_all(s, env)
        for kind in ProviderKind:
            row = await s.get(ProviderConfig, kind.value)
            view = provider_view(kind, row, env)
            got = getattr(r, kind.value)
            assert (view.effective.base_url, view.effective.model, view.effective.voice) == (
                got.base_url,
                got.model,
                got.voice,
            )
            assert view.preset.value == got.preset


async def test_missing_rows_default_to_cloud_start_with_openrouter_llm(factory: Factory) -> None:
    async with factory() as s:
        r = await resolve_all(s, make_settings(llm_base_url=""))
    assert r.llm.preset == "cloud-start"
    assert r.llm.base_url == "https://openrouter.ai/api/v1"


async def test_local_preset_default_reaches_the_agent_and_the_view(factory: Factory) -> None:
    await put_row(factory, "llm", preset="local", model="m")
    env = make_settings(llm_base_url="")
    async with factory() as s:
        r = await resolve_all(s, env)
        view = provider_view(ProviderKind.LLM, await s.get(ProviderConfig, "llm"), env)
    assert r.llm.base_url == view.effective.base_url == "http://ollama:11434/v1"


@pytest.mark.parametrize(
    ("url", "local"),
    [
        ("http://localhost:11434/v1", True),
        ("http://127.0.0.1/v1", True),
        ("http://[::1]:8000/v1", True),
        ("http://10.1.2.3/v1", True),
        ("http://192.168.1.5/v1", True),
        ("http://ollama:11434/v1", True),
        ("http://host.docker.internal/v1", True),
        ("http://169.254.169.254/v1", False),
        ("http://[fe80::1]/v1", False),
        ("http://8.8.8.8/v1", False),
        ("http://[2001:4860:4860::8888]/v1", False),
        ("https://api.example.com/v1", False),
        ("http://0.0.0.0/v1", False),
        ("http://ollama.local/v1", True),
        ("http://ollama.internal:11434/v1", True),
        ("http://box.lan/v1", True),
        ("http://nas.home.arpa/v1", True),
        ("http://pc.localdomain/v1", True),
        ("http://localhost./v1", True),
        ("http://100.64.0.1/v1", True),
        ("http://100.127.255.254/v1", True),
        ("http://100.128.0.1/v1", False),
        ("http://[2002:c0a8:0101::1]/v1", False),
        ("http://[::ffff:8.8.8.8]/v1", False),
        ("http://[::ffff:10.0.0.1]/v1", True),
        ("https://local.example.com/v1", False),
        ("http://evil-local.com/v1", False),
    ],
)
def test_local_endpoint_detection(url: str, local: bool) -> None:
    assert is_local_url(url) is local


async def test_public_ip_needs_a_key(factory: Factory) -> None:
    env = make_settings(llm_base_url="http://8.8.8.8/v1", llm_api_key="")
    async with factory() as s:
        r = await resolve_all(s, env)
    with pytest.raises(ProviderBuildError, match="LLM_API_KEY is not set"):
        build_livekit_providers(r, env)


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://user:pw@x.example.com/v1",
        "https://x.example.com/v1?a=1",
        "ftp://x/v1",
        "http://a b/",
    ],
)
async def test_unsafe_base_urls_are_rejected_without_echo(factory: Factory, bad_url: str) -> None:
    env = make_settings(llm_base_url=bad_url)
    async with factory() as s:
        r = await resolve_all(s, env)
    with pytest.raises(ProviderBuildError) as exc:
        build_livekit_providers(r, env)
    assert "pw" not in str(exc.value) and "x.example.com" not in str(exc.value)
    meta = await metadata(factory)
    meta["llm"]["base_url"] = bad_url
    with pytest.raises(ProviderBuildError, match="invalid provider metadata"):
        ResolvedProviderSet.from_dispatch_metadata(meta)


async def test_base_url_is_normalized_and_preset_restricted(factory: Factory) -> None:
    env = make_settings(llm_base_url="HTTPS://LLM.Example.com/v1/")
    async with factory() as s:
        r = await resolve_all(s, env)
    assert r.llm.base_url == normalize_base_url("https://llm.example.com/v1")
    meta = await metadata(factory)
    meta["llm"]["preset"] = "made-up"
    with pytest.raises(ProviderBuildError, match="invalid provider metadata"):
        ResolvedProviderSet.from_dispatch_metadata(meta)


async def test_extra_field_names_are_not_echoed(factory: Factory) -> None:
    meta = await metadata(factory)
    secret_name = "-".join(["field", "named", "like", "a", "secret"])
    meta[secret_name] = 1
    meta["llm"][secret_name] = 1
    with pytest.raises(ProviderBuildError) as exc:
        ResolvedProviderSet.from_dispatch_metadata(meta)
    assert secret_name not in str(exc.value)
    assert "unknown field" in str(exc.value)


async def test_llm_read_timeout_is_configurable(factory: Factory) -> None:
    async with factory() as s:
        r = await resolve_all(s, make_settings())
    default = build_livekit_providers(r, make_settings())
    slow = build_livekit_providers(r, make_settings(), llm_read_timeout_s=30)
    assert default.llm._client._client.timeout.read == 5.0
    assert slow.llm._client._client.timeout.read == 30.0


# --- round 2: preset URL defaults, language in the view, key hygiene ----------------------


def test_shipped_default_has_no_llm_base_url() -> None:
    assert Settings(_env_file=None).llm_base_url == ""  # type: ignore[call-arg]


@pytest.mark.parametrize(
    ("preset", "expected"),
    [("local", "http://ollama:11434/v1"), ("cloud-start", "https://openrouter.ai/api/v1")],
)
async def test_preset_supplies_llm_url_with_default_settings(
    factory: Factory, preset: str, expected: str
) -> None:
    await put_row(factory, "llm", preset=preset)
    env = Settings(_env_file=None, llm_api_key=LLM_KEY)  # type: ignore[call-arg, arg-type]
    async with factory() as s:
        r = await resolve_all(s, env)
        view = provider_view(ProviderKind.LLM, await s.get(ProviderConfig, "llm"), env)
    assert r.llm.base_url == view.effective.base_url == expected


async def test_explicit_llm_base_url_still_wins(factory: Factory) -> None:
    await put_row(factory, "llm", preset="local")
    env = Settings(_env_file=None, llm_base_url="https://mine.example.com/v1")  # type: ignore[call-arg, arg-type]
    async with factory() as s:
        r = await resolve_all(s, env)
        view = provider_view(ProviderKind.LLM, await s.get(ProviderConfig, "llm"), env)
    assert r.llm.base_url == view.effective.base_url == "https://mine.example.com/v1"


async def test_view_voice_follows_language(factory: Factory) -> None:
    await put_row(factory, "tts", preset="local")
    env = make_settings(tts_voice="")
    async with factory() as s:
        row = await s.get(ProviderConfig, "tts")
        en_view = provider_view(ProviderKind.TTS, row, env, "en")
        runtime = await resolve_all(s, env, "en")
        assert en_view.effective.voice == runtime.tts.voice
        assert provider_view(ProviderKind.TTS, row, env).effective.voice != runtime.tts.voice


async def test_plain_http_with_real_key_to_non_local_is_refused(factory: Factory) -> None:
    for url in ("http://api.example.com/v1", "http://8.8.8.8/v1"):
        env = make_settings(llm_base_url=url)
        async with factory() as s:
            r = await resolve_all(s, env)
        with pytest.raises(ProviderBuildError, match="plain http") as exc:
            build_livekit_providers(r, env)
        assert LLM_KEY not in str(exc.value) and "example.com" not in str(exc.value)
    # local endpoints may use http, with a key too
    local = make_settings(llm_base_url="http://ollama:11434/v1")
    async with factory() as s:
        build_livekit_providers(await resolve_all(s, local), local)


@pytest.mark.parametrize("bad", [0, 0.0, -1.0])
async def test_invalid_llm_timeout_is_refused(factory: Factory, bad: float) -> None:
    async with factory() as s:
        r = await resolve_all(s, make_settings())
    with pytest.raises(ProviderBuildError, match="llm_read_timeout_s"):
        build_livekit_providers(r, make_settings(), llm_read_timeout_s=bad)


async def test_metadata_version_strict_and_no_control_chars(factory: Factory) -> None:
    meta = await metadata(factory)
    for mutate in (
        lambda m: m.update(version=True),
        lambda m: m["llm"].update(model="a\nb"),
        lambda m: m["tts"].update(voice="a\x00b"),
    ):
        bad = json.loads(json.dumps(meta))
        mutate(bad)
        with pytest.raises(ProviderBuildError, match="invalid provider metadata"):
            ResolvedProviderSet.from_dispatch_metadata(bad)


def test_whitespace_only_key_is_not_present() -> None:
    env = Settings(_env_file=None, llm_api_key="   ", stt_api_key=STT_KEY)  # type: ignore[call-arg, arg-type]
    assert not env.provider_key_present("llm")
    assert env.provider_key_present("stt")


# --- round 3 ------------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["ollama.local", "box.lan", "localhost.", "100.64.3.4"])
async def test_local_suffix_hosts_work_without_key_and_with_key_over_http(
    factory: Factory, host: str
) -> None:
    for key in ("", LLM_KEY):
        env = make_settings(llm_base_url=f"http://{host}:11434/v1", llm_api_key=key)
        async with factory() as s:
            r = await resolve_all(s, env)
        built = build_livekit_providers(r, env)
        assert built.llm._client.api_key == (key or KEYLESS_PLACEHOLDER)


async def test_error_messages_name_the_escape_routes_without_values(factory: Factory) -> None:
    env = make_settings(llm_base_url="http://api.example.com/v1")
    async with factory() as s:
        r = await resolve_all(s, env)
    with pytest.raises(ProviderBuildError) as exc:
        build_livekit_providers(r, env)
    msg = str(exc.value)
    assert "use https" in msg and ".local" in msg and "api.example.com" not in msg
    nokey = make_settings(llm_base_url="https://api.example.com/v1", llm_api_key="")
    async with factory() as s:
        r = await resolve_all(s, nokey)
    with pytest.raises(ProviderBuildError, match="optional only for local endpoints"):
        build_livekit_providers(r, nokey)


@pytest.mark.parametrize(
    "host",
    ["134744072", "0x08080808", "010.0.0.1", "1.2.3", "0x7f.1", "8.8.8"],
)
def test_noncanonical_ipv4_hosts_are_rejected(host: str) -> None:
    with pytest.raises(ValueError, match="canonical"):
        normalize_base_url(f"http://{host}/v1")


def test_canonical_hosts_stay_valid() -> None:
    assert normalize_base_url("http://8.8.8.8/v1") == "http://8.8.8.8/v1"
    assert normalize_base_url("http://deadbeef.example.com/v1")
    assert normalize_base_url("http://[::1]:8000/v1")


async def test_local_preset_with_environment_cloud_url_is_flagged(factory: Factory) -> None:
    await put_row(factory, "llm", preset="local", model="m")
    old_env = make_settings(llm_base_url="https://openrouter.ai/api/v1")
    async with factory() as s:
        r = await resolve_all(s, old_env)
        view = provider_view(ProviderKind.LLM, await s.get(ProviderConfig, "llm"), old_env)
    assert r.llm.env_overrides_local
    assert any("LLM_BASE_URL" in p for p in r.problems())
    with pytest.raises(ProviderBuildError, match="LLM_BASE_URL"):
        build_livekit_providers(r, old_env)
    assert view.warning and "LLM_BASE_URL" in view.warning
    # a local environment URL, an admin URL or another preset are fine
    for env, row in (
        (make_settings(llm_base_url="http://ollama:11434/v1"), {"preset": "local"}),
        (old_env, {"preset": "local", "base_url": "http://box.lan/v1"}),
        (old_env, {"preset": "cloud-start", "base_url": None}),
    ):
        await put_row(factory, "llm", **row)
        async with factory() as s:
            ok = await resolve_all(s, env)
            v = provider_view(ProviderKind.LLM, await s.get(ProviderConfig, "llm"), env)
        assert not ok.llm.env_overrides_local and v.warning is None


def test_language_normalisation_is_shared() -> None:
    assert [normalize_language(x) for x in ("FR", " en ", "de", None, "")] == [
        "fr",
        "en",
        "fr",
        "fr",
        "fr",
    ]


async def test_uppercase_language_behaves_the_same_in_view_and_factory(factory: Factory) -> None:
    await put_row(factory, "tts", preset="local")
    env = make_settings(tts_voice="")
    async with factory() as s:
        row = await s.get(ProviderConfig, "tts")
        view = provider_view(ProviderKind.TTS, row, env, "EN")
        runtime = await resolve_all(s, env, " EN ")
    assert (
        view.effective.voice == runtime.tts.voice == PRESET_DEFAULTS["local"]["tts"]["voice"]["en"]
    )
    # the view falls back to fr for an unsupported language; the factory refuses an explicit one
    async with factory() as s:
        row = await s.get(ProviderConfig, "tts")
        assert (
            provider_view(ProviderKind.TTS, row, env, "de").effective.voice
            == (PRESET_DEFAULTS["local"]["tts"]["voice"]["fr"])
        )
        with pytest.raises(ProviderBuildError):
            await resolve_all(s, env, "de")


@pytest.mark.parametrize("bad", [float("inf"), float("nan"), True, "5", -0.5])
async def test_timeout_must_be_finite_positive_number(factory: Factory, bad: Any) -> None:
    async with factory() as s:
        r = await resolve_all(s, make_settings())
    with pytest.raises(ProviderBuildError, match="llm_read_timeout_s"):
        build_livekit_providers(r, make_settings(), llm_read_timeout_s=bad)
    assert build_livekit_providers(r, make_settings(), llm_read_timeout_s=12).llm is not None


@pytest.mark.parametrize("char", ["\u200b", "\u202e", "\u2028", "\u2029", "\x07", "\x85"])
def test_shared_control_char_check(char: str) -> None:
    assert has_forbidden_chars(f"a{char}b")
    with pytest.raises(ValueError):
        normalize_base_url(f"http://a{char}b.example.com/v1")


async def test_metadata_rejects_invisible_characters(factory: Factory) -> None:
    meta = await metadata(factory)
    for field, part in (("model", "llm"), ("voice", "tts"), ("base_url", "stt")):
        bad = json.loads(json.dumps(meta))
        bad[part][field] = "http://x.example.com/v1\u200b" if field == "base_url" else "a\u200bb"
        with pytest.raises(ProviderBuildError, match="invalid provider metadata"):
            ResolvedProviderSet.from_dispatch_metadata(bad)


def test_admin_input_uses_the_same_invisible_char_check() -> None:
    from pydantic import ValidationError

    from voicelab.api.providers import ProviderIn

    for field in ("model", "voice", "base_url"):
        value = "https://x.example.com/v1\u200b" if field == "base_url" else "a\u200bb"
        with pytest.raises(ValidationError):
            ProviderIn(preset="custom", **{field: value})  # type: ignore[arg-type]
