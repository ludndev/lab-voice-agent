"""Phase 0 spike: does the Slack Calls API give us a call card that opens our join_url?

One process, one Socket Mode connection (slack-bolt async). Run it with `make slack-spike`.

  /callme [reason]          in Slack: calls.add + `call` block (in_channel fallback)
  --dm U123 --from U456     app-initiated call, no slash command (Q4); U123 is invited,
                            U456 is created_by (use two different accounts for Q3/Q5)
  --dm U123 --from U456 --listen   same, then keep listening (call_rejected, Q5)
  --end R0123               end a call left active (calls.end); needs only SLACK_BOT_TOKEN
  --no-users                omit `users` from calls.add (Q3 retry: invitee not pre-registered)

Environment: SLACK_BOT_TOKEN (xoxb-), SLACK_APP_TOKEN (xapp-), PUBLIC_BASE_URL;
optional SPIKE_INVITEE_ID (/callme invitee) and SPIKE_CALLER_ID (--from).
Tokens are never logged. Observations are written to docs/spike-results.json.
Not the production adapter (that is T-040): throwaway code.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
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

DEFAULT_RESULTS_PATH = Path(__file__).resolve().parent.parent / "docs" / "spike-results.json"

# Questions of the build brief (section 2). "code" = what this script can observe by itself.
QUESTIONS: dict[str, str] = {
    "q1_card_with_join_button": "Card with a join button in a channel and in a DM (visual + post)",
    "q2_join_url_opens_browser": "Click opens join_url in the browser (visual; join_url recorded)",
    "q3_mobile_notification": "Invitee gets a mobile notification (visual; use a 2nd account)",
    "q4_app_initiated_dm": "App creates the call alone: conversations.open + calls.add + post",
    "q5_call_rejected_socket_mode": "call_rejected arrives over Socket Mode (invitee != creator)",
    "q6_free_or_sandbox_workspace": "Free/sandbox workspace is enough (auth.test + errors)",
}


@dataclass
class SpikeConfig:
    public_base_url: str
    results_path: Path = DEFAULT_RESULTS_PATH
    # Slack user that /callme invites instead of the requester (use a SECOND account for Q3/Q5).
    invitee_id: str | None = None
    # Slack user recorded as `created_by` for --dm (must differ from the invitee for Q3/Q5).
    caller_id: str | None = None
    # When False, calls.add is sent without `users` (Q3 retry: registering the invitee as a
    # participant may suppress the ring/notification).
    send_users: bool = True

    @classmethod
    def from_env(cls, results_path: Path | None = None) -> SpikeConfig:
        base = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
        if not base:
            raise SystemExit("PUBLIC_BASE_URL is required (public HTTPS URL of the join page)")
        if not base.startswith("https://"):
            log.warning("PUBLIC_BASE_URL is not https: the browser microphone will not work")
        return cls(
            public_base_url=base,
            results_path=results_path or DEFAULT_RESULTS_PATH,
            invitee_id=os.environ.get("SPIKE_INVITEE_ID") or None,
            caller_id=os.environ.get("SPIKE_CALLER_ID") or None,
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
        return scrub(
            {
                "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "meta": self.meta,
                "questions": {
                    key: {"description": QUESTIONS[key], "observed": obs}
                    for key, obs in self.observations.items()
                },
                "note": "Visual answers: see docs/spike-slack-calls.md",
            }
        )

    def write(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n")


TOKEN_PATTERN = re.compile(r"xox[a-z]-[A-Za-z0-9-]+|xapp-[A-Za-z0-9-]+")


def scrub(value: Any) -> Any:
    """Defence in depth: never let a token-shaped string reach the report file."""
    if isinstance(value, str):
        return TOKEN_PATTERN.sub("[redacted-token]", value)
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


def payload(resp: Any) -> dict[str, Any]:
    """Body of a Slack response (`.data` on the real SDK response, the dict itself in mocks)."""
    data = getattr(resp, "data", resp)
    return data if isinstance(data, dict) else {}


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
    invitee_id: str,
    created_by: str,
    reason: str | None,
) -> tuple[str, str]:
    """calls.add (+ calls.info to read it back). Returns (slack_call_id, join_url).

    `created_by` is required by calls.add with a bot token. The invitee (`users`) should be a
    different person than the creator, otherwise Q3 (notification) and Q5 (call_rejected) cannot
    be answered reliably.
    """
    external_id = uuid.uuid4().hex
    join_url = build_join_url(config, external_id)
    users = [{"slack_id": invitee_id}] if config.send_users else None
    add_kwargs: dict[str, Any] = {
        "external_unique_id": external_id,
        "join_url": join_url,
        "title": make_title(reason),
        "created_by": created_by,
    }
    if users is not None:
        add_kwargs["users"] = users
    resp = await client.calls_add(**add_kwargs)
    call = payload(resp)["call"]
    call_id = str(call["id"])
    report.created_call_ids.append(call_id)
    caller_is_invitee = created_by == invitee_id
    if caller_is_invitee:
        log.warning("created_by == invitee: Q3 and Q5 results are NOT reliable (use a 2nd account)")
    report.record(
        "q2_join_url_opens_browser",
        step="calls.add",
        call_id=call_id,
        join_url=join_url,
        join_url_echoed=call.get("join_url"),
    )
    report.record(
        "q3_mobile_notification",
        step="calls.add",
        call_id=call_id,
        users=users,
        users_variant="with_users" if config.send_users else "no_users",
        created_by=created_by,
        caller_is_invitee=caller_is_invitee,
    )
    try:
        info = await client.calls_info(id=call_id)
        report.record(
            "q1_card_with_join_button",
            step="calls.info",
            call_id=call_id,
            users=payload(info)["call"].get("users"),
        )
    except SlackApiError as exc:
        report.record("q1_card_with_join_button", step="calls.info", error=slack_error(exc))
    return call_id, join_url


def make_callme_handler(config: SpikeConfig, report: SpikeReport) -> Callable[..., Awaitable[None]]:
    """Slash command listener. Bolt injects ack, command, client, respond.

    The requester is `created_by`. The invitee is SPIKE_INVITEE_ID when set (a second account,
    needed for Q3/Q5), else the requester.
    """

    async def callme(
        ack: Any, command: dict[str, Any], client: AsyncWebClient, respond: Any
    ) -> None:
        await ack()  # must happen within 3 s; everything else uses the client/respond
        user_id = command["user_id"]
        channel_id = command["channel_id"]
        reason = command.get("text") or None
        try:
            call_id, _ = await register_call(
                client,
                config,
                report,
                invitee_id=config.invitee_id or user_id,
                created_by=user_id,
                reason=reason,
            )
        except SlackApiError as exc:
            report.record("q6_free_or_sandbox_workspace", step="calls.add", error=slack_error(exc))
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
            outcome = await respond(
                response_type="in_channel", blocks=blocks, text="Appel vocal Voicelab"
            )
            status = getattr(outcome, "status_code", None)
            report.record(
                "q1_card_with_join_button",
                step="respond_in_channel_fallback",
                channel_id=channel_id,
                channel_type=_channel_kind(channel_id),
                ok=status == 200,
                status_code=status,
                body=str(getattr(outcome, "body", ""))[:200],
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
    invitee_id: str,
    created_by: str,
    reason: str | None = None,
) -> bool:
    """Question 4: app-initiated call, no slash command. Returns True if the card was posted.

    The call stays active until it is ended (`--end CALL_ID`, or Ctrl+C with `--listen`).
    """
    try:
        opened = await client.conversations_open(users=invitee_id)
        dm_id = str(payload(opened)["channel"]["id"])
        call_id, join_url = await register_call(
            client, config, report, invitee_id=invitee_id, created_by=created_by, reason=reason
        )
        await client.chat_postMessage(
            channel=dm_id, blocks=[call_block(call_id)], text="Appel vocal Voicelab"
        )
    except SlackApiError as exc:
        report.record("q4_app_initiated_dm", ok=False, user_id=invitee_id, error=slack_error(exc))
        return False
    report.record(
        "q4_app_initiated_dm",
        ok=True,
        user_id=invitee_id,
        created_by=created_by,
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


async def end_call(client: AsyncWebClient, call_id: str) -> bool:
    try:
        await client.calls_end(id=call_id, duration=0)
    except SlackApiError as exc:
        log.warning("calls.end %s: %s", call_id, slack_error(exc))
        return False
    return True


async def end_created_calls(client: AsyncWebClient, report: SpikeReport) -> None:
    for call_id in list(report.created_call_ids):
        await end_call(client, call_id)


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
        report.record("q6_free_or_sandbox_workspace", step="auth.test", error=slack_error(exc))


def build_app(config: SpikeConfig, report: SpikeReport, bot_token: str) -> Any:
    from slack_bolt.async_app import AsyncApp

    app = AsyncApp(token=bot_token)
    app.command("/callme")(make_callme_handler(config, report))
    app.event("call_rejected")(make_call_rejected_handler(report))
    return app


def resolve_caller(args: argparse.Namespace, config: SpikeConfig) -> str | None:
    return args.caller or config.caller_id


async def run(args: argparse.Namespace) -> int:
    bot_token = os.environ.get("SLACK_BOT_TOKEN", "")
    app_token = os.environ.get("SLACK_APP_TOKEN", "")

    if args.end:
        # Only needs the bot token: handled before loading the full config (PUBLIC_BASE_URL).
        if not bot_token.startswith("xoxb-"):
            print("SLACK_BOT_TOKEN (xoxb-...) is required", file=sys.stderr)
            return 2
        client = AsyncWebClient(token=bot_token)
        ended = await end_call(client, args.end)
        print(f"calls.end {args.end}: {'ended' if ended else 'failed'}")
        return 0 if ended else 1

    one_shot = bool(args.dm) and not args.listen
    if not bot_token.startswith("xoxb-") or (not one_shot and not app_token.startswith("xapp-")):
        print(
            "SLACK_BOT_TOKEN (xoxb-...) is required, plus SLACK_APP_TOKEN (xapp-...) to listen",
            file=sys.stderr,
        )
        return 2
    config = SpikeConfig.from_env(Path(args.results) if args.results else None)
    config.send_users = not args.no_users
    report = SpikeReport(path=config.results_path)
    report.meta["users_variant"] = "with_users" if config.send_users else "no_users"
    app = build_app(config, report, bot_token)

    caller = resolve_caller(args, config)
    if args.dm and not caller:
        print(
            "--dm needs --from USER_ID (or SPIKE_CALLER_ID): calls.add requires created_by with a "
            "bot token, and it must differ from the invitee for Q3/Q5",
            file=sys.stderr,
        )
        return 2

    await collect_workspace_meta(app.client, report)

    if args.dm and not args.listen:
        ok = await start_dm_call(app.client, config, report, args.dm, caller or "", args.reason)
        report.write()
        print(f"DM call: {'posted' if ok else 'failed'}; results in {config.results_path}")
        if ok:
            print(
                "The call stays active in Slack until: "
                f"slack_spike.py --end {report.created_call_ids[-1]}"
            )
        return 0 if ok else 1

    return await listen(app, app_token, config, report, args, caller)


async def listen(
    app: Any,
    app_token: str,
    config: SpikeConfig,
    report: SpikeReport,
    args: argparse.Namespace,
    caller: str | None,
    handler_factory: Callable[[Any, str], Any] | None = None,
) -> int:
    """Single process, single Socket Mode connection.

    Signal handlers are installed before connecting, and startup is wrapped in try/finally so
    that calls created so far are ended even if connecting or the optional DM call fails.
    """
    if handler_factory is None:
        from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler

        handler_factory = AsyncSocketModeHandler
    handler = handler_factory(app, app_token)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    connected = False
    try:
        await handler.connect_async()
        connected = True
        print("Connected (Socket Mode). Try /callme in Slack. Ctrl+C to stop and write the report.")
        if args.dm:
            await start_dm_call(app.client, config, report, args.dm, caller or "", args.reason)
        await stop.wait()
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)
        if connected:
            await handler.close_async()
        await end_created_calls(app.client, report)
        report.write()
    print(f"Report written to {config.results_path}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Slack Calls API spike (Phase 0)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dm", metavar="USER_ID", help="app-initiated call to this invitee (Q4)")
    p.add_argument(
        "--from",
        dest="caller",
        metavar="USER_ID",
        help="created_by for --dm (env SPIKE_CALLER_ID); must differ from the invitee for Q3/Q5",
    )
    p.add_argument("--reason", help="title suffix for --dm")
    p.add_argument(
        "--listen", action="store_true", help="with --dm: keep running to receive call_rejected"
    )
    mode.add_argument("--end", metavar="CALL_ID", help="end a call (calls.end) and exit")
    p.add_argument(
        "--no-users",
        action="store_true",
        help="do not send `users` to calls.add (Q3 retry if the invitee got no notification)",
    )
    p.add_argument("--results", help="where to write the JSON report")
    args = p.parse_args(argv)
    if args.end and args.listen:
        p.error("--end cannot be combined with --listen")
    return args


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    return asyncio.run(run(parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
