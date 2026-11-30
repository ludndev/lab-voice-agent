"""RFC 9457 problem details (`application/problem+json`) with stable machine codes."""

from __future__ import annotations

from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from voicelab.core.errors import DomainError

PROBLEM_MEDIA_TYPE = "application/problem+json"
PROBLEM_TYPE_PREFIX = "urn:voicelab:problem:"


class ErrorCode:
    """Stable `code` values. Clients match on these, never on `title` or `detail`."""

    BAD_REQUEST = "bad_request"
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    CONFLICT = "conflict"
    VALIDATION_ERROR = "validation_error"
    TOO_MANY_REQUESTS = "too_many_requests"
    INTERNAL_ERROR = "internal_error"
    SERVICE_UNAVAILABLE = "service_unavailable"
    HTTP_ERROR = "http_error"
    # Calls (T-031). `join_gone` is the ONE public code of every join-key failure.
    JOIN_GONE = "join_gone"
    INVALID_CURSOR = "invalid_cursor"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    INVALID_PAYLOAD = "invalid_payload"


_CODE_BY_STATUS = {
    400: ErrorCode.BAD_REQUEST,
    401: ErrorCode.UNAUTHORIZED,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    405: ErrorCode.METHOD_NOT_ALLOWED,
    409: ErrorCode.CONFLICT,
    422: ErrorCode.VALIDATION_ERROR,
    429: ErrorCode.TOO_MANY_REQUESTS,
    500: ErrorCode.INTERNAL_ERROR,
    503: ErrorCode.SERVICE_UNAVAILABLE,
}


class FieldError(BaseModel):
    """One invalid field. The offending input value is never included."""

    loc: list[str | int] = Field(description="Location of the field, e.g. ['body', 'name'].")
    msg: str
    type: str


class ProblemDetail(BaseModel):
    """RFC 9457 problem details plus the stable `code` extension member."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "type": "urn:voicelab:problem:unauthorized",
                    "title": "Unauthorized",
                    "status": 401,
                    "detail": "Missing or invalid bearer token.",
                    "instance": "/v1/status",
                    "code": "unauthorized",
                }
            ]
        }
    )

    type: str = Field(description="URI reference identifying the problem type.")
    title: str = Field(description="Short summary, stable for a given type.")
    status: int = Field(description="HTTP status code.")
    detail: str = Field(description="Explanation specific to this occurrence.")
    instance: str = Field(description="Request path of this occurrence.")
    code: str = Field(description="Stable machine-readable error code.")
    errors: list[FieldError] | None = Field(
        default=None, description="Per-field errors (validation_error only)."
    )


# Declared on every /v1 router (see auth.v1_router). main.py moves the schema to the
# application/problem+json media type in the generated OpenAPI document.
PROBLEM_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {
        "model": ProblemDetail,
        "description": "Missing or invalid bearer token (`code`: `unauthorized`).",
    },
    422: {
        "model": ProblemDetail,
        "description": "Validation error (`code`: `validation_error`).",
    },
}


class ApiError(Exception):
    """Domain error carrying a stable `code`. Raise it from routes and services."""

    def __init__(
        self,
        status_code: int,
        code: str,
        detail: str,
        *,
        title: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail
        self.title = title
        self.headers = headers


def problem_response(
    request: Request,
    status_code: int,
    code: str,
    detail: str,
    *,
    title: str | None = None,
    headers: Mapping[str, str] | None = None,
    errors: list[dict[str, Any]] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": f"{PROBLEM_TYPE_PREFIX}{code}",
        "title": title or _phrase(status_code),
        "status": status_code,
        "detail": detail,
        "instance": request.url.path,
        "code": code,
    }
    if errors is not None:
        body["errors"] = errors
    return JSONResponse(
        body, status_code=status_code, headers=headers, media_type=PROBLEM_MEDIA_TYPE
    )


def _phrase(status_code: int) -> str:
    try:
        return HTTPStatus(status_code).phrase
    except ValueError:
        return "Error"


async def _api_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    return problem_response(
        request, exc.status_code, exc.code, exc.detail, title=exc.title, headers=exc.headers
    )


async def _http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    code = _CODE_BY_STATUS.get(exc.status_code, ErrorCode.HTTP_ERROR)
    detail = exc.detail if isinstance(exc.detail, str) else _phrase(exc.status_code)
    return problem_response(request, exc.status_code, code, detail, headers=exc.headers)


async def _validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    # Only loc/msg/type: `input` and `ctx` can contain what the client sent.
    errors = [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
    return problem_response(
        request, 422, ErrorCode.VALIDATION_ERROR, "The request is invalid.", errors=errors
    )


# Domain error `code` -> (HTTP status, fixed public detail). Details never echo input values.
DOMAIN_PROBLEMS: dict[str, tuple[int, str]] = {
    "call_not_found": (404, "Call not found."),
    "invalid_transition": (409, "This call status change is not allowed."),
    "unknown_channel": (422, "Unknown channel."),
    "user_not_allowed": (403, "This user may not start calls."),
    "channel_failed": (502, "The channel could not register the call."),
    "room_failed": (503, "The media room could not be prepared."),
    "dispatch_failed": (503, "The voice agent could not be dispatched."),
}


async def _domain_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, DomainError)
    status, detail = DOMAIN_PROBLEMS.get(exc.code, (500, "Internal server error."))
    code = exc.code if exc.code in DOMAIN_PROBLEMS else ErrorCode.INTERNAL_ERROR
    return problem_response(request, status, code, detail)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, _domain_error_handler)
    app.add_exception_handler(ApiError, _api_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
