"""HTTP mode: Bolt's FastAPI request handler. Signature verification stays enabled: the Bolt app
is built with the signing secret and rejects a request whose `X-Slack-Signature` is wrong or whose
timestamp is older than five minutes."""

from __future__ import annotations

from typing import Any

from slack_bolt.adapter.fastapi.async_handler import AsyncSlackRequestHandler
from slack_bolt.async_app import AsyncApp


def make_http_handler(app: AsyncApp) -> Any:
    return AsyncSlackRequestHandler(app)
