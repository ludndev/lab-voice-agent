"""Slack wiring: import boundary, settings, lifespan, status, search route, call integration,
HTTP mode. Offline: fake Slack client, no network."""

from __future__ import annotations

import ast
import hashlib
import hmac
import time
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from slack_bolt.async_app import AsyncApp
from slack_sdk.web.async_client import AsyncWebClient
from sqlalchemy import select

from api_harness import ADMIN_KEY, Harness, RecordingChannel, assert_problem, auth
from slack_fakes import (
    FakeWebClient,
    HandlerFactory,
    fake_token,
    make_channel,
    member,
    slack_error,
    users_page,
    wait_until,
)
from voicelab.api.main import create_app
from voicelab.api.slack_events import router as slack_events_router
from voicelab.channels.base import ChannelStatus, ChannelUser
from voicelab.channels.slack import SlackChannel, register_slack_channel, slack_configured
from voicelab.core.channel_status import RegistryChannelStatuses
from voicelab.core.channels import ChannelRegistry
from voicelab.core.config import Settings
from voicelab.core.errors import ChannelFailed
from voicelab.core.models import Call, CallStatus

SRC = Path(__file__).resolve().parents[1] / "src" / "voicelab"


# ---------------------------------------------------------------- import boundary


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
    return found


def test_only_the_slack_package_imports_slack_sdk_or_bolt() -> None:
    offenders = [
        str(p.relative_to(SRC))
        for p in SRC.rglob("*.py")
        if "channels/slack/" not in p.as_posix() and _imports(p) & {"slack_sdk", "slack_bolt"}
    ]
    assert offenders == []
    # the guard sees the adapter itself (it would be vacuous otherwise)
    assert _imports(SRC / "channels" / "slack" / "adapter.py") & {"slack_sdk", "slack_bolt"}


def test_core_and_api_never_import_the_slack_package_either() -> None:
    allowed = {"api/main.py"}  # the composition root builds the adapter
    offenders = []
    for p in SRC.rglob("*.py"):
        rel = p.relative_to(SRC).as_posix()
        if rel.startswith("channels/") or rel in allowed:
            continue
        for node in ast.walk(ast.parse(p.read_text())):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                "voicelab.channels.slack"
            ):
                offenders.append(rel)
    assert offenders == []


# ---------------------------------------------------------------- settings


def make_settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[call-arg]


def test_slack_knob_defaults_and_validation() -> None:
    s = make_settings()
    assert (s.slack_mode, s.slack_call_created_by, s.slack_call_invite_user) == (
        "socket",
        "requester",
        True,
    )
    assert make_settings(slack_call_created_by=" Requester ").slack_call_created_by == "requester"
    assert make_settings(slack_call_created_by="u012abcd").slack_call_created_by == "U012ABCD"
    assert make_settings(slack_call_invite_user="false").slack_call_invite_user is False
    for bad in ("someone", "U", "U1 2", "<@U123>"):
        with pytest.raises(ValidationError):
            make_settings(slack_call_created_by=bad)
    with pytest.raises(ValidationError):
        make_settings(slack_mode="webhook")


def test_slack_configured_depends_on_the_mode() -> None:
    bot, app, sign = fake_token(), fake_token("app"), "sign-secret-value"
    assert not slack_configured(make_settings())
    assert not slack_configured(make_settings(slack_bot_token=bot))
    assert not slack_configured(make_settings(slack_app_token=app))
    assert slack_configured(make_settings(slack_bot_token=bot, slack_app_token=app))
    assert not slack_configured(make_settings(slack_bot_token=bot, slack_signing_secret=sign))
    assert slack_configured(
        make_settings(slack_bot_token=bot, slack_signing_secret=sign, slack_mode="http")
    )
    registry = ChannelRegistry("test")
    assert register_slack_channel(registry, make_settings()) is None
    assert registry.names() == []
    channel = register_slack_channel(
        registry, make_settings(slack_bot_token=bot, slack_app_token=app)
    )
    assert channel is not None and registry.get("slack") is channel


# ---------------------------------------------------------------- status provider


