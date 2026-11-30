"""Slack user directory and search: pagination, cache TTL, filters, bounds, lock. Offline."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from slack_fakes import FakeWebClient, make_channel, member, slack_error, users_page
from voicelab.channels.slack.client import SlackFailure
from voicelab.channels.slack.users import parse_member

ADA = member("U1", "ada", real_name="Ada Lovelace", display_name="ada.l", image="https://a/ada.png")
BOB = member("U2", "bob", real_name="Robert Martin", email="bobby@corp.example")
CHARLIE = member("U3", "charlie", real_name="Charlie Adams")
GONE = member("U4", "adagone", real_name="Ada Gone", deleted=True)
BOT = member("U5", "adabot", real_name="Ada Bot", is_bot=True)
SLACKBOT = member("USLACKBOT", "slackbot", real_name="Slackbot")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def directory_client(*members: dict[str, Any]) -> FakeWebClient:
    client = FakeWebClient()
    client.defaults["users.list"] = users_page(list(members))
    return client


async def test_search_filters_and_matches_every_name_field() -> None:
    client = directory_client(ADA, BOB, CHARLIE, GONE, BOT, SLACKBOT)
    channel = make_channel(client)
    ids = lambda users: [u.id for u in users]  # noqa: E731
    # case-insensitive, real name / name / display name / email local part
    assert ids(await channel.search_users("ADA", 10)) == ["U1", "U3"]  # prefix first, then contains
    assert ids(await channel.search_users("lovelace", 10)) == ["U1"]
    assert ids(await channel.search_users("ada.l", 10)) == ["U1"]
    assert ids(await channel.search_users("bobby", 10)) == ["U2"]
    assert ids(await channel.search_users("robert", 10)) == ["U2"]
    # deleted, bots and Slackbot never come back
    assert ids(await channel.search_users("slack", 10)) == []
    assert ids(await channel.search_users("gone", 10)) == []
    assert ids(await channel.search_users("bot", 10)) == []
    assert len(client.named("users.list")) == 1  # one fetch served every search


async def test_search_result_shape_never_exposes_the_email() -> None:
    channel = make_channel(directory_client(ADA, BOB))
    (ada,) = await channel.search_users("lovelace", 5)
    assert (ada.id, ada.display_name, ada.avatar_url) == ("U1", "ada.l", "https://a/ada.png")
    (bob,) = await channel.search_users("bob", 5)
    assert bob.display_name == "Robert Martin"
    assert bob.avatar_url is None
    assert "corp.example" not in repr(bob)


async def test_search_limit_empty_query_and_ordering() -> None:
    many = [member(f"U{i:03d}", f"user{i:03d}", real_name=f"Name {i:03d}") for i in range(30)]
    channel = make_channel(directory_client(*many))
    assert len(await channel.search_users("name", 7)) == 7
    assert await channel.search_users("   ", 7) == []
    assert await channel.search_users("name", 0) == []
    names = [u.display_name for u in await channel.search_users("name", 30)]
    assert names == sorted(names)


async def test_pagination_follows_cursors() -> None:
    client = FakeWebClient()
    client.push(
        "users.list",
        users_page([ADA], "cur1"),
        users_page([BOB], "cur2"),
        users_page([CHARLIE], ""),
    )
    channel = make_channel(client)
    assert [u.id for u in await channel.search_users("ada", 10)] == ["U1", "U3"]
    assert [u.id for u in await channel.search_users("b", 10)] == ["U2"]
    pages = client.named("users.list")
    assert [p.get("cursor") for p in pages] == [None, "cur1", "cur2"]
    assert all(p["limit"] == 200 for p in pages)


async def test_pages_and_members_are_bounded() -> None:
    from voicelab.channels.slack.client import SlackApi
    from voicelab.channels.slack.users import UserDirectory

    client = FakeWebClient()
    # endless cursors: stops at max_pages
    client.defaults["users.list"] = users_page([ADA], "more")
    directory = UserDirectory(SlackApi(client), max_pages=3)  # type: ignore[arg-type]
    await directory.search("ada", 5)
    assert len(client.named("users.list")) == 3

    big = FakeWebClient()
    big.defaults["users.list"] = users_page([member(f"U{i}", f"u{i}") for i in range(50)], "more")
    capped = UserDirectory(SlackApi(big), max_members=20)  # type: ignore[arg-type]
    assert len(await capped.search("u", 25)) == 20
    assert len(big.named("users.list")) == 1  # stopped as soon as the member bound was hit


async def test_cache_ttl_with_injected_clock() -> None:
    client = directory_client(ADA)
    clock = Clock()
    channel = make_channel(client, clock=clock)
    await channel.search_users("ada", 5)
    clock.now += 299
    await channel.search_users("ada", 5)
    assert len(client.named("users.list")) == 1
    clock.now += 2  # 301 s: expired
    await channel.search_users("ada", 5)
    assert len(client.named("users.list")) == 2


async def test_concurrent_searches_share_one_refresh() -> None:
    client = directory_client(ADA, BOB)
    client.delay["users.list"] = 0.05
    channel = make_channel(client)
    results = await asyncio.gather(*(channel.search_users("a", 5) for _ in range(10)))
    assert all(r == results[0] for r in results)
    assert len(client.named("users.list")) == 1


async def test_failed_refresh_serves_the_stale_directory() -> None:
    client = directory_client(ADA)
    clock = Clock()
    channel = make_channel(client, clock=clock)
    await channel.search_users("ada", 5)
    clock.now += 1000
    client.push("users.list", slack_error("ratelimited"))
    assert [u.id for u in await channel.search_users("ada", 5)] == ["U1"]
    # and a retry is attempted again next time (the stale entry was not marked fresh)
    await channel.search_users("ada", 5)
    assert len(client.named("users.list")) == 3


async def test_failed_first_load_raises_a_retryable_channel_failure() -> None:
    client = FakeWebClient()
    client.push("users.list", slack_error("ratelimited"))
    channel = make_channel(client)
    with pytest.raises(SlackFailure) as info:
        await channel.search_users("ada", 5)
    assert info.value.retryable
    client.push("users.list", slack_error("missing_scope"))
    with pytest.raises(SlackFailure) as info:
        await channel.search_users("ada", 5)
    assert not info.value.retryable


async def test_parse_member_tolerates_missing_profile_fields() -> None:
    assert parse_member("nope") is None
    assert parse_member({"name": "x"}) is None
    entry = parse_member({"id": "U9", "name": "zed", "profile": None})
    assert entry is not None and entry.user.display_name == "zed"
    entry = parse_member({"id": "U8"})
    assert entry is not None and entry.user.display_name == "U8"
    assert parse_member({"id": "U7", "is_app_user": True}) is None
