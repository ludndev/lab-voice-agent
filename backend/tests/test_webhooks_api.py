"""T-031: signature-verified `POST /webhooks/livekit` (payloads signed with the installed
livekit-api, offline)."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from api_harness import (
    ADMIN_KEY,
    LK_KEY,
    LK_SECRET,
    Harness,
    assert_problem,
    auth,
    body_hash,
    post_webhook,
    sign_webhook,
    webhook_body,
)
from livekit_fakes import make_settings
from voicelab.api.main import create_app, proxy_options
from voicelab.core.models import CallEvent
from voicelab.core.services.call_metrics import summarize_latency
from voicelab.core.services.calls import CallService

USER = "web-dev-user"


async def new_call(api: Harness, client: httpx.AsyncClient) -> tuple[str, str, str]:
    response = await client.post(
        "/v1/calls", json={"channel": "web", "user_id": USER}, headers=auth()
    )
    call_id = response.json()["id"]
    return call_id, f"call-{call_id}", f"user-{call_id}"


async def status(api: Harness, call_id: str) -> str:
    return (await api.call(call_id)).status


def event_count(events: list[CallEvent], type_: str) -> int:
    return sum(1 for e in events if e.type == type_)


# --------------------------------------------------------------------------- signature


async def test_valid_signature_is_accepted(api: Harness, api_client: httpx.AsyncClient) -> None:
    response = await post_webhook(api_client, webhook_body("room_started", "call-x"))
    assert response.status_code == 200
    assert response.json() == {"ok": True}


async def test_missing_or_malformed_authorization_is_401(api_client: httpx.AsyncClient) -> None:
    raw = webhook_body("room_started", "call-x")
    plain = await api_client.post("/webhooks/livekit", content=raw)
    assert_problem(plain, 401, "unauthorized")
    for token in ("", "garbage", "Bearer garbage", "a.b.c"):
        response = await api_client.post(
            "/webhooks/livekit", content=raw, headers={"Authorization": token}
        )
        assert_problem(response, 401, "unauthorized")


async def test_tampered_body_is_rejected(api: Harness, api_client: httpx.AsyncClient) -> None:
    call_id, room, identity = await new_call(api, api_client)
    signed = webhook_body("participant_joined", room, identity)
    token = sign_webhook(signed)
    forged = webhook_body("participant_joined", room, identity, extra="x")
    response = await post_webhook(api_client, forged, token=token)
    assert_problem(response, 401, "unauthorized")
    assert await status(api, call_id) == "ringing"


async def test_reformatted_json_with_the_same_content_fails(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    """The hash covers the raw bytes, not the parsed content."""
    _call_id, room, identity = await new_call(api, api_client)
    raw = webhook_body("participant_joined", room, identity)
    token = sign_webhook(raw)
    pretty = json.dumps(json.loads(raw), indent=2).encode()
    assert_problem(await post_webhook(api_client, pretty, token=token), 401, "unauthorized")
    assert (await post_webhook(api_client, raw, token=token)).status_code == 200


async def test_expired_token_wrong_secret_wrong_key_and_missing_hash(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    raw = webhook_body("room_started", "call-x")
    bad_tokens = [
        sign_webhook(raw, ttl=timedelta(seconds=-300)),
        sign_webhook(raw, secret="o" * 40),
        sign_webhook(raw, key="otherkey"),
        sign_webhook(raw, sha256="not base64 !!"),
        sign_webhook(raw, sha256=body_hash(b"other")),
    ]
    for token in bad_tokens:
        response = await post_webhook(api_client, raw, token=token)
        body = assert_problem(response, 401, "unauthorized")
        assert body["detail"] == "Invalid webhook signature."


async def test_oversized_body_is_rejected_before_parsing(api_client: httpx.AsyncClient) -> None:
    raw = b'{"event":"x","pad":"' + b"a" * (70 * 1024) + b'"}'
    response = await post_webhook(api_client, raw)
    assert_problem(response, 413, "payload_too_large")
    # no signature at all: still refused without reading the body
    response = await api_client.post("/webhooks/livekit", content=raw)
    assert response.status_code in (401, 413)


async def test_malformed_payload_is_400_only_after_a_valid_signature(
    api_client: httpx.AsyncClient,
) -> None:
    for raw in (b"not json", b'["list"]', b'{"event": ["a"]}', b"\xff\xfe"):
        assert_problem(await post_webhook(api_client, raw), 400, "invalid_payload")
        assert_problem(await post_webhook(api_client, raw, token="forged"), 401, "unauthorized")


async def test_unknown_event_room_and_identity_are_ignored(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    call_id, room, identity = await new_call(api, api_client)
    ignored = [
        webhook_body("track_published", room, identity),
        webhook_body("participant_joined", "call-unknown", "user-unknown"),
        webhook_body("participant_joined", "other-room", identity),
        webhook_body("participant_joined", room, "someone-else"),
        webhook_body("participant_joined", room, identity, kind="AGENT"),
        webhook_body("participant_joined", f"call-{call_id}x", identity),  # room of another call
        webhook_body("room_finished", "lobby"),
    ]
    for raw in ignored:
        assert (await post_webhook(api_client, raw)).status_code == 200
    assert await status(api, call_id) == "ringing"
    assert api.channel.added == []


# --------------------------------------------------------------------------- participant events


async def test_participant_joined_activates_once_even_when_delivered_twice(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    call_id, room, identity = await new_call(api, api_client)
    raw = webhook_body("participant_joined", room, identity)
    results = await asyncio.gather(*(post_webhook(api_client, raw) for _ in range(2)))
    assert [r.status_code for r in results] == [200, 200]
    await api.settle()
    assert await status(api, call_id) == "active"
    assert event_count(await api.events(call_id), "call.active") == 1
    assert api.channel.added == [(f"web-{call_id}", USER)]
    assert api.lifecycle.pending_timers() == set()  # the missed timer is cancelled
    # a later replay is a no-op too
    assert (await post_webhook(api_client, raw)).status_code == 200
    await api.settle()
    assert event_count(await api.events(call_id), "call.active") == 1
    assert len(api.channel.added) == 1


async def test_joined_without_channel_call_id_skips_the_channel(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    api.channel.register_none = True
    call_id, room, identity = await new_call(api, api_client)
    await post_webhook(api_client, webhook_body("participant_joined", room, identity))
    await api.settle()
    assert await status(api, call_id) == "active"
    assert api.channel.added == []


async def test_channel_failure_does_not_fail_the_webhook(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    call_id, room, identity = await new_call(api, api_client)
    api.channel.fail.add("add_participant")
    response = await post_webhook(api_client, webhook_body("participant_joined", room, identity))
    assert response.status_code == 200
    await api.settle()
    assert await status(api, call_id) == "active"
    assert "channel.participant_failed" in await api.event_types(call_id)


async def test_join_after_missed_does_not_resurrect_the_call(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    call_id, room, identity = await new_call(api, api_client)
    await api.settle()  # the (instant) timer fires: missed
    assert await status(api, call_id) == "missed"
    response = await post_webhook(api_client, webhook_body("participant_joined", room, identity))
    assert response.status_code == 200
    assert await status(api, call_id) == "missed"


async def test_participant_left_completes_the_call(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    call_id, room, identity = await new_call(api, api_client)
    await post_webhook(api_client, webhook_body("participant_joined", room, identity))
    api.clock.advance(seconds=42)
    raw = webhook_body("participant_left", room, identity)
    assert (await post_webhook(api_client, raw)).status_code == 200
    await api.settle()
    row = await api.call(call_id)
    assert (row.status, row.duration_s) == ("completed", 42)
    assert api.channel.removed == [(f"web-{call_id}", USER)]
    assert api.channel.ended == [(f"web-{call_id}", 42)]
    assert api.fake.rooms == {}
    # replay: nothing more happens
    assert (await post_webhook(api_client, raw)).status_code == 200
    await api.settle()
    assert len(api.channel.ended) == 1
    assert len(api.channel.removed) == 1


async def test_left_before_a_lost_joined_still_completes(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    call_id, room, identity = await new_call(api, api_client)
    await post_webhook(api_client, webhook_body("participant_left", room, identity))
    await api.settle()
    assert await status(api, call_id) == "completed"
    # the late `joined` cannot reopen it
    await post_webhook(api_client, webhook_body("participant_joined", room, identity))
    assert await status(api, call_id) == "completed"


async def test_agent_leaving_does_not_end_the_call(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    call_id, room, identity = await new_call(api, api_client)
    await post_webhook(api_client, webhook_body("participant_joined", room, identity))
    for who, kind in (("agent-1", "AGENT"), (identity, "AGENT")):
        raw = webhook_body("participant_left", room, who, kind=kind)
        assert (await post_webhook(api_client, raw)).status_code == 200
    await api.settle()
    assert await status(api, call_id) == "active"


async def test_room_finished(api: Harness, api_client: httpx.AsyncClient) -> None:
    call_id, room, identity = await new_call(api, api_client)
    await post_webhook(api_client, webhook_body("participant_joined", room, identity))
    raw = webhook_body("room_finished", room)
    assert (await post_webhook(api_client, raw)).status_code == 200
    await api.settle()
    assert await status(api, call_id) == "completed"
    assert (await post_webhook(api_client, raw)).status_code == 200  # replay
    # a ringing call whose room finished is missed
    other, other_room, _ = await new_call(api, api_client)
    await post_webhook(api_client, webhook_body("room_finished", other_room))
    await api.settle()
    assert await status(api, other) == "missed"


async def test_agent_deleting_the_room_finalises_the_call(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    """The agent deletes the room to end a call: LiveKit then sends `participant_left`
    (reason ROOM_DELETED) for the user and `room_finished`; either one completes it, once."""
    call_id, room, identity = await new_call(api, api_client)
    await joined(api_client, room, identity, "PA_1", 1000)
    await left(api_client, room, identity, "PA_1", reason="ROOM_DELETED")
    await api.settle()
    assert await status(api, call_id) == "completed"
    # the agent's own departure and the room_finished that follow change nothing
    raw = webhook_body("participant_left", room, "agent-x", kind="AGENT", sid="PA_AG")
    assert (await post_webhook(api_client, raw)).status_code == 200
    assert (await post_webhook(api_client, webhook_body("room_finished", room))).status_code == 200
    await api.settle()
    assert await status(api, call_id) == "completed"
    assert len(api.channel.ended) == 1


async def test_room_finished_alone_completes_an_active_call(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    call_id, room, identity = await new_call(api, api_client)
    await joined(api_client, room, identity, "PA_2", 1000)
    await post_webhook(api_client, webhook_body("room_finished", room))
    await api.settle()
    assert await status(api, call_id) == "completed"


async def test_webhook_logs_carry_no_secret(api: Harness, api_client: httpx.AsyncClient) -> None:
    call_id, room, identity = await new_call(api, api_client)
    raw = webhook_body("participant_joined", room, identity)
    token = sign_webhook(raw)
    await post_webhook(api_client, raw, token=token)
    await post_webhook(api_client, raw, token=token + "x")
    await api.settle()
    logs = api.logs()
    assert token not in logs
    assert LK_SECRET not in logs
    assert call_id in logs


async def test_webhook_url_and_key_are_documented_in_the_schema(
    api_client: httpx.AsyncClient,
) -> None:
    schema = (await api_client.get("/openapi.json")).json()
    operation = schema["paths"]["/webhooks/livekit"]["post"]
    assert operation["operationId"] == "receiveLivekitWebhook"
    assert operation["tags"] == ["webhooks"]
    assert operation["security"] == []
    assert "application/webhook+json" in operation["requestBody"]["content"]
    assert LK_KEY not in json.dumps(schema)


# --------------------------------------------------------------------------- reconnects


async def test_duplicate_identity_left_does_not_complete_the_call(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    call_id, room, identity = await new_call(api, api_client)
    await post_webhook(api_client, webhook_body("participant_joined", room, identity, sid="PA_1"))
    api.clock.advance(seconds=5)
    # the user reconnects: the new session joins, the OLD one is told to leave
    await post_webhook(api_client, webhook_body("participant_joined", room, identity, sid="PA_2"))
    for reason in ("DUPLICATE_IDENTITY", "MIGRATION"):
        raw = webhook_body("participant_left", room, identity, sid="PA_1", disconnect_reason=reason)
        assert (await post_webhook(api_client, raw)).status_code == 200
    await api.settle()
    assert await status(api, call_id) == "active"
    assert api.fake.rooms  # the room is still there for the new session


async def test_duplicate_identity_left_without_a_known_sid_is_still_ignored(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    call_id, room, identity = await new_call(api, api_client)
    await post_webhook(api_client, webhook_body("participant_joined", room, identity))
    raw = webhook_body("participant_left", room, identity, disconnect_reason="DUPLICATE_IDENTITY")
    await post_webhook(api_client, raw)
    await api.settle()
    assert await status(api, call_id) == "active"


async def test_left_for_a_stale_sid_is_ignored_and_a_real_left_completes(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    call_id, room, identity = await new_call(api, api_client)
    await post_webhook(api_client, webhook_body("participant_joined", room, identity, sid="PA_1"))
    api.clock.advance(seconds=1)
    await post_webhook(api_client, webhook_body("participant_joined", room, identity, sid="PA_2"))
    # replay of the first join does not add a duplicate record
    await post_webhook(api_client, webhook_body("participant_joined", room, identity, sid="PA_2"))
    stale = webhook_body("participant_left", room, identity, sid="PA_1")
    assert (await post_webhook(api_client, stale)).status_code == 200
    await api.settle()
    assert await status(api, call_id) == "active"
    real = webhook_body(
        "participant_left", room, identity, sid="PA_2", disconnect_reason="CLIENT_INITIATED"
    )
    assert (await post_webhook(api_client, real)).status_code == 200
    await api.settle()
    assert await status(api, call_id) == "completed"
    rows = [e for e in await api.events(call_id) if e.type == "participant.session"]
    assert len(rows) == 1  # one row per call: only the newest session is kept


async def test_joined_after_left_ordering(api: Harness, api_client: httpx.AsyncClient) -> None:
    call_id, room, identity = await new_call(api, api_client)
    left = webhook_body("participant_left", room, identity, sid="PA_1")
    await post_webhook(api_client, left)
    await api.settle()
    assert await status(api, call_id) == "completed"
    await post_webhook(api_client, webhook_body("participant_joined", room, identity, sid="PA_1"))
    assert await status(api, call_id) == "completed"


async def joined(client: httpx.AsyncClient, room: str, identity: str, sid: str, at_ms: int) -> None:
    raw = webhook_body("participant_joined", room, identity, sid=sid, joined_at_ms=at_ms)
    assert (await post_webhook(client, raw)).status_code == 200


async def left(
    client: httpx.AsyncClient, room: str, identity: str, sid: str, *, reason: str | None = None
) -> None:
    raw = webhook_body("participant_left", room, identity, sid=sid, disconnect_reason=reason)
    assert (await post_webhook(client, raw)).status_code == 200


async def test_redelivered_join_does_not_make_the_old_session_current(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    """joined A, joined B, joined A (redelivery), left B: B is the newest, so its left counts."""
    call_id, room, identity = await new_call(api, api_client)
    await joined(api_client, room, identity, "PA_A", 1000)
    await joined(api_client, room, identity, "PA_B", 2000)
    await joined(api_client, room, identity, "PA_A", 1000)
    await left(api_client, room, identity, "PA_A")  # A is stale: ignored
    await api.settle()
    assert await status(api, call_id) == "active"
    await left(api_client, room, identity, "PA_B")
    await api.settle()
    assert await status(api, call_id) == "completed"


async def test_joined_b_before_joined_a_keeps_b_as_the_newest(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    call_id, room, identity = await new_call(api, api_client)
    await joined(api_client, room, identity, "PA_B", 2000)  # arrives first
    await joined(api_client, room, identity, "PA_A", 1000)  # older, arrives late
    await left(api_client, room, identity, "PA_A")
    await api.settle()
    assert await status(api, call_id) == "active"
    await left(api_client, room, identity, "PA_B")
    await api.settle()
    assert await status(api, call_id) == "completed"


async def test_session_bookkeeping_stays_one_row_over_200_reconnects(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    call_id, room, identity = await new_call(api, api_client)
    for i in range(200):
        await joined(api_client, room, identity, f"PA_{i}", 1000 + i)
    rows = [e for e in await api.events(call_id) if e.type == "participant.session"]
    assert len(rows) == 1
    assert rows[0].payload["sid"] == "PA_199"
    await left(api_client, room, identity, "PA_198")
    await api.settle()
    assert await status(api, call_id) == "active"


# --------------------------------------------------------------------------- proxy headers


async def _client_seen_by_uvicorn(settings: Any, headers: list[tuple[bytes, bytes]]) -> Any:
    seen: list[Any] = []

    async def probe(scope: Any, receive: Any, send: Any) -> None:
        seen.append(scope.get("client"))

    config = uvicorn.Config(probe, **proxy_options(settings))
    config.load()
    scope = {
        "type": "http",
        "client": ("127.0.0.1", 5000),
        "headers": headers,
        "scheme": "http",
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    async def send(_m: Any) -> None:
        return None

    await config.loaded_app(scope, receive, send)  # type: ignore[arg-type]
    return seen[0]


async def test_forwarded_headers_are_not_trusted_by_default(tmp_path: Path) -> None:
    settings = make_settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'p.db'}")
    assert proxy_options(settings) == {"proxy_headers": False}
    for i in range(3):  # rotating the header cannot change the client address
        client = await _client_seen_by_uvicorn(
            settings, [(b"x-forwarded-for", f"10.0.0.{i}".encode())]
        )
        assert client == ("127.0.0.1", 5000)


async def test_forwarded_headers_are_trusted_only_from_listed_proxies(tmp_path: Path) -> None:
    kw = {"database_url": f"sqlite+aiosqlite:///{tmp_path / 'p.db'}"}
    trusting = make_settings(trusted_proxy_ips="127.0.0.1, 10.1.0.0/16", **kw)
    assert proxy_options(trusting) == {
        "proxy_headers": True,
        "forwarded_allow_ips": "127.0.0.1,10.1.0.0/16",
    }
    header = [(b"x-forwarded-for", b"203.0.113.9")]
    client = await _client_seen_by_uvicorn(trusting, header)
    assert client[0] == "203.0.113.9"
    elsewhere = make_settings(trusted_proxy_ips="10.1.0.0/16", **kw)
    assert (await _client_seen_by_uvicorn(elsewhere, header)) == ("127.0.0.1", 5000)


# --------------------------------------------------------------------------- metrics (pure)


def test_summarize_latency_is_defensive() -> None:
    payloads: list[Any] = [
        {"turn": 1, "stt_ms": 100, "llm_first_token_ms": 200.5, "tts_first_byte_ms": 50},
        None,
        "x",
        {"stt_ms": True, "llm_first_token_ms": float("nan"), "tts_first_byte_ms": -1},
        {"turn": 7, "interrupted": "yes", "stt_ms": 300},
    ]
    summary = summarize_latency(payloads)
    assert [t.turn for t in summary.turns] == [1, 2, 7]
    assert summary.avg_stt_ms == 200.0
    assert summary.avg_llm_first_token_ms == 200.5
    assert summary.avg_tts_first_byte_ms == 50.0
    assert summary.interrupted_count == 0  # only a real `true` counts
    empty = summarize_latency([])
    assert empty.turns == []
    assert empty.avg_stt_ms is None


async def test_calls_service_is_wired_by_the_lifespan(tmp_path: Path) -> None:
    settings = make_settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'lifespan.db'}", admin_api_key=ADMIN_KEY
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        assert isinstance(app.state.calls, CallService)
        assert app.state.lifecycle is not None
        assert "web" in app.state.channels


async def test_cidr_with_host_bits_is_normalised_so_uvicorn_trusts_it(tmp_path: Path) -> None:
    """`172.18.0.1/16` is accepted by the settings validator; uvicorn only trusts the normalised
    network, so the options handed to it must carry `172.18.0.0/16`."""
    settings = make_settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'p.db'}", trusted_proxy_ips="172.18.0.1/16"
    )
    assert proxy_options(settings)["forwarded_allow_ips"] == "172.18.0.0/16"
    seen: list[Any] = []

    async def probe(scope: Any, receive: Any, send: Any) -> None:
        seen.append(scope.get("client"))

    config = uvicorn.Config(probe, **proxy_options(settings))
    config.load()

    async def receive() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    async def send(_m: Any) -> None:
        return None

    scope = {
        "type": "http",
        "client": ("172.18.5.7", 5000),  # a peer inside 172.18.0.0/16, not the .1 of the entry
        "headers": [(b"x-forwarded-for", b"203.0.113.9")],
        "scheme": "http",
    }
    await config.loaded_app(scope, receive, send)  # type: ignore[arg-type]
    assert seen[0][0] == "203.0.113.9"