class StubStatus(RecordingChannel):
    def __init__(self, name: str, status: ChannelStatus | Exception) -> None:
        super().__init__(name)
        self._status = status

    async def status(self) -> ChannelStatus:
        if isinstance(self._status, Exception):
            raise self._status
        return self._status


async def test_status_provider_states() -> None:
    registry = ChannelRegistry("test")
    registry.register(RecordingChannel("web"))
    provider = RegistryChannelStatuses(lambda: registry)
    # nothing configured: web (dev only) is hidden, slack is reported as not configured
    assert [s.model_dump() for s in await provider.statuses()] == [
        {"name": "slack", "connected": None, "detail": "not_configured"}
    ]
    registry.register(StubStatus("slack", ChannelStatus("slack", True, "socket mode")))
    (only,) = await provider.statuses()
    assert (only.connected, only.detail) == (True, "socket mode")

    broken = ChannelRegistry("test")
    broken.register(StubStatus("slack", RuntimeError("leak " + fake_token())))
    (state,) = await RegistryChannelStatuses(lambda: broken).statuses()
    assert (state.connected, state.detail) == (None, "status_unavailable")
    assert [s.detail for s in await RegistryChannelStatuses(lambda: None).statuses()] == [
        "not_configured"
    ]


# ---------------------------------------------------------------- lifespan


def lifespan_settings(tmp_path: Path, **kw: Any) -> Settings:
    return make_settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'api.db'}",
        admin_api_key=ADMIN_KEY,
        livekit_url="ws://127.0.0.1:1",
        **kw,
    )


def patch_adapter(
    monkeypatch: pytest.MonkeyPatch, client: FakeWebClient, factory: HandlerFactory
) -> None:
    def from_settings(cls: type[SlackChannel], settings: Settings, **kwargs: Any) -> SlackChannel:
        return make_channel(client, handler_factory=factory)

    monkeypatch.setattr(SlackChannel, "from_settings", classmethod(from_settings))


async def slack_status(app: FastAPI) -> dict[str, Any]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/v1/status", headers=auth())
    assert response.status_code == 200
    (entry,) = response.json()["channels"]
    return entry


async def test_startup_without_tokens_registers_nothing(tmp_path: Path) -> None:
    app = create_app(lifespan_settings(tmp_path))
    async with app.router.lifespan_context(app):
        assert "slack" not in app.state.channels
        assert await slack_status(app) == {
            "name": "slack",
            "connected": None,
            "detail": "not_configured",
        }


async def test_startup_connects_and_shutdown_disconnects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, factory = FakeWebClient(), HandlerFactory()
    patch_adapter(monkeypatch, client, factory)
    settings = lifespan_settings(
        tmp_path, slack_bot_token=fake_token(), slack_app_token=fake_token("app")
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        channel = app.state.channels.get("slack")
        await wait_until(lambda: channel._state == "connected")
        assert await slack_status(app) == {
            "name": "slack",
            "connected": True,
            "detail": "socket mode",
        }
    assert factory.handlers[0].closed >= 1
    assert channel._state == "stopped"


async def test_slack_outage_never_prevents_the_api_from_starting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = FakeWebClient()
    client.defaults["auth.test"] = slack_error("service_unavailable")
    patch_adapter(monkeypatch, client, HandlerFactory())
    settings = lifespan_settings(
        tmp_path, slack_bot_token=fake_token(), slack_app_token=fake_token("app")
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):  # enters without waiting for Slack
        channel = app.state.channels.get("slack")
        await wait_until(lambda: channel._last_error is not None)
        entry = await slack_status(app)
        assert entry["connected"] is False
        assert entry["detail"] == "error: service_unavailable"
        health = await httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ).get("/healthz")
        assert health.status_code == 200


async def test_start_exception_is_swallowed_by_the_lifespan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_adapter(monkeypatch, FakeWebClient(), HandlerFactory())

    async def boom(self: SlackChannel, calls: Any) -> None:
        raise RuntimeError("start exploded")

    monkeypatch.setattr(SlackChannel, "start", boom)
    app = create_app(
        lifespan_settings(tmp_path, slack_bot_token=fake_token(), slack_app_token=fake_token("app"))
    )
    async with app.router.lifespan_context(app):
        assert "slack" in app.state.channels


