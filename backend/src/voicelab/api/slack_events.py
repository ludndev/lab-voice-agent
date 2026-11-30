"""`POST /slack/events`: Slack Events API in HTTP mode (`SLACK_MODE=http`).

Public route (Slack cannot send the admin key): the request signature is verified by the Slack
adapter (signing secret, five-minute window) before anything is dispatched. In Socket Mode
(default) the route answers 404. Not part of the OpenAPI document.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from voicelab.api.errors import ApiError, ErrorCode

router = APIRouter()


@router.post("/slack/events", include_in_schema=False)
async def slack_events(request: Request) -> Response:
    handler = getattr(request.app.state, "slack_http", None)
    if handler is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, "Not found.")
    return await handler.handle_http(request)
