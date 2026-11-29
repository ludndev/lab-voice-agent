"""Throwaway (T-011): mint a short-lived LiveKit access token for the test page.

Usage (from the repo root):
    uv --directory backend run python ../scripts/dev_token.py ROOM IDENTITY [--ttl 600]

Reads LIVEKIT_API_KEY / LIVEKIT_API_SECRET from the environment; if LIVEKIT_PUBLIC_URL is set
it also prints a ready-to-open page URL (base from PAGE_BASE_URL, default http://localhost:8080).
The secret is never printed.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping
from datetime import timedelta
from urllib.parse import urlencode

from livekit import api

DEFAULT_TTL_SECONDS = 600
DEFAULT_PAGE_BASE_URL = "http://localhost:8080"


def mint_token(
    api_key: str,
    api_secret: str,
    room: str,
    identity: str,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
) -> str:
    """Return a JWT allowing `identity` to join `room` only, valid `ttl_seconds`."""
    if not api_key or not api_secret:
        raise ValueError("LIVEKIT_API_KEY and LIVEKIT_API_SECRET are required")
    if not room or not identity:
        raise ValueError("room and identity must be non-empty")
    if ttl_seconds <= 0:
        raise ValueError("ttl must be positive")
    return (
        api.AccessToken(api_key, api_secret)
        .with_identity(identity)
        .with_name(identity)
        .with_ttl(timedelta(seconds=ttl_seconds))
        .with_grants(api.VideoGrants(room_join=True, room=room))
        .to_jwt()
    )


def build_page_url(page_base_url: str, livekit_url: str, token: str) -> str:
    # Fragment, not query: it is not sent to the web server (no token in its access log).
    fragment = urlencode({"url": livekit_url, "token": token})
    return f"{page_base_url.rstrip('/')}/#{fragment}"


def run(argv: list[str], env: Mapping[str, str]) -> int:
    parser = argparse.ArgumentParser(description="Mint a short-lived LiveKit token")
    parser.add_argument("room")
    parser.add_argument("identity")
    parser.add_argument(
        "--ttl", type=int, default=DEFAULT_TTL_SECONDS, help="seconds (default 600)"
    )
    args = parser.parse_args(argv)
    try:
        token = mint_token(
            env.get("LIVEKIT_API_KEY", ""),
            env.get("LIVEKIT_API_SECRET", ""),
            args.room,
            args.identity,
            args.ttl,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(token)
    public_url = env.get("LIVEKIT_PUBLIC_URL", "")
    if public_url:
        base = env.get("PAGE_BASE_URL", DEFAULT_PAGE_BASE_URL)
        print(build_page_url(base, public_url, token))
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:], os.environ))