# ---------------------------------------------------------------- search route


class SearchChannel(RecordingChannel):
    def __init__(self, name: str = "slack", error: Exception | None = None) -> None:
        super().__init__(name)
        self.error = error
        self.queries: list[tuple[str, int]] = []

    async def search_users(self, query: str, limit: int = 10) -> list[ChannelUser]:
        self.queries.append((query, limit))
        if self.error:
            raise self.error
        return [
            ChannelUser(
                id=f"U{i}", display_name=f"{query}-{i}", avatar_url=None if i else "http://a"
            )
            for i in range(3)
        ]


async def test_search_route_contract(api: Harness, api_client: httpx.AsyncClient) -> None:
    channel = SearchChannel()
    api.channels.register(channel)
    response = await api_client.get(
        "/v1/channels/slack/users", params={"q": "ada", "limit": 2}, headers=auth()
    )
    assert response.status_code == 200
    assert response.json() == [
        {"id": "U0", "displayName": "ada-0", "avatarUrl": "http://a"},
        {"id": "U1", "displayName": "ada-1", "avatarUrl": None},
    ]
    assert channel.queries == [("ada", 2)]
    default_limit = await api_client.get(
        "/v1/channels/slack/users", params={"q": "x"}, headers=auth()
    )
    assert default_limit.status_code == 200
    assert channel.queries[-1] == ("x", 10)


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
async def test_search_route_requires_the_admin_key(
    api: Harness, api_client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    api.channels.register(SearchChannel())
    response = await api_client.get("/v1/channels/slack/users", params={"q": "a"}, headers=headers)
    assert_problem(response, 401, "unauthorized")


@pytest.mark.parametrize(
    "params",
    [{}, {"q": ""}, {"q": "x" * 65}, {"q": "a", "limit": 0}, {"q": "a", "limit": 26}],
)
async def test_search_route_validation(
    api: Harness, api_client: httpx.AsyncClient, params: dict[str, Any]
) -> None:
    channel = SearchChannel()
    api.channels.register(channel)
    response = await api_client.get("/v1/channels/slack/users", params=params, headers=auth())
    assert_problem(response, 422, "validation_error")
    assert channel.queries == []


async def test_search_route_unknown_channel(api: Harness, api_client: httpx.AsyncClient) -> None:
    response = await api_client.get("/v1/channels/nope/users", params={"q": "a"}, headers=auth())
    assert_problem(response, 422, "unknown_channel")


async def test_search_route_channel_failures(api: Harness, api_client: httpx.AsyncClient) -> None:
    permanent = SearchChannel("slack", ChannelFailed("slack error: missing_scope"))
    api.channels.register(permanent)
    response = await api_client.get("/v1/channels/slack/users", params={"q": "a"}, headers=auth())
    body = assert_problem(response, 502, "channel_failed")
    assert "missing_scope" not in body["detail"]

    transient = SearchChannel("other", ChannelFailed("slack error: ratelimited", retryable=True))
    api.channels.register(transient)
    response = await api_client.get("/v1/channels/other/users", params={"q": "a"}, headers=auth())
    assert_problem(response, 503, "service_unavailable")

    crashing = SearchChannel("crash", RuntimeError("secret " + fake_token()))
    api.channels.register(crashing)
    response = await api_client.get("/v1/channels/crash/users", params={"q": "a"}, headers=auth())
    body = assert_problem(response, 502, "channel_failed")
    assert fake_token() not in response.text


async def test_search_route_with_the_real_adapter(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    client = FakeWebClient()
    client.defaults["users.list"] = users_page(
        [
            member("U1", "ada", real_name="Ada Lovelace", email="ada@corp.example"),
            member("U2", "bob"),
        ]
    )
    api.channels.register(make_channel(client))
    response = await api_client.get(
        "/v1/channels/slack/users", params={"q": "lovelace"}, headers=auth()
    )
    assert response.json() == [{"id": "U1", "displayName": "Ada Lovelace", "avatarUrl": None}]
    assert "corp.example" not in response.text


async def test_openapi_documents_the_search_route(api_client: httpx.AsyncClient) -> None:
    spec = (await api_client.get("/openapi.json")).json()
    operation = spec["paths"]["/v1/channels/{channel}/users"]["get"]
    assert operation["operationId"] == "searchChannelUsers"
    assert operation["tags"] == ["channels"]
    assert "example" in operation["responses"]["200"]["content"]["application/json"]
    assert "/slack/events" not in spec["paths"]


# ---------------------------------------------------------------- call service integration


@pytest.fixture
def slack_api(api: Harness) -> tuple[Harness, FakeWebClient, SlackChannel]:
    client = FakeWebClient()
    channel = make_channel(client)
    api.channels.register(channel)
    api.settings.slack_allowed_user_ids = ["U111"]
    return api, client, channel


async def create_slack_call(client: httpx.AsyncClient) -> httpx.Response:
    return await client.post(
        "/v1/calls",
        json={"channel": "slack", "user_id": "U111", "reason": "<!channel> point"},
        headers=auth(),
    )


async def test_call_creation_registers_and_posts_the_call_block(
    slack_api: tuple[Harness, FakeWebClient, SlackChannel], api_client: httpx.AsyncClient
) -> None:
    api, client, _ = slack_api
    response = await create_slack_call(api_client)
    assert response.status_code == 201, response.text
    call_id = response.json()["id"]
    (add,) = client.named("calls.add")
    assert add["external_unique_id"] == call_id
    assert add["created_by"] == "U111" and add["users"] == [{"slack_id": "U111"}]
    assert "<" not in add["title"]
    assert add["join_url"].startswith("https://lab.example.org/join/")
    assert client.named("conversations.open") == [{"users": "U111"}]
    (post,) = client.named("chat.postMessage")
    assert post["blocks"] == [{"type": "call", "call_id": "R0E69JAIF"}]
    row = await api.call(call_id)
    assert row.channel_call_id == "R0E69JAIF"


async def test_calls_add_unsupported_falls_back_to_the_button(
    slack_api: tuple[Harness, FakeWebClient, SlackChannel], api_client: httpx.AsyncClient
) -> None:
    api, client, _ = slack_api
    client.push("calls.add", slack_error("not_allowed_token_type"))
    response = await create_slack_call(api_client)
    assert response.status_code == 201
    call_id = response.json()["id"]
    assert (await api.call(call_id)).channel_call_id is None
    (post,) = client.named("chat.postMessage")
    assert post["blocks"][1]["elements"][0]["url"] == response.json()["join_url"]
    await api.settle()
    assert client.named("calls.end") == []  # nothing to end without a platform call


async def test_permanent_slack_failure_marks_the_call_failed(
    slack_api: tuple[Harness, FakeWebClient, SlackChannel], api_client: httpx.AsyncClient
) -> None:
    api, client, _ = slack_api
    client.push("calls.add", slack_error("invalid_auth"))
    response = await create_slack_call(api_client)
    assert_problem(response, 502, "channel_failed")
    async with api.factory() as s:
        (call,) = (await s.execute(select(Call))).scalars().all()
    assert call.status == CallStatus.FAILED
    events = await api.events(call.id)
    failed = [e for e in events if e.type == "call.failed"]
    assert failed and failed[0].payload["stage"] == "register_call"
    assert failed[0].payload["error"] == "SlackFailure"
    assert "invalid_auth" not in response.text  # the code is for logs only
    assert client.named("chat.postMessage") == []


async def test_hangup_ends_the_slack_call_with_the_duration_once(
    slack_api: tuple[Harness, FakeWebClient, SlackChannel], api_client: httpx.AsyncClient
) -> None:
    api, client, _ = slack_api
    call_id = (await create_slack_call(api_client)).json()["id"]
    assert await api.lifecycle.mark_active(call_id)
    api.clock.advance(seconds=42)
    response = await api_client.post(f"/v1/calls/{call_id}/hangup", headers=auth())
    assert response.json()["status"] == "completed"
    await api.settle()
    assert client.named("calls.end") == [{"id": "R0E69JAIF", "duration": 42}]
    await api_client.post(f"/v1/calls/{call_id}/hangup", headers=auth())
    await api.settle()
    assert len(client.named("calls.end")) == 1


async def test_user_leaving_removes_the_participant_then_ends(
    slack_api: tuple[Harness, FakeWebClient, SlackChannel],
    api_client: httpx.AsyncClient,
) -> None:
    api, client, _ = slack_api
    call_id = (await create_slack_call(api_client)).json()["id"]
    assert await api.lifecycle.mark_active(call_id)
    assert await api.lifecycle.finish_call(
        call_id,
        CallStatus.COMPLETED,
        event_type="call.user_left",
        background=True,
        remove_participant=True,
    )
    await api.settle()
    assert [n for n, _ in client.calls if n.startswith("calls.")] == [
        "calls.add",
        "calls.participants.remove",
        "calls.end",
    ]
    assert client.named("calls.participants.remove")[0] == {
        "id": "R0E69JAIF",
        "users": [{"slack_id": "U111"}],
    }


async def test_slack_end_failure_is_recorded_and_never_raised(
    slack_api: tuple[Harness, FakeWebClient, SlackChannel], api_client: httpx.AsyncClient
) -> None:
    api, client, _ = slack_api
    call_id = (await create_slack_call(api_client)).json()["id"]
    client.push("calls.end", slack_error("internal_error"))
    await api_client.post(f"/v1/calls/{call_id}/hangup", headers=auth())
    await api.settle()
    assert "channel.end_failed" in await api.event_types(call_id)


# ---------------------------------------------------------------- HTTP mode


SIGNING_SECRET = "".join(["sign", "ing"]) + "-secret-for-tests"
URL_VERIFICATION = '{"type":"url_verification","challenge":"abc123","token":"x"}'


def signed_headers(
    body: str, *, secret: str = SIGNING_SECRET, ts: int | None = None
) -> dict[str, str]:
    stamp = str(int(time.time()) if ts is None else ts)
    digest = hmac.new(secret.encode(), f"v0:{stamp}:{body}".encode(), hashlib.sha256).hexdigest()
    return {
        "X-Slack-Request-Timestamp": stamp,
        "X-Slack-Signature": f"v0={digest}",
        "Content-Type": "application/json",
    }


async def http_mode_app() -> tuple[FastAPI, SlackChannel]:
    client = FakeWebClient()

    def factory(_client: AsyncWebClient) -> AsyncApp:
        # a real Bolt app (signature verification on); its own client never gets used here
        return AsyncApp(
            client=AsyncWebClient(token=fake_token()),
            signing_secret=SIGNING_SECRET,
        )

    channel = make_channel(client, mode="http", signing_secret=SIGNING_SECRET, app_factory=factory)
    app = FastAPI()
    app.include_router(slack_events_router)
    app.state.slack_http = channel
    return app, channel


async def test_http_mode_verifies_the_signature() -> None:
    from slack_fakes import FakeCalls

    app, channel = await http_mode_app()
    await channel.start(cast(Any, FakeCalls()))
    await wait_until(lambda: channel._state == "connected")
    assert (await channel.status()).detail == "http mode"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        ok = await c.post(
            "/slack/events", content=URL_VERIFICATION, headers=signed_headers(URL_VERIFICATION)
        )
        assert ok.status_code == 200 and ok.json() == {"challenge": "abc123"}
        bad_sig = await c.post(
            "/slack/events",
            content=URL_VERIFICATION,
            headers=signed_headers(URL_VERIFICATION, secret="wrong-secret"),
        )
        assert bad_sig.status_code == 401
        old = await c.post(
            "/slack/events",
            content=URL_VERIFICATION,
            headers=signed_headers(URL_VERIFICATION, ts=int(time.time()) - 3600),
        )
        assert old.status_code == 401
        unsigned = await c.post("/slack/events", content=URL_VERIFICATION)
        assert unsigned.status_code == 401
    await channel.stop()


async def test_events_route_is_404_in_socket_mode(api_client: httpx.AsyncClient) -> None:
    response = await api_client.post("/slack/events", content="{}")
    assert response.status_code == 404
