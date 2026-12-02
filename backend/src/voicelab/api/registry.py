"""Router registry: the only place where tickets add their routes.

`main.create_app` includes every router of `ROUTERS` in order, so parallel tickets add one
line here and never edit `main.py`. Rules:

- Routes under `/v1` use `voicelab.api.auth.v1_router(...)`, which applies `require_admin`.
- A public route (join with a one-time key, LiveKit webhook, health) uses a plain `APIRouter`
  and must be justified in its ticket.
- The admin `StaticFiles` mount is not a router: `main.mount_static` adds it after this list.
"""

from __future__ import annotations

from fastapi import APIRouter

from voicelab.api import (
    agent,
    app_settings,
    calls,
    channels,
    docs,
    health,
    join,
    providers,
    slack_events,
    status,
    webhooks,
)

ROUTERS: list[APIRouter] = [
    health.router,
    status.router,
    agent.router,
    providers.router,
    app_settings.router,
    calls.router,
    channels.router,
    join.router,  # public: one-time join key in the body
    webhooks.router,  # public: LiveKit signature
    slack_events.router,  # public: Slack signature (HTTP mode only, 404 otherwise)
    docs.router,
]
