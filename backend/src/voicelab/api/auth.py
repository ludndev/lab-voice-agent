"""Bearer authentication with `ADMIN_API_KEY` for every `/v1/*` route."""

from __future__ import annotations

import secrets
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from voicelab.api.deps import AppSettings
from voicelab.api.errors import PROBLEM_RESPONSES, ApiError, ErrorCode

# auto_error=False: a missing header must produce our problem+json 401, not FastAPI's default.
bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="AdminBearer",
    description="`Authorization: Bearer <ADMIN_API_KEY>`.",
)


def _unauthorized() -> ApiError:
    return ApiError(
        401,
        ErrorCode.UNAUTHORIZED,
        "Missing or invalid bearer token.",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def require_admin(
    settings: AppSettings,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> None:
    """Reject the request unless it carries the admin key. The key is never logged."""
    if credentials is None:
        raise _unauthorized()
    expected = settings.admin_api_key.get_secret_value().encode()
    # compare_digest on bytes: constant time, and no TypeError on non-ASCII input.
    if not secrets.compare_digest(credentials.credentials.encode(), expected):
        raise _unauthorized()


def v1_router(**kwargs: Any) -> APIRouter:
    """Router for `/v1/*`: admin auth on every route and the problem responses in OpenAPI.

    Public exceptions (join with a one-time key, LiveKit webhook) use a plain `APIRouter`
    registered explicitly in the registry.
    """
    dependencies = [Depends(require_admin), *kwargs.pop("dependencies", [])]
    responses = {**PROBLEM_RESPONSES, **kwargs.pop("responses", {})}
    return APIRouter(prefix="/v1", dependencies=dependencies, responses=responses, **kwargs)
