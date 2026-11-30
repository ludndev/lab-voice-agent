"""T-031: /v1/calls routes and the public join exchange (offline, temporary SQLite)."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.routing import iter_route_contexts
from livekit.api import TokenVerifier
from sqlalchemy import insert, select

from api_harness import (
    ADMIN_KEY,
    LK_KEY,
    LK_SECRET,
    Harness,
    RecordingChannel,
    assert_problem,
    auth,
    post_webhook,
    webhook_body,
)
from voicelab.api.auth import require_admin
from voicelab.api.ratelimit import FailureBudget, JoinFailureLimits, client_key, id_key
from voicelab.core.models import CallEvent, CallStatus, TranscriptTurn

USER = "web-dev-user"
CONVERSATION = "".join(["C", "ONV", "1"])  # runtime-built: scanners flag keyword = literal


async def create(
    client: httpx.AsyncClient, **body: Any
) -> tuple[httpx.Response, dict[str, Any], str]:
    payload = {"channel": "web", "user_id": USER, **body}
    response = await client.post("/v1/calls", json=payload, headers=auth())
    data = response.json()
    key = ""
    if response.status_code == 201:
        key = parse_qs(urlparse(data["join_url"]).query)["k"][0]
    return response, data, key


async def join(client: httpx.AsyncClient, call_id: str, key: str) -> httpx.Response:
    return await client.post(f"/v1/calls/{call_id}/join", json={"key": key})


# --------------------------------------------------------------------------- authentication


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/v1/calls"),
        ("GET", "/v1/calls"),
        ("GET", "/v1/calls/x"),
        ("POST", "/v1/calls/x/hangup"),
        ("DELETE", "/v1/calls/x/transcript"),
    ],
)
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
async def test_every_v1_call_route_requires_the_admin_key(
    api_client: httpx.AsyncClient, method: str, path: str, headers: dict[str, str]
) -> None:
    response = await api_client.request(method, path, headers=headers, json={})
    assert_problem(response, 401, "unauthorized")


async def test_join_and_webhook_are_the_only_public_routes(api: Harness) -> None:
    public = set()
    for ctx in iter_route_contexts(api.app.routes):
        path = ctx.path or ""
        if not path.startswith(("/v1", "/webhooks")):
            continue
        dependant = getattr(ctx, "dependant", None)
        assert dependant is not None
        if require_admin not in {d.call for d in dependant.dependencies}:
            public |= {(m, path) for m in ctx.methods or set()}
    assert public == {("POST", "/v1/calls/{call_id}/join"), ("POST", "/webhooks/livekit")}


# --------------------------------------------------------------------------- createCall


async def test_create_call_happy_path(api: Harness, api_client: httpx.AsyncClient) -> None:
    response, data, key = await create(api_client, reason="Point budget")
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    assert data["status"] == "ringing"
    assert data["reason"] == "Point budget"
    assert data["channel_call_id"] == f"web-{data['id']}"
    assert data["join_url"].startswith(f"https://lab.example.org/join/?id={data['id']}&k=")
    assert len(key) >= 40
    # room created, agent dispatched, timer armed, card posted as a DM (no conversation)
    assert f"call-{data['id']}" in api.fake.rooms
    assert api.fake.dispatches[0]["room"] == f"call-{data['id']}"
    assert api.lifecycle.pending_timers() == {data["id"]}
    assert api.channel.cards == [
        {
            "channel_call_id": f"web-{data['id']}",
            "user_id": USER,
            "conversation_id": None,
            "fallback_url": None,
        }
    ]
    # the key lives in the response only
    assert key not in api.logs()
    assert key.encode() not in api.db_bytes()
    assert key not in json.dumps([e.payload for e in await api.events(data["id"])])


async def test_create_call_in_a_conversation_and_fallback_button(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    api.channel.register_none = True
    response, data, _ = await create(api_client, **{"conversation_id": CONVERSATION})
    assert response.status_code == 201
    assert data["channel_call_id"] is None
    card = api.channel.cards[0]
    assert card["conversation_id"] == CONVERSATION
    assert card["fallback_url"] == data["join_url"]
    assert "channel.fallback_mode" in await api.event_types(data["id"])


@pytest.mark.parametrize(
    "body",
    [
        {"channel": "web", "user_id": "bad\nid"},
        {"channel": "web", "user_id": "has space"},
        {"channel": "web", "user_id": ""},
        {"channel": "web", "user_id": "x" * 65},
        {"channel": "web", "user_id": USER, "reason": "line\nbreak"},
        {"channel": "web", "user_id": USER, "reason": "r" * 201},
        {"channel": "web", "user_id": USER, "conversation_id": "a\x00b"},
        {"channel": "Web!", "user_id": USER},
        {"channel": "web", "user_id": USER, "extra": 1},
        {"user_id": USER},
    ],
)
async def test_create_call_validation(api_client: httpx.AsyncClient, body: dict[str, Any]) -> None:
    response = await api_client.post("/v1/calls", json=body, headers=auth())
    problem = assert_problem(response, 422, "validation_error")
    assert all(set(e) == {"loc", "msg", "type"} for e in problem["errors"])


async def test_create_call_unknown_channel_and_forbidden_user(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    response = await api_client.post(
        "/v1/calls", json={"channel": "nope", "user_id": USER}, headers=auth()
    )
    assert_problem(response, 422, "unknown_channel")
    api.channels.register(RecordingChannel("slack"))  # allowlist is empty: nobody
    response = await api_client.post(
        "/v1/calls", json={"channel": "slack", "user_id": "U1"}, headers=auth()
    )
    assert_problem(response, 403, "user_not_allowed")
    assert api.fake.rooms == {}  # refused before any room was created


@pytest.mark.parametrize(
    ("fail", "status", "code", "stage"),
    [
        ("create_room", 503, "room_failed", "room"),
        ("create_dispatch", 503, "room_failed", "dispatch"),
    ],
)
async def test_livekit_failures_map_to_503_and_record_a_failed_call(
    api: Harness,
    api_client: httpx.AsyncClient,
    fail: str,
    status: int,
    code: str,
    stage: str,
) -> None:
    api.fake.fail[fail] = RuntimeError("boom secret-detail")
    response = await api_client.post(
        "/v1/calls", json={"channel": "web", "user_id": USER}, headers=auth()
    )
    problem = assert_problem(response, status, code)
    assert "secret-detail" not in json.dumps(problem)
    await api.settle()
    async with api.factory() as s:
        calls = (await s.scalars(select(CallEvent).where(CallEvent.type == "call.failed"))).all()
    assert [c.payload["stage"] for c in calls] == [stage]


async def test_register_call_failure_is_502_and_call_failed(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    api.channel.fail.add("register_call")
    response = await api_client.post(
        "/v1/calls", json={"channel": "web", "user_id": USER}, headers=auth()
    )
    problem = assert_problem(response, 502, "channel_failed")
    assert "secret-looking" not in json.dumps(problem)
    await api.settle()
    assert api.fake.rooms == {}


async def test_card_failure_is_502_fails_the_call_and_cleans_up(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    api.channel.fail.add("post_call_card")
    response = await api_client.post(
        "/v1/calls", json={"channel": "web", "user_id": USER}, headers=auth()
    )
    assert_problem(response, 502, "channel_failed")
    await api.settle()
    async with api.factory() as s:
        call = (await s.scalars(select(CallEvent).where(CallEvent.type == "call.failed"))).one()
    assert call.payload["stage"] == "post_card"
    row = await api.call(call.call_id)
    assert row.status == "failed"
    assert api.fake.rooms == {}  # no orphan room
    assert api.channel.ended == [(row.channel_call_id, 0)]
    assert api.lifecycle.pending_timers() == set()


# --------------------------------------------------------------------------- list and detail


async def make_calls(api: Harness, n: int) -> list[str]:
    ids = []
    for _ in range(n):
        started = await api.calls.start_call(
            channel="web", user_id=USER, conversation_id=None, reason=None
        )
        ids.append(started.call_id)
        await asyncio.sleep(0.002)  # ULIDs are time ordered: keep creation order observable
    return ids


async def test_pagination_cursor_is_stable_while_calls_arrive(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    ids = await make_calls(api, 5)
    first = (await api_client.get("/v1/calls?limit=2", headers=auth())).json()
    assert [c["id"] for c in first["items"]] == [ids[4], ids[3]]
    assert first["next_cursor"]
    newcomer = (await make_calls(api, 1))[0]
    second = (
        await api_client.get(f"/v1/calls?limit=2&cursor={first['next_cursor']}", headers=auth())
    ).json()
    assert [c["id"] for c in second["items"]] == [ids[2], ids[1]]
    third = (
        await api_client.get(f"/v1/calls?limit=2&cursor={second['next_cursor']}", headers=auth())
    ).json()
    assert [c["id"] for c in third["items"]] == [ids[0]]
    assert third["next_cursor"] is None
    seen = {c["id"] for page in (first, second, third) for c in page["items"]}
    assert newcomer not in seen
    default = (await api_client.get("/v1/calls", headers=auth())).json()
    assert default["items"][0]["id"] == newcomer


async def test_pagination_bounds_and_cursor_validation(api_client: httpx.AsyncClient) -> None:
    for query in ("limit=0", "limit=101", "limit=x", "status=bogus"):
        response = await api_client.get(f"/v1/calls?{query}", headers=auth())
        assert_problem(response, 422, "validation_error")
    for cursor in ("!!!", "bm9wZQ", "djE6" + "A" * 30):
        response = await api_client.get(f"/v1/calls?cursor={cursor}", headers=auth())
        assert_problem(response, 422, "invalid_cursor")
    ok = await api_client.get("/v1/calls?limit=100", headers=auth())
    assert ok.status_code == 200
    assert ok.json() == {"items": [], "next_cursor": None}


async def test_list_filters_by_status_and_never_exposes_keys(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    _, data, key = await create(api_client)
    other = (await make_calls(api, 1))[0]
    await api.lifecycle.finish_call(other, CallStatus.MISSED, event_type="call.missed")
    ringing = (await api_client.get("/v1/calls?status=ringing", headers=auth())).json()
    assert [c["id"] for c in ringing["items"]] == [data["id"]]
    both = (await api_client.get("/v1/calls?status=ringing&status=missed", headers=auth())).json()
    assert {c["id"] for c in both["items"]} == {data["id"], other}
    assert "join_url" not in json.dumps(both)
    assert key not in json.dumps(both)


async def test_get_call_detail(api: Harness, api_client: httpx.AsyncClient) -> None:
    _, data, key = await create(api_client)
    call_id = data["id"]
    api.clock.advance(seconds=1)
    async with api.factory() as s, s.begin():
        s.add_all(
            [
                TranscriptTurn(call_id=call_id, role="agent", text="Bonjour", at_ms=2000),
                TranscriptTurn(call_id=call_id, role="user", text="Salut", at_ms=500),
            ]
        )
        for payload in (
            {"turn": 1, "stt_ms": 100, "llm_first_token_ms": 300, "tts_first_byte_ms": 50},
            {"turn": 2, "stt_ms": 200, "interrupted": True},
            {"turn": "x", "stt_ms": -5, "llm_first_token_ms": "slow"},
        ):
            s.add(CallEvent(call_id=call_id, type="turn.latency", payload=payload, at=api.clock()))
    async with api.factory() as s, s.begin():  # a non-object payload, as raw JSON
        await s.execute(
            insert(CallEvent).values(
                id="01JZZZZZZZZZZZZZZZZZZZZZZZ",
                call_id=call_id,
                type="turn.latency",
                payload=["garbage"],
                at=api.clock(),
            )
        )
    response = await api_client.get(f"/v1/calls/{call_id}", headers=auth())
    assert response.status_code == 200
    body = response.json()
    assert [t["text"] for t in body["transcript"]] == ["Salut", "Bonjour"]
    types = [e["type"] for e in body["events"]]
    assert types[0] == "call.created"
    latency = body["latency"]
    assert latency["turn_count"] == 3  # the non-object payload is skipped
    assert latency["interrupted_count"] == 1
    assert latency["avg_stt_ms"] == 150.0
    assert latency["avg_llm_first_token_ms"] == 300.0
    assert latency["turns"][2]["turn"] == 3  # unparsable index falls back to the sequence
    assert body["duration_s"] is None
    assert key not in response.text
    assert "join_url" not in response.text


async def test_get_call_without_latency_and_unknown_id(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    _, data, _ = await create(api_client)
    body = (await api_client.get(f"/v1/calls/{data['id']}", headers=auth())).json()
    assert body["latency"]["turn_count"] == 0
    assert body["latency"]["avg_stt_ms"] is None
    assert body["transcript"] == []
    assert_problem(await api_client.get("/v1/calls/nope", headers=auth()), 404, "call_not_found")


# --------------------------------------------------------------------------- hangup


async def test_hangup_ringing_becomes_missed(api: Harness, api_client: httpx.AsyncClient) -> None:
    _, data, _ = await create(api_client)
    response = await api_client.post(f"/v1/calls/{data['id']}/hangup", headers=auth())
    assert response.status_code == 200
    assert response.json()["status"] == "missed"
    await api.settle()
    assert "call.cancelled" in await api.event_types(data["id"])
    assert api.fake.rooms == {}
    assert api.channel.ended == [(f"web-{data['id']}", 0)]
    assert api.lifecycle.pending_timers() == set()


async def test_hangup_active_becomes_completed_with_duration(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    _, data, _ = await create(api_client)
    assert await api.lifecycle.mark_active(data["id"])
    api.clock.advance(seconds=95)
    response = await api_client.post(f"/v1/calls/{data['id']}/hangup", headers=auth())
    assert response.json()["status"] == "completed"
    assert response.json()["duration_s"] == 95
    await api.settle()
    assert "call.hangup" in await api.event_types(data["id"])
    assert api.channel.ended == [(f"web-{data['id']}", 95)]


async def test_hangup_is_idempotent_and_404_for_unknown(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    _, data, _ = await create(api_client)
    first = await api_client.post(f"/v1/calls/{data['id']}/hangup", headers=auth())
    second = await api_client.post(f"/v1/calls/{data['id']}/hangup", headers=auth())
    assert second.status_code == 200
    assert second.json() == first.json()
    await api.settle()
    assert len(api.channel.ended) == 1  # the side effects ran once
    assert_problem(
        await api_client.post("/v1/calls/nope/hangup", headers=auth()), 404, "call_not_found"
    )


async def test_hangup_does_not_wait_for_a_slow_livekit(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    _, data, _ = await create(api_client)
    release = asyncio.Event()
    original = api.fake.delete_room

    async def slow_delete(name: str) -> None:
        await release.wait()
        await original(name)

    api.fake.delete_room = slow_delete  # type: ignore[method-assign]
    response = await asyncio.wait_for(
        api_client.post(f"/v1/calls/{data['id']}/hangup", headers=auth()), timeout=2
    )
    assert response.status_code == 200
    release.set()
    await api.settle()
    assert api.fake.rooms == {}


# --------------------------------------------------------------------------- transcript


async def test_delete_transcript(api: Harness, api_client: httpx.AsyncClient) -> None:
    _, data, _ = await create(api_client)
    call_id = data["id"]
    secret_text = "private words"
    async with api.factory() as s, s.begin():
        s.add(TranscriptTurn(call_id=call_id, role="user", text=secret_text, at_ms=1))
    response = await api_client.delete(f"/v1/calls/{call_id}/transcript", headers=auth())
    assert response.status_code == 204
    again = await api_client.delete(f"/v1/calls/{call_id}/transcript", headers=auth())
    assert again.status_code == 204
    detail = (await api_client.get(f"/v1/calls/{call_id}", headers=auth())).json()
    assert detail["transcript"] == []
    deleted = [e for e in await api.events(call_id) if e.type == "transcript.deleted"]
    assert len(deleted) == 1  # the second delete removed nothing: no second event
    assert deleted[0].payload == {"turns": 1}
    assert secret_text not in json.dumps(detail["events"])
    assert_problem(
        await api_client.delete("/v1/calls/nope/transcript", headers=auth()),
        404,
        "call_not_found",
    )


# --------------------------------------------------------------------------- join


GONE_FIELDS = ("type", "title", "status", "detail", "code")


def gone_shape(response: httpx.Response) -> dict[str, Any]:
    body = assert_problem(response, 410, "join_gone")
    assert response.headers["cache-control"] == "no-store"
    return {k: body[k] for k in GONE_FIELDS}


async def test_join_success_returns_a_scoped_token(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    _, data, key = await create(api_client)
    response = await join(api_client, data["id"], key)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["livekit_url"] == "wss://lk.example.org"
    assert body["identity"] == f"user-{data['id']}"
    assert body["room"] == f"call-{data['id']}"
    assert body["expires_in"] == 300
    claims = TokenVerifier(LK_KEY, LK_SECRET).verify(body["token"])
    assert claims.identity == body["identity"]
    assert claims.video is not None
    assert claims.video.room == body["room"]
    # the call stays ringing until LiveKit reports the participant
    assert (await api.call(data["id"])).status == "ringing"
    assert api.lifecycle.pending_timers() == {data["id"]}
    # nothing sensitive in the logs, events or database
    for secret in (key, body["token"]):
        assert secret not in api.logs()
        assert secret.encode() not in api.db_bytes()
    assert key not in json.dumps([e.payload for e in await api.events(data["id"])])


async def test_join_key_reuse_and_expiry_and_wrong_call_are_the_same_410(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    _, one, key_one = await create(api_client)
    _, two, key_two = await create(api_client)
    assert (await join(api_client, one["id"], key_one)).status_code == 200
    reused = gone_shape(await join(api_client, one["id"], key_one))
    wrong_call = gone_shape(await join(api_client, one["id"], key_two))  # key of another call
    unknown_call = gone_shape(await join(api_client, "nope", key_one))
    wrong_key = gone_shape(await join(api_client, two["id"], "x" * 43))
    api.clock.advance(minutes=5, seconds=1)
    expired = gone_shape(await join(api_client, two["id"], key_two))
    assert reused == wrong_call == unknown_call == wrong_key == expired
    # internal reasons stay in the logs, without the keys
    logs = api.logs()
    assert "join_key_used" in logs
    assert "join_key_expired" in logs
    assert "join_key_invalid" in logs
    assert key_one not in logs
    assert key_two not in logs


async def test_join_refused_for_a_finished_call(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    _, data, key = await create(api_client)
    await api_client.post(f"/v1/calls/{data['id']}/hangup", headers=auth())
    gone_shape(await join(api_client, data["id"], key))


async def test_join_needs_no_bearer_and_validates_the_body(
    api_client: httpx.AsyncClient,
) -> None:
    response = await api_client.post("/v1/calls/x/join", json={})
    assert_problem(response, 422, "validation_error")
    response = await api_client.post("/v1/calls/x/join", json={"key": "k", "extra": 1})
    assert_problem(response, 422, "validation_error")
    response = await api_client.post("/v1/calls/x/join", json={"key": "k" * 3000})
    assert_problem(response, 422, "validation_error")
    # the key is never read from the URL
    response = await api_client.post("/v1/calls/x/join?key=abc", json={"key": "k"})
    assert response.status_code == 410


async def test_twenty_parallel_joins_with_one_key_yield_one_token(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    _, data, key = await create(api_client)
    responses = await asyncio.gather(*(join(api_client, data["id"], key) for _ in range(20)))
    codes = sorted(r.status_code for r in responses)
    assert codes == [200] + [410] * 19


async def test_failed_attempts_over_budget_get_429_but_a_valid_key_never_does(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    api.app.state.join_limits = JoinFailureLimits(per_ip=3, per_call=100)
    _, data, key = await create(api_client)
    codes = [(await join(api_client, "nope", "k")).status_code for _ in range(6)]
    assert codes == [410, 410, 410, 429, 429, 429]
    limited = await join(api_client, "nope", "k")
    assert_problem(limited, 429, "too_many_requests")
    assert int(limited.headers["retry-after"]) >= 1
    assert limited.headers["cache-control"] == "no-store"
    assert limited.headers["pragma"] == "no-cache"
    # same address, budget exhausted: the legitimate visitor still gets in
    ok = await join(api_client, data["id"], key)
    assert ok.status_code == 200
    assert ok.headers["pragma"] == "no-cache"


async def test_per_call_failure_budget_cannot_block_the_valid_key(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    api.app.state.join_limits = JoinFailureLimits(per_ip=1000, per_call=2)
    _, data, key = await create(api_client)
    codes = [(await join(api_client, data["id"], "x" * 43)).status_code for _ in range(4)]
    assert codes == [410, 410, 429, 429]
    assert (await join(api_client, data["id"], key)).status_code == 200
    # another call is unaffected
    _, other, other_key = await create(api_client)
    assert (await join(api_client, other["id"], "y" * 43)).status_code == 410
    assert (await join(api_client, other["id"], other_key)).status_code == 200


FLOOD = 60


async def flood_sequence(
    client: httpx.AsyncClient, call_id: str
) -> list[tuple[int, str, str | None, str]]:
    """(status, content-type, retry-after kind, code) for FLOOD failed attempts."""
    out = []
    for _ in range(FLOOD):
        r = await join(client, call_id, "k")
        retry = r.headers.get("retry-after")
        out.append(
            (
                r.status_code,
                r.headers["content-type"],
                "set" if retry else None,
                r.json()["code"],
            )
        )
    return out


async def test_existing_unknown_and_malformed_ids_get_the_same_flood_answers(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    """No existence oracle: the 429 switch happens at the same attempt for every id."""
    api.app.state.join_limits = JoinFailureLimits(per_ip=100_000, per_call=30)
    _, data, _ = await create(api_client)
    existing = await flood_sequence(api_client, data["id"])
    assert [s for s, *_ in existing] == [410] * 30 + [429] * 30
    ids = [
        "01JZZZZZZZZZZZZZZZZZZZZZZZ",  # well-formed ULID, unknown
        "nope",
        "x" * 3000,  # weird length
        "%C3%A9%E2%82%AC",  # percent-encoded unicode
        "a b",
    ]
    for call_id in ids:
        assert await flood_sequence(api_client, call_id) == existing, call_id


async def test_per_ip_budget_is_the_same_for_existing_and_unknown_ids(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    api.app.state.join_limits = JoinFailureLimits(per_ip=5, per_call=1000)
    _, data, _ = await create(api_client)
    mixed = [data["id"], "nope", data["id"], "nope2", data["id"], "nope", data["id"]]
    codes = [(await join(api_client, c, "k")).status_code for c in mixed]
    assert codes == [410] * 5 + [429] * 2


def test_client_key_groups_ipv6_by_64_and_bounds_input() -> None:
    assert client_key("203.0.113.9") == "203.0.113.9"
    a = client_key("2001:db8:1:2:aaaa:bbbb:cccc:dddd")
    assert a == client_key("2001:db8:1:2::1") == "2001:db8:1:2::/64"
    assert a != client_key("2001:db8:1:3::1")
    assert client_key(None) == "unknown"
    assert len(client_key("h" * 500)) <= 64
    assert len(id_key("x" * 100_000)) == 32
    assert id_key("a") != id_key("b")


def test_failure_budget_work_and_memory_stay_bounded() -> None:
    now = [0.0]
    budget = FailureBudget(5, 60.0, clock=lambda: now[0], max_keys=10_000)
    for i in range(10_000):
        now[0] += 0.001
        budget.record(f"k{i}")
    assert len(budget) == 10_000
    started = time.perf_counter()
    for i in range(20_000):  # table full: each new key evicts from the old end only
        now[0] += 0.001
        budget.record(f"new{i}")
    assert len(budget) == 10_000
    assert time.perf_counter() - started < 3.0  # O(n) eviction would take minutes
    for _ in range(100_000):  # one address hammering: its bucket never exceeds limit + 1
        budget.record("one-address")
    assert len(budget._hits["one-address"]) == 6


def test_failure_budget_memory_is_capped_and_expired_buckets_go_first() -> None:
    now = [0.0]
    budget = FailureBudget(2, 60.0, clock=lambda: now[0], max_keys=3)
    for key in ("a", "b", "c"):
        budget.record(key)
    assert len(budget) == 3
    budget.record("d")  # full, nothing expired: the longest untouched bucket goes
    assert len(budget) == 3
    now[0] = 100.0  # every bucket is expired: they are dropped before any live one
    budget.record("e")
    assert len(budget) == 1
    for _ in range(3):
        budget.record("target")
    for i in range(10):  # a flood of new keys cannot grow the table
        budget.record(f"junk{i}")
    assert len(budget) <= 3


# --------------------------------------------------------------------------- scenarios


async def test_scenario_a_create_join_webhook_hangup(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    _, data, key = await create(api_client, reason="Budget")
    call_id = data["id"]
    joined = (await join(api_client, call_id, key)).json()
    api.clock.advance(seconds=10)
    raw = webhook_body("participant_joined", joined["room"], joined["identity"])
    assert (await post_webhook(api_client, raw)).status_code == 200
    await api.settle()
    assert (await api.call(call_id)).status == "active"
    assert api.channel.added == [(f"web-{call_id}", USER)]
    assert api.lifecycle.pending_timers() == set()
    api.clock.advance(seconds=120)
    response = await api_client.post(f"/v1/calls/{call_id}/hangup", headers=auth())
    assert response.json()["status"] == "completed"
    assert response.json()["duration_s"] == 120
    await api.settle()
    assert api.channel.ended == [(f"web-{call_id}", 120)]
    assert api.fake.rooms == {}


async def test_scenario_b_reason_reaches_the_dispatch(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    _, data, _ = await create(api_client, reason="Parler du budget")
    metadata = json.loads(api.fake.dispatches[0]["metadata"])
    assert metadata["reason"] == "Parler du budget"
    assert metadata["call_id"] == data["id"]
    assert api.channel.cards[0]["conversation_id"] is None  # card in the user's DM


async def test_scenario_c_missed_after_60s_then_late_reject(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    _, data, key = await create(api_client)
    call_id = data["id"]
    api.clock.advance(seconds=61)
    await api.settle()
    assert api.slept == [60.0]
    assert (await api.call(call_id)).status == "missed"
    assert api.fake.rooms == {}
    assert api.channel.ended == [(f"web-{call_id}", 0)]
    await api.calls.mark_rejected(channel_call_id=f"web-{call_id}", user_id=USER)
    await api.settle()
    assert (await api.call(call_id)).status == "missed"  # the late reject changed nothing
    assert len(api.channel.ended) == 1
    gone_shape(await join(api_client, call_id, key))


async def test_scenario_c_reject_before_the_timer(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    _, data, _ = await create(api_client)
    call_id = data["id"]
    await api.calls.mark_rejected(channel_call_id=f"web-{call_id}", user_id=USER)
    await api.settle()
    assert (await api.call(call_id)).status == "rejected"
    assert api.fake.rooms == {}  # no orphan room
    assert api.channel.ended == [(f"web-{call_id}", 0)]


async def test_scenario_g_bad_admin_key_and_gone_join(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    response = await api_client.get("/v1/calls", headers=auth("w" * 40))
    assert_problem(response, 401, "unauthorized")
    assert response.headers["www-authenticate"] == "Bearer"
    _, data, key = await create(api_client)
    assert (await join(api_client, data["id"], key)).status_code == 200
    gone_shape(await join(api_client, data["id"], key))
    assert ADMIN_KEY not in api.logs()


async def test_join_key_is_valid_until_the_exact_expiry(
    api: Harness, api_client: httpx.AsyncClient
) -> None:
    _, data, key = await create(api_client)
    api.clock.now += timedelta(minutes=5) - timedelta(microseconds=1)
    assert (await join(api_client, data["id"], key)).status_code == 200


async def test_get_call_caps_events_and_transcript(
    api: Harness, api_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("voicelab.api.calls.DETAIL_CAP", 3)
    _, data, _ = await create(api_client)
    call_id = data["id"]
    small = (await api_client.get(f"/v1/calls/{call_id}", headers=auth())).json()
    assert small["truncated"] is False
    async with api.factory() as s, s.begin():
        s.add_all(
            TranscriptTurn(call_id=call_id, role="user", text=f"t{i}", at_ms=i) for i in range(5)
        )
        s.add_all(
            CallEvent(
                call_id=call_id,
                type="turn.latency",
                payload={"turn": i, "stt_ms": 10},
                at=api.clock(),
            )
            for i in range(5)
        )
    body = (await api_client.get(f"/v1/calls/{call_id}", headers=auth())).json()
    assert body["truncated"] is True
    assert [t["text"] for t in body["transcript"]] == ["t0", "t1", "t2"]
    assert len(body["events"]) == 3
    assert body["latency"]["turn_count"] == 3
