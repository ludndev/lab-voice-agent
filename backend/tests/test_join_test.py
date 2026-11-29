"""Offline tests for the throwaway join test page and dev token script (T-011)."""

from __future__ import annotations

import base64
import importlib.util
import json
import re
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
HTML = REPO / "scripts" / "join_test" / "index.html"
SECRET = "unit-test-secret-0123456789abcdef-0123456789"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


dev_token = _load("dev_token")


def _claims(token: str) -> dict[str, Any]:
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))


def test_token_grants_identity_and_ttl() -> None:
    now = time.time()
    claims = _claims(dev_token.mint_token("devkey", SECRET, "spike-room", "alice", 300))
    assert claims["iss"] == "devkey"
    assert claims["sub"] == "alice"
    assert claims["video"]["room"] == "spike-room"
    assert claims["video"]["roomJoin"] is True
    assert not claims["video"].get("roomAdmin")
    assert 0 < claims["exp"] - now <= 305


@pytest.mark.parametrize(
    ("key", "secret", "room", "identity", "ttl"),
    [
        ("", SECRET, "r", "i", 60),
        ("k", "", "r", "i", 60),
        ("k", SECRET, "", "i", 60),
        ("k", SECRET, "r", "", 60),
        ("k", SECRET, "r", "i", 0),
    ],
)
def test_mint_token_rejects_bad_input(
    key: str, secret: str, room: str, identity: str, ttl: int
) -> None:
    with pytest.raises(ValueError):
        dev_token.mint_token(key, secret, room, identity, ttl)


def test_run_prints_token_and_page_url_without_secret(capsys: pytest.CaptureFixture[str]) -> None:
    env = {
        "LIVEKIT_API_KEY": "devkey",
        "LIVEKIT_API_SECRET": SECRET,
        "LIVEKIT_PUBLIC_URL": "wss://lk.example.com",
        "PAGE_BASE_URL": "https://page.example.com/",
    }
    assert dev_token.run(["room1", "bob", "--ttl", "120"], env) == 0
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err
    token, page_url = out.out.split()
    assert page_url.startswith("https://page.example.com/#url=wss%3A%2F%2Flk.example.com&token=")
    assert page_url.endswith(token)


def test_run_without_public_url_prints_only_token(capsys: pytest.CaptureFixture[str]) -> None:
    env = {"LIVEKIT_API_KEY": "devkey", "LIVEKIT_API_SECRET": SECRET}
    assert dev_token.run(["room1", "bob"], env) == 0
    assert len(capsys.readouterr().out.split()) == 1


def test_run_missing_secret_fails_cleanly(capsys: pytest.CaptureFixture[str]) -> None:
    assert dev_token.run(["room1", "bob"], {}) == 2
    assert "LIVEKIT_API_SECRET" in capsys.readouterr().err


def test_html_pins_exact_version_with_integrity() -> None:
    html = HTML.read_text(encoding="utf-8")
    tag = re.search(r"<script[^>]+cdn\.jsdelivr\.net/npm/livekit-client@([^/\"]+)/[^>]*>", html)
    assert tag, "livekit-client must be loaded from the jsdelivr CDN"
    assert re.fullmatch(r"\d+\.\d+\.\d+", tag.group(1)), "version must be exact"
    assert "integrity=" in tag.group(0)


def test_html_has_no_join_or_storage_on_load() -> None:
    html = HTML.read_text(encoding="utf-8")
    assert "localStorage" not in html
    assert "sessionStorage" not in html
    assert "isSecureContext" in html
    # connect() only lives inside join(), which is only bound to the button click
    assert html.count("r.connect(") == 1
    assert 'getElementById("join")' not in html  # accessed through $()
    assert re.search(r'\$\("join"\)\.addEventListener\("click", join\)', html)
    assert not re.search(r"^\s*(await\s+)?join\(\)", html, re.M)
    body = html.split("async function join()")[1].split("async function toggleMute")[0]
    assert "r.connect(" in body


def test_html_reads_fragment_and_clears_it() -> None:
    html = HTML.read_text(encoding="utf-8")
    assert "location.hash" in html
    assert 'query.get("id")' not in html and 'get("k")' not in html
    assert re.search(r"history\.replaceState\(null, \"\", location\.pathname\)", html)


def test_html_error_survives_disconnect_and_handles_audio() -> None:
    html = HTML.read_text(encoding="utf-8")
    assert "lastError" in html.split("RoomEvent.Disconnected")[1].split("});")[0]
    assert "RoomEvent.TrackUnsubscribed" in html
    assert "startAudio" in html
    join = html.split("async function join()")[1]
    assert join.index("new AudioContext()") < join.index("await ")
    toggle = html.split("async function toggleMute")[1].split('$("join")')[0]
    assert "try {" in toggle and "catch" in toggle


def test_html_ignores_events_of_stale_rooms() -> None:
    html = HTML.read_text(encoding="utf-8")
    join = html.split("async function join()")[1].split("async function toggleMute")[0]
    assert "const r = new Room();" in join
    assert "room = r;" in join
    handler = join.split("RoomEvent.Disconnected")[1].split("});")[0]
    assert "if (r !== room) return;" in handler
    assert "await r.disconnect()" in join
    assert "if (r === room) resetUi();" in join


def test_create_room_flag_creates_the_room_with_api_options(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from livekit_fakes import FakeLiveKit

    fake = FakeLiveKit()
    seen: list[tuple[str, str, str]] = []

    def factory(url: str, key: str, secret: str) -> FakeLiveKit:
        seen.append((url, key, secret))
        return fake

    env = {"LIVEKIT_API_KEY": "devkey", "LIVEKIT_API_SECRET": SECRET}
    argv = ["room1", "bob", "--create-room"]
    assert dev_token.run(argv, env, client_factory=factory) == 0
    assert dev_token.run(argv, env, client_factory=factory) == 0  # idempotent
    assert seen[0] == ("ws://localhost:7880", "devkey", SECRET)
    assert fake.rooms == {
        "room1": {"empty_timeout": 120, "departure_timeout": 10, "max_participants": 1}
    }
    assert fake.closed
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err
    assert "room room1 ready" in out.err


def test_create_room_flag_uses_api_url_and_reports_failure(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from livekit_fakes import FakeLiveKit
    from voicelab.core.services.livekit import LiveKitError

    fake = FakeLiveKit()
    fake.fail["create_room"] = LiveKitError("create_room", code="unavailable", status=503)
    urls: list[str] = []

    def factory(url: str, key: str, secret: str) -> FakeLiveKit:
        urls.append(url)
        return fake

    env = {"LIVEKIT_API_KEY": "devkey", "LIVEKIT_API_SECRET": SECRET}
    argv = ["room1", "bob", "--create-room", "--api-url", "ws://lk.test:7880"]
    assert dev_token.run(argv, env, client_factory=factory) == 1
    assert urls == ["ws://lk.test:7880"]
    err = capsys.readouterr().err
    assert "unavailable" in err and SECRET not in err
    assert fake.closed


def test_without_the_flag_no_room_is_created() -> None:
    from livekit_fakes import FakeLiveKit

    def factory(url: str, key: str, secret: str) -> FakeLiveKit:
        raise AssertionError("must not be called")

    env = {"LIVEKIT_API_KEY": "devkey", "LIVEKIT_API_SECRET": SECRET}
    assert dev_token.run(["room1", "bob"], env, client_factory=factory) == 0
