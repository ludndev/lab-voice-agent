"""Offline tests for scripts/slack_spike.py: mocked WebClient, fixture payloads, no network."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import yaml
from slack_sdk.errors import SlackApiError

REPO = Path(__file__).resolve().parents[2]


def _load_spike() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "slack_spike", REPO / "scripts" / "slack_spike.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["slack_spike"] = module
    spec.loader.exec_module(module)
    return module


spike = _load_spike()

SLASH_COMMAND: dict[str, Any] = {
    "command": "/callme",
    "text": "point rapide",
    "user_id": "U111",
    "channel_id": "C222",
    "team_id": "T333",
    "response_url": "https://hooks.slack.com/commands/T333/1/xyz",
    "trigger_id": "13345224609.738474920.8088930838d88f008e0",
}

CALL_REJECTED: dict[str, Any] = {
    "type": "call_rejected",
    "call_id": "R123ABC456",
    "user_id": "U111",
    "channel_id": "D123ABC456",
    "external_unique_id": "123-456-7890",
}


def slack_error(code: str) -> SlackApiError:
    return SlackApiError(message=code, response={"ok": False, "error": code})


def make_client() -> AsyncMock:
    client = AsyncMock()
    client.calls_add.return_value = {"ok": True, "call": {"id": "R1", "join_url": "x"}}
    client.calls_info.return_value = {
        "ok": True,
        "call": {"id": "R1", "users": [{"slack_id": "U111"}]},
    }
    client.chat_postMessage.return_value = {"ok": True}
    client.conversations_open.return_value = {"ok": True, "channel": {"id": "D999"}}
    return client


@pytest.fixture
def config() -> Any:
    return spike.SpikeConfig(public_base_url="https://lab.example.test")


@pytest.fixture
def report() -> Any:
    return spike.SpikeReport()


async def test_callme_acks_then_calls_add_and_posts_call_block(config: Any, report: Any) -> None:
    client, ack, respond = make_client(), AsyncMock(), AsyncMock()
    await spike.make_callme_handler(config, report)(
        ack=ack, command=SLASH_COMMAND, client=client, respond=respond
    )
    ack.assert_awaited_once_with()
    kwargs = client.calls_add.await_args_list[-1].kwargs
    assert kwargs["created_by"] == "U111"
    assert kwargs["users"] == [{"slack_id": "U111"}]
    assert kwargs["title"] == "Voicelab: point rapide"
    assert (
        kwargs["join_url"]
        == f"https://lab.example.test/join/?id={kwargs['external_unique_id']}&k=spike"
    )
    post = client.chat_postMessage.await_args_list[-1].kwargs
    assert post["channel"] == "C222"
    assert post["blocks"] == [{"type": "call", "call_id": "R1"}]
    respond.assert_not_awaited()
    assert report.created_call_ids == ["R1"]


async def test_callme_falls_back_to_in_channel_response(config: Any, report: Any) -> None:
    client, ack, respond = make_client(), AsyncMock(), AsyncMock()
    client.chat_postMessage.side_effect = slack_error("channel_not_found")
    respond.return_value = SimpleNamespace(status_code=404, body="channel_not_found")
    await spike.make_callme_handler(config, report)(
        ack=ack, command={**SLASH_COMMAND, "channel_id": "G222"}, client=client, respond=respond
    )
    respond.assert_awaited_once()
    assert respond.await_args_list[-1].kwargs["response_type"] == "in_channel"
    assert respond.await_args_list[-1].kwargs["blocks"] == [{"type": "call", "call_id": "R1"}]
    steps = [o["step"] for o in report.observations["q1_card_with_join_button"]]
    assert "respond_in_channel_fallback" in steps
    fallback = report.observations["q1_card_with_join_button"][-1]
    assert fallback["ok"] is False
    assert fallback["status_code"] == 404
    assert fallback["body"] == "channel_not_found"


async def test_callme_reports_calls_add_failure(config: Any, report: Any) -> None:
    client, ack, respond = make_client(), AsyncMock(), AsyncMock()
    client.calls_add.side_effect = slack_error("missing_scope")
    await spike.make_callme_handler(config, report)(
        ack=ack, command=SLASH_COMMAND, client=client, respond=respond
    )
    ack.assert_awaited_once()
    client.chat_postMessage.assert_not_awaited()
    assert respond.await_args_list[-1].kwargs["response_type"] == "ephemeral"
    assert report.observations["q6_free_or_sandbox_workspace"][0]["error"] == "missing_scope"


async def test_empty_reason_gives_plain_title(config: Any, report: Any) -> None:
    client = make_client()
    await spike.make_callme_handler(config, report)(
        ack=AsyncMock(), command={**SLASH_COMMAND, "text": ""}, client=client, respond=AsyncMock()
    )
    assert client.calls_add.await_args_list[-1].kwargs["title"] == "Voicelab"


async def test_call_rejected_is_recorded(report: Any) -> None:
    await spike.make_call_rejected_handler(report)(event=CALL_REJECTED)
    (obs,) = report.observations["q5_call_rejected_socket_mode"]
    assert obs["received"] is True
    assert obs["call_id"] == "R123ABC456"
    assert obs["external_unique_id"] == "123-456-7890"


async def test_dm_path_opens_conversation_adds_call_and_posts(config: Any, report: Any) -> None:
    client = make_client()
    assert await spike.start_dm_call(client, config, report, "U777", "U555", "demo") is True
    assert client.conversations_open.await_args_list[-1].kwargs == {"users": "U777"}
    add = client.calls_add.await_args_list[-1].kwargs
    assert add["users"] == [{"slack_id": "U777"}]
    assert add["created_by"] == "U555"
    assert add["created_by"] != add["users"][0]["slack_id"]
    assert client.chat_postMessage.await_args_list[-1].kwargs["channel"] == "D999"
    assert client.chat_postMessage.await_args_list[-1].kwargs["blocks"] == [
        {"type": "call", "call_id": "R1"}
    ]
    assert report.observations["q4_app_initiated_dm"][0]["ok"] is True


async def test_dm_path_failure_is_reported(config: Any, report: Any) -> None:
    client = make_client()
    client.chat_postMessage.side_effect = slack_error("channel_not_found")
    assert await spike.start_dm_call(client, config, report, "U777", "U555") is False
    obs = report.observations["q4_app_initiated_dm"][0]
    assert obs == {**obs, "ok": False, "error": "channel_not_found"}


async def test_end_created_calls(report: Any) -> None:
    client = make_client()
    report.created_call_ids = ["R1", "R2"]
    client.calls_end.side_effect = [None, slack_error("inactive_call")]
    await spike.end_created_calls(client, report)
    assert client.calls_end.await_count == 2


def test_report_json_covers_six_questions(tmp_path: Path) -> None:
    path = tmp_path / "results.json"
    rep = spike.SpikeReport(path=path)
    rep.record("q5_call_rejected_socket_mode", received=True)
    data = json.loads(path.read_text())
    assert len(data["questions"]) == 6


def test_report_never_contains_token_shaped_values(tmp_path: Path) -> None:
    path = tmp_path / "results.json"
    rep = spike.SpikeReport(path=path)
    fake_bot = "xox" + "b-123456-abcdef"  # built at runtime: not a real token
    fake_app = "xa" + "pp-1-A0B-123-deadbeef"
    rep.meta["oops"] = fake_bot
    rep.record("q6_free_or_sandbox_workspace", error=f"bad {fake_app} token")
    text = path.read_text()
    assert not re.search(r"xox[a-z]-|xapp-", text)
    assert "[redacted-token]" in text


async def test_callme_invites_second_account_when_configured(report: Any) -> None:
    cfg = spike.SpikeConfig(public_base_url="https://lab.example.test", invitee_id="U999")
    client = make_client()
    await spike.make_callme_handler(cfg, report)(
        ack=AsyncMock(), command=SLASH_COMMAND, client=client, respond=AsyncMock()
    )
    add = client.calls_add.await_args_list[-1].kwargs
    assert add["created_by"] == "U111"
    assert add["users"] == [{"slack_id": "U999"}]
    assert report.observations["q3_mobile_notification"][0]["caller_is_invitee"] is False


async def test_same_creator_and_invitee_is_flagged(config: Any, report: Any) -> None:
    await spike.make_callme_handler(config, report)(
        ack=AsyncMock(), command=SLASH_COMMAND, client=make_client(), respond=AsyncMock()
    )
    assert report.observations["q3_mobile_notification"][0]["caller_is_invitee"] is True


async def test_end_call() -> None:
    client = make_client()
    assert await spike.end_call(client, "R1") is True
    client.calls_end.assert_awaited_once_with(id="R1", duration=0)
    client.calls_end.side_effect = slack_error("inactive_call")
    assert await spike.end_call(client, "R1") is False


def test_parse_args_from_and_end() -> None:
    args = spike.parse_args(["--dm", "U1", "--from", "U2", "--listen"])
    assert (args.dm, args.caller, args.listen) == ("U1", "U2", True)
    assert spike.parse_args(["--end", "R9"]).end == "R9"


def test_config_reads_caller_and_invitee_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://a.example.test")
    monkeypatch.setenv("SPIKE_CALLER_ID", "U1")
    monkeypatch.setenv("SPIKE_INVITEE_ID", "U2")
    cfg = spike.SpikeConfig.from_env()
    assert (cfg.caller_id, cfg.invitee_id) == ("U1", "U2")


def test_config_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://a.example.test/")
    assert spike.SpikeConfig.from_env().public_base_url == "https://a.example.test"
    monkeypatch.delenv("PUBLIC_BASE_URL")
    with pytest.raises(SystemExit):
        spike.SpikeConfig.from_env()


def test_build_app_registers_callme_and_call_rejected(config: Any, report: Any) -> None:
    app = spike.build_app(config, report, "xoxb-test")
    names = {getattr(ls.ack_function, "__name__", "") for ls in app._async_listeners}
    assert names == {"callme", "call_rejected"}


def test_manifest_is_valid_and_matches_spec() -> None:
    path = REPO / "backend/src/voicelab/channels/slack/manifest.yaml"
    manifest = yaml.safe_load(path.read_text())
    assert manifest["settings"]["socket_mode_enabled"] is True
    assert manifest["settings"]["event_subscriptions"]["bot_events"] == ["call_rejected"]
    assert manifest["features"]["app_home"] == {
        "home_tab_enabled": False,
        "messages_tab_enabled": True,
        "messages_tab_read_only_enabled": False,
    }
    assert manifest["features"]["slash_commands"][0]["command"] == "/callme"
    assert manifest["features"]["slash_commands"][0]["description"] == "Appeler l'agent vocal"
    assert set(manifest["oauth_config"]["scopes"]["bot"]) == {
        "calls:read",
        "calls:write",
        "commands",
        "chat:write",
        "im:write",
        "users:read",
    }


async def test_no_users_omits_users_and_records_variant(report: Any) -> None:
    cfg = spike.SpikeConfig(public_base_url="https://lab.example.test", send_users=False)
    client = make_client()
    await spike.make_callme_handler(cfg, report)(
        ack=AsyncMock(), command=SLASH_COMMAND, client=client, respond=AsyncMock()
    )
    assert "users" not in client.calls_add.await_args_list[-1].kwargs
    obs = report.observations["q3_mobile_notification"][0]
    assert obs["users_variant"] == "no_users"
    assert obs["users"] is None


async def test_with_users_variant_recorded(config: Any, report: Any) -> None:
    await spike.make_callme_handler(config, report)(
        ack=AsyncMock(), command=SLASH_COMMAND, client=make_client(), respond=AsyncMock()
    )
    assert report.observations["q3_mobile_notification"][0]["users_variant"] == "with_users"


def test_parse_args_no_users_and_exclusive_modes() -> None:
    assert spike.parse_args(["--dm", "U1", "--from", "U2", "--no-users"]).no_users is True
    assert spike.parse_args(["--dm", "U1"]).no_users is False
    with pytest.raises(SystemExit):
        spike.parse_args(["--end", "R1", "--dm", "U1"])
    with pytest.raises(SystemExit):
        spike.parse_args(["--end", "R1", "--listen"])


def test_end_does_not_require_public_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    monkeypatch.delenv("SLACK_APP_TOKEN", raising=False)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    client = make_client()
    monkeypatch.setattr(spike, "AsyncWebClient", lambda token: client)
    assert asyncio.run(spike.run(spike.parse_args(["--end", "R7"]))) == 0
    client.calls_end.assert_awaited_once_with(id="R7", duration=0)


class FakeHandler:
    def __init__(self, fail_connect: bool = False) -> None:
        self.fail_connect = fail_connect
        self.closed = False

    async def connect_async(self) -> None:
        if self.fail_connect:
            raise RuntimeError("connect failed")

    async def close_async(self) -> None:
        self.closed = True


async def test_listen_ends_created_calls_when_dm_startup_fails(
    config: Any, report: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = make_client()
    app = SimpleNamespace(client=client)
    report.created_call_ids = ["R1"]
    handler = FakeHandler()

    async def boom(*_a: Any, **_k: Any) -> bool:
        raise RuntimeError("dm failed")

    monkeypatch.setattr(spike, "start_dm_call", boom)
    args = spike.parse_args(["--dm", "U1", "--from", "U2", "--listen"])
    with pytest.raises(RuntimeError):
        await spike.listen(app, "xapp-x", config, report, args, "U2", lambda _a, _t: handler)
    client.calls_end.assert_awaited_once_with(id="R1", duration=0)
    assert handler.closed is True


async def test_listen_cleans_up_when_connect_fails(config: Any, report: Any) -> None:
    client = make_client()
    app = SimpleNamespace(client=client)
    report.created_call_ids = ["R1"]
    handler = FakeHandler(fail_connect=True)
    args = spike.parse_args(["--listen"])
    with pytest.raises(RuntimeError):
        await spike.listen(app, "xapp-x", config, report, args, None, lambda _a, _t: handler)
    client.calls_end.assert_awaited_once_with(id="R1", duration=0)
    assert handler.closed is False


async def test_listen_installs_signal_handlers_before_connecting(config: Any, report: Any) -> None:
    import os
    import signal

    client = make_client()
    app = SimpleNamespace(client=client)
    order: list[str] = []

    class Handler(FakeHandler):
        async def connect_async(self) -> None:
            order.append("connect")
            asyncio.get_running_loop().call_soon(os.kill, os.getpid(), signal.SIGTERM)

    args = spike.parse_args(["--listen"])
    handler = Handler()
    # SIGTERM sent right after connect is caught by the already-installed handler (clean stop).
    rc = await asyncio.wait_for(
        spike.listen(app, "xapp-x", config, report, args, None, lambda _a, _t: handler), 5
    )
    assert rc == 0
    assert order == ["connect"]
    assert handler.closed is True
