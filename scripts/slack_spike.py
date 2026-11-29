"""Phase 0 spike: does the Slack Calls API give us a call card that opens our join_url?

One process, one Socket Mode connection (slack-bolt async). Run it with `make slack-spike`.

  /callme [reason]          in Slack: calls.add + `call` block (in_channel fallback)
  --dm U123                 app-initiated call to a user, no slash command (question 4)
  --dm U123 --listen        same, then keep listening (call_rejected, question 5)

Environment: SLACK_BOT_TOKEN (xoxb-), SLACK_APP_TOKEN (xapp-), PUBLIC_BASE_URL.
Tokens are never logged. Observations are written to docs/spike-results.json.
Not the production adapter (that is T-040): throwaway code.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient

log = logging.getLogger("slack_spike")

DEFAULT_RESULTS_PATH = (
    Path(__file__).resolve().parent.parent / "docs" / "spike-results.json"
)

# Questions of the build brief (section 2). "code" = what this script can observe by itself.
QUESTIONS: dict[str, str] = {
    "q1_card_with_join_button": "Card with a join button in a channel and in a DM (visual + chat.postMessage result)",
    "q2_join_url_opens_browser": "Click opens join_url in the browser (visual; join_url recorded)",
    "q3_mobile_notification": "Invited user gets a mobile notification (visual; users sent recorded)",
    "q4_app_initiated_dm": "App creates the call alone: conversations.open + calls.add + postMessage",
    "q5_call_rejected_socket_mode": "call_rejected event arrives over Socket Mode",
    "q6_free_or_sandbox_workspace": "Free/sandbox workspace is enough (auth.test + errors seen)",
}


@dataclass
class SpikeConfig:
    public_base_url: str
    results_path: Path = DEFAULT_RESULTS_PATH

    @classmethod
    def from_env(cls, results_path: Path | None = None) -> SpikeConfig:
        base = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
        if not base:
            raise SystemExit(
                "PUBLIC_BASE_URL is required (public HTTPS URL of the join page)"
            )
        if not base.startswith("https://"):
            log.warning(
                "PUBLIC_BASE_URL is not https: the browser microphone will not work"
            )
        return cls(
            public_base_url=base, results_path=results_path or DEFAULT_RESULTS_PATH
        )


@dataclass
class SpikeReport:
    """Structured observations, one list per question. No secrets, no tokens."""

    path: Path | None = None
    observations: dict[str, list[dict[str, Any]]] = field(
        default_factory=lambda: {k: [] for k in QUESTIONS}
    )
    meta: dict[str, Any] = field(default_factory=dict)
    created_call_ids: list[str] = field(default_factory=list)

    def record(self, question: str, **data: Any) -> None:
        data["at"] = datetime.now(UTC).isoformat(timespec="seconds")
        self.observations[question].append(data)
        log.info("observation %s: %s", question, json.dumps(data, default=str))
        self.write()

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "meta": self.meta,
            "questions": {
                key: {"description": QUESTIONS[key], "observed": obs}
                for key, obs in self.observations.items()
            },
            "note": "Visual answers (card, click, notification, plan) go in docs/spike-slack-calls.md",
        }

    def write(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"
        )


def slack_error(exc: Exception) -> str:
    if isinstance(exc, SlackApiError):
        return str(exc.response.get("error", "unknown_error"))
    return f"{type(exc).__name__}"


def call_block(call_id: str) -> dict[str, str]:
    return {"type": "call", "call_id": call_id}


def build_join_url(config: SpikeConfig, call_ref: str) -> str:
    return f"{config.public_base_url}/join/?id={call_ref}&k=spike"


def make_title(reason: str | None) -> str:
    reason = (reason or "").strip()
    return f"Voicelab: {reason}"[:120] if reason else "Voicelab"


async def register_call(
    client: AsyncWebClient,
    config: SpikeConfig,
    report: SpikeReport,
    *,
    user_id: str,
    reason: str | None,
) -> tuple[str, str]:
    """calls.add (+ calls.info to read it back). Returns (slack_call_id, join_url).

    With a bot token `created_by` is required by calls.add, so the requester is used.
    """
    external_id = uuid.uuid4().hex
    join_url = build_join_url(config, external_id)
    users = [{"slack_id": user_id}]
    resp = await client.calls_add(
        external_unique_id=external_id,
        join_url=join_url,
        title=make_title(reason),
        created_by=user_id,
        users=users,
    )
    call = resp["call"]
    call_id = str(call["id"])
    report.created_call_ids.append(call_id)
    report.record(
        "q2_join_url_opens_browser",
        step="calls.add",
        call_id=call_id,
        join_url=join_url,
        join_url_echoed=call.get("join_url"),
    )
    report.record(
        "q3_mobile_notification", step="calls.add", call_id=call_id, users=users
    )
    try:
        info = await client.calls_info(id=call_id)
        report.record(
            "q1_card_with_join_button",
            step="calls.info",
            call_id=call_id,
            users=info["call"].get("users"),
        )
    except SlackApiError as exc:
        report.record(
            "q1_card_with_join_button", step="calls.info", error=slack_error(exc)
        )
    return call_id, join_url


def make_callme_handler(
    config: SpikeConfig, report: SpikeReport
) -> Callable[..., Awaitable[None]]:
    """Slash command listener. Bolt injects ack, command, client, respond."""

    async def callme(
        ack: Any, command: dict[str, Any], client: AsyncWebClient, respond: Any
    ) -> None:
        await ack()  # must happen within 3 s; everything else uses the client/respond
        user_id = command["user_id"]
        channel_id = command["channel_id"]
        reason = command.get("text") or None
        try:
            call_id, _ = await register_call(
                client, config, report, user_id=user_id, reason=reason
            )
        except SlackApiError as exc:
            report.record(
                "q6_free_or_sandbox_workspace", step="calls.add", error=slack_error(exc)
            )
            await respond(
                text=f"calls.add a échoué : {slack_error(exc)}",
                response_type="ephemeral",
            )
            return
        blocks = [call_block(call_id)]
        try:
            await client.chat_postMessage(
                channel=channel_id, blocks=blocks, text="Appel vocal Voicelab"
            )
            report.record(
                "q1_card_with_join_button",
                step="chat.postMessage",
                where="channel",
                channel_id=channel_id,
                channel_type=_channel_kind(channel_id),
                ok=True,
            )
        except SlackApiError as exc:
            # Private channel, group DM or DM the bot cannot post in: documented fallback.
            report.record(
                "q1_card_with_join_button",
                step="chat.postMessage",
                where="channel",
                channel_id=channel_id,
                channel_type=_channel_kind(channel_id),
                ok=False,
                error=slack_error(exc),
            )
            await respond(
                response_type="in_channel", blocks=blocks, text="Appel vocal Voicelab"
            )
            report.record(
                "q1_card_with_join_button",
                step="respond_in_channel_fallback",
                channel_id=channel_id,
                channel_type=_channel_kind(channel_id),
            )

    return callme


def _channel_kind(channel_id: str) -> str:
    return {"C": "public_or_private_channel", "G": "private_or_mpim", "D": "dm"}.get(
        channel_id[:1], "unknown"
    )


def make_call_rejected_handler(report: SpikeReport) -> Callable[..., Awaitable[None]]:
    async def call_rejected(event: dict[str, Any]) -> None:
        report.record(
            "q5_call_rejected_socket_mode",
            received=True,
            call_id=event.get("call_id"),
            user_id=event.get("user_id"),
            channel_id=event.get("channel_id"),
            external_unique_id=event.get("external_unique_id"),
        )

    return call_rejected


async def start_dm_call(
    client: AsyncWebClient,
    config: SpikeConfig,
    report: SpikeReport,
    user_id: str,
    reason: str | None = None,
) -> bool:
    """Question 4: app-initiated call, no slash command. Returns True if the card was posted."""
    try:
        opened = await client.conversations_open(users=user_id)
        dm_id = str(opened["channel"]["id"])
        call_id, join_url = await register_call(
            client, config, report, user_id=user_id, reason=reason
        )
        await client.chat_postMessage(
            channel=dm_id, blocks=[call_block(call_id)], text="Appel vocal Voicelab"
        )
    except SlackApiError as exc:
        report.record(
            "q4_app_initiated_dm", ok=False, user_id=user_id, error=slack_error(exc)
        )
        return False
    report.record(
        "q4_app_initiated_dm",
        ok=True,
        user_id=user_id,
        dm_channel_id=dm_id,
        call_id=call_id,
    )
    report.record(
        "q1_card_with_join_button",
        step="chat.postMessage",
        where="dm",
        channel_id=dm_id,
        ok=True,
        join_url=join_url,
    )
    return True


async def end_created_calls(client: AsyncWebClient, report: SpikeReport) -> None:
    for call_id in list(report.created_call_ids):
        try:
            await client.calls_end(id=call_id, duration=0)
        except SlackApiError as exc:
            log.warning("calls.end %s: %s", call_id, slack_error(exc))


async def collect_workspace_meta(client: AsyncWebClient, report: SpikeReport) -> None:
    """Question 6: record which workspace the spike ran on (plan is filled in by hand)."""
    try:
        auth = await client.auth_test()
        report.meta["workspace"] = {
            "team_id": auth.get("team_id"),
            "team": auth.get("team"),
            "enterprise_id": auth.get("enterprise_id"),
            "bot_user_id": auth.get("user_id"),
        }
        report.record("q6_free_or_sandbox_workspace", step="auth.test", ok=True)
    except SlackApiError as exc:
        report.record(
            "q6_free_or_sandbox_workspace", step="auth.test", error=slack_error(exc)
        )


def build_app(config: SpikeConfig, report: SpikeReport, bot_token: str) -> Any:
    from slack_bolt.async_app import AsyncApp

    app = AsyncApp(token=bot_token)
    app.command("/callme")(make_callme_handler(config, report))
    app.event("call_rejected")(make_call_rejected_handler(report))
    return app


async def run(args: argparse.Namespace) -> int:
    from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler

    bot_token = os.environ.get("SLACK_BOT_TOKEN", "")
    app_token = os.environ.get("SLACK_APP_TOKEN", "")
    if not bot_token.startswith("xoxb-") or not app_token.startswith("xapp-"):
        print(
            "SLACK_BOT_TOKEN (xoxb-...) and SLACK_APP_TOKEN (xapp-...) are required",
            file=sys.stderr,
        )
        return 2
    config = SpikeConfig.from_env(Path(args.results) if args.results else None)
    report = SpikeReport(path=config.results_path)
    app = build_app(config, report, bot_token)
    await collect_workspace_meta(app.client, report)

    if args.dm and not args.listen:
        ok = await start_dm_call(app.client, config, report, args.dm, args.reason)
        report.write()
        print(
            f"DM call: {'posted' if ok else 'failed'}; results in {config.results_path}"
        )
        return 0 if ok else 1

    # Single process, single Socket Mode connection.
    handler = AsyncSocketModeHandler(app, app_token)
    await handler.connect_async()
    print(
        "Connected (Socket Mode). Try /callme in Slack. Ctrl+C to stop and write the report."
    )
    if args.dm:
        await start_dm_call(app.client, config, report, args.dm, args.reason)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    await handler.close_async()
    await end_created_calls(app.client, report)
    report.write()
    print(f"Report written to {config.results_path}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Slack Calls API spike (Phase 0)")
    p.add_argument(
        "--dm", metavar="USER_ID", help="app-initiated call to this Slack user (Q4)"
    )
    p.add_argument("--reason", help="title suffix for --dm")
    p.add_argument(
        "--listen",
        action="store_true",
        help="with --dm: keep running to receive call_rejected",
    )
    p.add_argument("--results", help="where to write the JSON report")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    return asyncio.run(run(parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
