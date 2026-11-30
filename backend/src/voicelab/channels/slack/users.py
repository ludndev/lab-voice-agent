"""Workspace user directory for the admin "call" button: cached `users.list`, local search."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import structlog

from voicelab.channels.base import ChannelUser
from voicelab.channels.slack.client import SlackApi, SlackFailure
from voicelab.core.errors import ChannelFailed

log = structlog.get_logger("voicelab.channels.slack")

CACHE_TTL_S = 300.0
PAGE_SIZE = 200
MAX_PAGES = 25
MAX_MEMBERS = 5000
# Whole directory refresh bound (users.list is tier 2: about 20 requests a minute).
REFRESH_TIMEOUT_S = 25.0
SLACKBOT_ID = "USLACKBOT"
AVATAR_KEYS = ("image_72", "image_48", "image_192", "image_32", "image_24")


@dataclass(frozen=True)
class _Entry:
    user: ChannelUser
    keys: tuple[str, ...]  # lower-cased search keys
    sort_key: str


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def parse_member(member: Any) -> _Entry | None:
    """A human, active workspace member as a directory entry, else None."""
    if not isinstance(member, dict):
        return None
    uid = _text(member.get("id"))
    if not uid or uid == SLACKBOT_ID or member.get("deleted") or member.get("is_bot"):
        return None
    if member.get("is_app_user"):
        return None
    profile = member.get("profile")
    profile = profile if isinstance(profile, dict) else {}
    name = _text(member.get("name"))
    real = _text(member.get("real_name")) or _text(profile.get("real_name"))
    display = _text(profile.get("display_name"))
    email = _text(profile.get("email"))
    # The email is only a matching key (local part): it is never returned.
    email_local = email.split("@", 1)[0] if "@" in email else ""
    shown = display or real or name or uid
    avatar = next((a for k in AVATAR_KEYS if (a := _text(profile.get(k)))), None)
    keys = tuple(k.casefold() for k in (name, real, display, email_local) if k)
    return _Entry(
        ChannelUser(id=uid, display_name=shown, avatar_url=avatar), keys, shown.casefold()
    )


class UserDirectory:
    """Bounded in-memory cache of the workspace members, refreshed at most once per TTL.

    One refresh at a time per process (`asyncio.Lock`): concurrent searches wait for it and
    share its result. When a refresh fails the previous (stale) directory is served, if any.
    """

    def __init__(
        self,
        api: SlackApi,
        *,
        ttl_s: float = CACHE_TTL_S,
        clock: Callable[[], float] = time.monotonic,
        page_size: int = PAGE_SIZE,
        max_pages: int = MAX_PAGES,
        max_members: int = MAX_MEMBERS,
    ) -> None:
        self._api = api
        self._ttl = ttl_s
        self._clock = clock
        self._page_size = page_size
        self._max_pages = max_pages
        self._max_members = max_members
        self._lock = asyncio.Lock()
        self._entries: list[_Entry] = []
        self._loaded_at: float | None = None

    def _fresh(self) -> bool:
        return self._loaded_at is not None and self._clock() - self._loaded_at < self._ttl

    async def search(self, query: str, limit: int) -> list[ChannelUser]:
        needle = query.strip().casefold()
        if not needle or limit <= 0:
            return []
        entries = await self._directory()
        starts: list[_Entry] = []
        contains: list[_Entry] = []
        for entry in entries:
            if any(k.startswith(needle) for k in entry.keys):
                starts.append(entry)
            elif any(needle in k for k in entry.keys):
                contains.append(entry)
        ranked = sorted(starts, key=lambda e: e.sort_key) + sorted(
            contains, key=lambda e: e.sort_key
        )
        return [e.user for e in ranked[:limit]]

    async def _directory(self) -> list[_Entry]:
        if self._fresh():
            return self._entries
        async with self._lock:
            if self._fresh():  # another task refreshed while we waited
                return self._entries
            failed: ChannelFailed | None = None
            entries: list[_Entry] = []
            try:
                async with asyncio.timeout(REFRESH_TIMEOUT_S):
                    entries = await self._fetch()
            except ChannelFailed as exc:
                failed = exc
            except TimeoutError:
                failed = SlackFailure("timeout")
            if failed is not None:
                if self._loaded_at is None:
                    raise failed
                log.warning("slack_user_directory_stale")
                return self._entries
            self._entries = entries
            self._loaded_at = self._clock()
            return entries

    async def _fetch(self) -> list[_Entry]:
        entries: list[_Entry] = []
        cursor: str | None = None
        for _ in range(self._max_pages):
            kwargs: dict[str, Any] = {"limit": self._page_size}
            if cursor:
                kwargs["cursor"] = cursor
            data = await self._api.call("users.list", self._api.client.users_list, **kwargs)
            for member in data.get("members") or []:
                entry = parse_member(member)
                if entry is not None:
                    entries.append(entry)
                    if len(entries) >= self._max_members:
                        log.warning("slack_user_directory_truncated", members=len(entries))
                        return entries
            meta = data.get("response_metadata")
            cursor = _text(meta.get("next_cursor")) if isinstance(meta, dict) else ""
            if not cursor:
                return entries
        log.warning("slack_user_directory_truncated", pages=self._max_pages)
        return entries
