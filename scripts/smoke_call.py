"""End-to-end call check against a running stack (used by `make smoke`, scripts/smoke_stack.sh).

Web channel, the way a browser would do it, with a real LiveKit participant:

1. POST /v1/calls (admin Bearer)                      -> call `ringing`, one-time join link
2. POST /v1/calls/{id}/join (public, key in the body) -> LiveKit URL and token
3. connect a real rtc participant `user-<id>`          -> LiveKit sends the signed webhook
4. GET /v1/calls/{id}                                  -> `active` (the API verified the signature)
5. POST /v1/calls/{id}/hangup                          -> `completed`, the room is deleted

Run it from the backend environment (it uses httpx and the LiveKit SDK of the lockfile):

    uv --directory backend run python ../scripts/smoke_call.py --api-url http://127.0.0.1:8000 \
        --admin-key "$ADMIN_API_KEY" --livekit-http-url http://127.0.0.1:7880 \
        --livekit-key "$LIVEKIT_API_KEY" --livekit-secret "$LIVEKIT_API_SECRET"

Exit status 0 when every step passed. Nothing secret is printed.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from urllib.parse import parse_qs, urlparse

import httpx
from livekit import api, rtc


def ok(message: str) -> None:
    print(f"ok   {message}", flush=True)


class Failure(Exception):
    pass


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise Failure(message)


async def wait_for(check, timeout: float, what: str):  # noqa: ASYNC109 (a polling budget)
    deadline = time.monotonic() + timeout
    while True:
        value = await check()
        if value:
            return value
        if time.monotonic() > deadline:
            raise Failure(f"timeout waiting for {what}")
        await asyncio.sleep(0.5)


async def run(args: argparse.Namespace) -> None:
    headers = {"Authorization": f"Bearer {args.admin_key}"}
    async with httpx.AsyncClient(base_url=args.api_url, timeout=15, trust_env=False) as http:
        created = await http.post(
            "/v1/calls",
            headers=headers,
            json={"channel": "web", "user_id": "smoke-user", "reason": "smoke test"},
        )
        expect(created.status_code == 201, f"createCall answered {created.status_code}")
        call = created.json()
        call_id = call["id"]
        expect(call["status"] == "ringing", f"new call is {call['status']}, expected ringing")
        key = parse_qs(urlparse(call["join_url"]).query)["k"][0]
        ok("createCall -> ringing, one-time join link returned")

        join = await http.post(f"/v1/calls/{call_id}/join", json={"key": key})
        expect(join.status_code == 200, f"join answered {join.status_code}")
        grant = join.json()
        expect(grant["identity"] == f"user-{call_id}", "unexpected participant identity")
        ok("join key exchanged for a LiveKit token")
        again = await http.post(f"/v1/calls/{call_id}/join", json={"key": key})
        expect(again.status_code == 410, f"reused key answered {again.status_code}, expected 410")
        ok("the join key is single use (410 on reuse)")

        room = rtc.Room()
        url = args.livekit_url or grant["livekit_url"]
        await room.connect(url, grant["token"])
        try:
            ok(f"real rtc participant {grant['identity']} connected to LiveKit")

            async def is_active() -> bool:
                body = (await http.get(f"/v1/calls/{call_id}", headers=headers)).json()
                return body["status"] in ("active", "completed") and any(
                    e["type"] == "call.active" for e in body["events"]
                )

            await wait_for(is_active, args.timeout, "the call to become active (webhook)")
            ok("signed participant_joined webhook accepted by the API: call became active")

            hangup = await http.post(f"/v1/calls/{call_id}/hangup", headers=headers)
            expect(hangup.status_code == 200, f"hangup answered {hangup.status_code}")

            async def is_completed() -> bool:
                body = (await http.get(f"/v1/calls/{call_id}", headers=headers)).json()
                return body["status"] == "completed"

            await wait_for(is_completed, args.timeout, "the call to be completed")
            ok("hangup -> completed")
        finally:
            await room.disconnect()

    if args.livekit_http_url:
        lk = api.LiveKitAPI(args.livekit_http_url, args.livekit_key, args.livekit_secret)
        try:

            async def room_gone() -> bool:
                rooms = await lk.room.list_rooms(api.ListRoomsRequest())
                return all(r.name != grant["room"] for r in rooms.rooms)

            await wait_for(room_gone, args.timeout, "the LiveKit room to be deleted")
            ok("LiveKit room deleted")
        finally:
            await lk.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--admin-key", required=True)
    parser.add_argument("--livekit-url", help="override the LiveKit URL returned by join")
    parser.add_argument("--livekit-http-url", help="check that the room is deleted")
    parser.add_argument("--livekit-key", default="")
    parser.add_argument("--livekit-secret", default="")
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args()
    try:
        asyncio.run(run(args))
    except (Failure, httpx.HTTPError, KeyError, rtc.ConnectError) as exc:
        print(f"FAIL {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print("call smoke test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
