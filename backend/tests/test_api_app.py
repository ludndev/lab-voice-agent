import asyncio
import io
import json
import logging
import sqlite3
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog
from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from voicelab.api.auth import require_admin, v1_router
from voicelab.api.deps import get_db_session
from voicelab.api.errors import ApiError, ErrorCode
from voicelab.api.health import get_livekit_probe, probe_livekit
from voicelab.api.main import create_app, generate_operation_id, run
from voicelab.api.middleware import RequestLogMiddleware
from voicelab.core.config import Settings
from voicelab.core.logs import bind_call_id, configure_logging

# Token-shaped values are assembled at runtime so that no literal matching a secret scanner rule
# exists in the repository (these are fabricated and were never valid credentials).
BOT_TOKEN_FIXTURE = "-".join(["xoxb", "123", "456", "abc"])
APP_TOKEN_FIXTURE = "-".join(["xapp", "1", "A", "2", "b"])

KEY = "k" * 40
ORIGIN = "https://admin.example.com"


class Item(BaseModel):
    count: int


def make_settings(tmp_path: Path, **kwargs: Any) -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'api.db'}",
        admin_api_key=KEY,
        **kwargs,
    )


def add_test_routes(app: FastAPI) -> None:
    router = v1_router(tags=["test"])

    @router.get("/_ping", operation_id="testPing", summary="Protected ping")
    async def ping() -> dict[str, bool]:
        return {"ok": True}

    @router.post("/_items", operation_id="testCreateItem", summary="Validate an item")
    async def create_item(item: Item) -> Item:
        return item

    @router.get("/_domain", operation_id="testDomain", summary="Domain error")
    async def domain() -> None:
        raise ApiError(409, "already_exists", "Already there.")

    @router.get("/_boom", operation_id="testBoom", summary="Unexpected error")
    async def boom() -> None:
        raise RuntimeError("db password is hunter2")

    app.include_router(router)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
def log_stream() -> io.StringIO:
    return io.StringIO()


@pytest.fixture
async def app(settings: Settings, log_stream: io.StringIO) -> AsyncIterator[FastAPI]:
    app = create_app(settings)
    configure_logging("test", stream=log_stream)
    add_test_routes(app)
    # httpx does not run the lifespan: enter it ourselves (migrations + seed + engine).
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def auth(key: str = KEY) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def assert_problem(response: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["status"] == status
    assert body["code"] == code
    assert body["type"] == f"urn:voicelab:problem:{code}"
    assert body["title"]
    assert body["detail"]
    assert body["instance"].startswith("/")
    return body


# --- authentication ---------------------------------------------------------------------


async def test_valid_key_reaches_protected_route(client: httpx.AsyncClient) -> None:
    response = await client.get("/v1/_ping", headers=auth())
    assert response.status_code == 200
    assert response.json() == {"ok": True}


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": f"Basic {KEY}"},
        {"Authorization": "Bearer"},
        {"Authorization": b"Bearer cl\xe9-\xe9"},
    ],
)
async def test_missing_or_invalid_key_is_401(client: httpx.AsyncClient, headers: Any) -> None:
    response = await client.get("/v1/_ping", headers=headers)
    assert_problem(response, 401, ErrorCode.UNAUTHORIZED)
    assert response.headers["www-authenticate"] == "Bearer"


# Public routes under /v1 (method, path template). Later tickets extend this set, with a reason.
# `POST /webhooks/livekit` (signature verified) is outside /v1, so it is not listed.
PUBLIC_ROUTES = {
    ("POST", "/v1/calls/{call_id}/join"),  # one-time join key
}


async def test_all_v1_routes_require_admin(app: FastAPI) -> None:
    # `iter_route_contexts` and `ctx.dependant` are FastAPI 0.165 routing APIs: revisit this
    # test on a FastAPI upgrade.
    checked = 0
    for ctx in iter_route_contexts(app.routes):
        path = ctx.path or ""
        if not path.startswith("/v1"):
            continue
        # WebSocket routes and mounts have no methods and no `dependant`: they fail below.
        for method in ctx.methods or {"WEBSOCKET/MOUNT"}:
            if (method, path) in PUBLIC_ROUTES:
                continue
            dependant = getattr(ctx, "dependant", None)
            assert dependant is not None, f"{method} {path} is not an APIRoute"
            assert require_admin in {d.call for d in dependant.dependencies}, f"{method} {path}"
            checked += 1
    assert checked


async def test_health_answers_head(client: httpx.AsyncClient, livekit_up: None) -> None:
    assert (await client.head("/healthz")).status_code == 200
    assert (await client.head("/readyz")).status_code == 200


async def test_request_id_is_reset_after_each_request(client: httpx.AsyncClient) -> None:
    await client.get("/healthz")
    assert "request_id" not in structlog.contextvars.get_contextvars()


async def test_error_after_response_started_keeps_sent_status(log_stream: io.StringIO) -> None:
    async def app_(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError("stream broke")

    configure_logging("test", stream=log_stream)
    scope = {"type": "http", "method": "GET", "path": "/s", "headers": [], "query_string": b""}

    async def receive() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    async def send(_message: Any) -> None:
        return None

    with pytest.raises(RuntimeError):
        await RequestLogMiddleware(app_)(scope, receive, send)  # type: ignore[arg-type]
    entry = next(e for e in log_lines(log_stream) if e["event"] == "http_request")
    assert entry["status"] == 200
    assert entry["error"] is True


async def test_operation_ids_are_unique(tmp_path: Path) -> None:
    schema = create_app(make_settings(tmp_path)).openapi()
    ids = [op["operationId"] for item in schema["paths"].values() for op in item.values()]
    assert ids
    assert len(ids) == len(set(ids))


async def test_unknown_v1_path_is_404_without_auth(client: httpx.AsyncClient) -> None:
    assert_problem(await client.get("/v1/unknown"), 404, ErrorCode.NOT_FOUND)


# --- errors -----------------------------------------------------------------------------


async def test_validation_error_does_not_echo_input(client: httpx.AsyncClient) -> None:
    response = await client.post("/v1/_items", headers=auth(), json={"count": "SECRET-VALUE"})
    body = assert_problem(response, 422, ErrorCode.VALIDATION_ERROR)
    assert "SECRET-VALUE" not in response.text
    assert body["errors"][0]["loc"] == ["body", "count"]
    assert set(body["errors"][0]) == {"loc", "msg", "type"}


async def test_auth_runs_before_validation(client: httpx.AsyncClient) -> None:
    response = await client.post("/v1/_items", json={"count": "x"})
    assert_problem(response, 401, ErrorCode.UNAUTHORIZED)


async def test_not_found_and_method_not_allowed(client: httpx.AsyncClient) -> None:
    assert_problem(await client.get("/nope"), 404, ErrorCode.NOT_FOUND)
    response = await client.post("/healthz")
    assert_problem(response, 405, ErrorCode.METHOD_NOT_ALLOWED)


async def test_domain_error_with_code(client: httpx.AsyncClient) -> None:
    body = assert_problem(await client.get("/v1/_domain", headers=auth()), 409, "already_exists")
    assert body["detail"] == "Already there."
    assert body["instance"] == "/v1/_domain"


async def test_unexpected_error_is_generic_and_logged_without_leak(
    client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    response = await client.get("/v1/_boom", headers=auth())
    body = assert_problem(response, 500, ErrorCode.INTERNAL_ERROR)
    assert body["detail"] == "Internal server error."
    assert "hunter2" not in response.text
    assert "Traceback" not in response.text
    assert "RuntimeError" in log_stream.getvalue()  # the traceback is in the logs, not the body


async def test_500_keeps_request_id_log_and_cors(tmp_path: Path, log_stream: io.StringIO) -> None:
    app = create_app(make_settings(tmp_path, cors_origins=[ORIGIN]))
    configure_logging("test", stream=log_stream)
    add_test_routes(app)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)  # app exceptions are fully handled
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            response = await c.get("/v1/_boom", headers={**auth(), "Origin": ORIGIN})
    assert_problem(response, 500, ErrorCode.INTERNAL_ERROR)
    assert response.headers["access-control-allow-origin"] == ORIGIN
    request_id = response.headers["x-request-id"]
    entries = log_lines(log_stream)
    error = next(e for e in entries if e["event"] == "unhandled_exception")
    access = next(e for e in entries if e["event"] == "http_request")
    assert error["request_id"] == access["request_id"] == request_id
    assert access["status"] == 500


async def test_cancelled_request_is_logged_as_499(log_stream: io.StringIO) -> None:
    async def cancelled(scope: Any, receive: Any, send: Any) -> None:
        raise asyncio.CancelledError

    configure_logging("test", stream=log_stream)
    middleware = RequestLogMiddleware(cancelled)
    scope = {"type": "http", "method": "GET", "path": "/x", "headers": [], "query_string": b""}

    async def receive() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    async def send(_message: Any) -> None:
        return None

    with pytest.raises(asyncio.CancelledError):
        await middleware(scope, receive, send)  # type: ignore[arg-type]
    entry = next(e for e in log_lines(log_stream) if e["event"] == "http_request")
    assert entry["status"] == 499


# --- OpenAPI and docs ---------------------------------------------------------------------


async def test_docs_ui_disabled_openapi_enabled(client: httpx.AsyncClient) -> None:
    assert (await client.get("/docs")).status_code == 404
    assert (await client.get("/redoc")).status_code == 404
    assert (await client.get("/openapi.json")).status_code == 200


async def test_openapi_security_and_problem_schema(client: httpx.AsyncClient) -> None:
    schema = (await client.get("/openapi.json")).json()
    scheme = schema["components"]["securitySchemes"]["AdminBearer"]
    assert scheme["type"] == "http"
    assert scheme["scheme"] == "bearer"
    operation = schema["paths"]["/v1/_items"]["post"]
    assert operation["operationId"] == "testCreateItem"
    assert operation["security"] == [{"AdminBearer": []}]
    for status in ("401", "422"):
        content = operation["responses"][status]["content"]
        assert list(content) == ["application/problem+json"]
        assert content["application/problem+json"]["schema"]["$ref"].endswith("/ProblemDetail")
    for path in ("/healthz", "/readyz"):
        get = schema["paths"][path]["get"]
        assert get["operationId"] and get["summary"] and get["tags"] == ["health"]
        assert get["security"] == []  # public: explicit, so clients send no Bearer key


def test_operation_id_is_camel_case() -> None:
    async def list_calls() -> None: ...

    assert generate_operation_id(APIRoute("/x", list_calls)) == "listCalls"


# --- CORS -------------------------------------------------------------------------------


async def preflight(app: FastAPI, origin: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        return await c.options(
            "/healthz",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization",
            },
        )


async def test_cors_allows_only_configured_origins(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path, cors_origins=[ORIGIN]))
    allowed = await preflight(app, ORIGIN)
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == ORIGIN
    denied = await preflight(app, "https://evil.example.com")
    assert denied.status_code == 400
    assert "access-control-allow-origin" not in denied.headers


async def test_cors_exposes_retry_after_to_a_cross_origin_join_page(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path, cors_origins=[ORIGIN]))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        response = await c.get("/healthz", headers={"Origin": ORIGIN})
    assert response.headers["access-control-expose-headers"] == "Retry-After"


async def test_no_cors_middleware_when_origins_empty(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        response = await c.get("/healthz", headers={"Origin": ORIGIN})
    assert "access-control-allow-origin" not in response.headers


def test_wildcard_cors_origin_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="CORS_ORIGINS"):
        create_app(make_settings(tmp_path, cors_origins=["*"]))


# --- health -----------------------------------------------------------------------------


@pytest.fixture
def livekit_up(app: FastAPI) -> None:
    async def probe(_url: str) -> None:
        return None

    app.dependency_overrides[get_livekit_probe] = lambda: probe


async def test_healthz_needs_no_auth_and_no_dependencies(tmp_path: Path) -> None:
    # No lifespan: no database, still alive.
    app = create_app(make_settings(tmp_path))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        response = await c.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.usefixtures("livekit_up")
async def test_readyz_ready(client: httpx.AsyncClient) -> None:
    response = await client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": {"database": "ok", "livekit": "ok"}}


@pytest.mark.usefixtures("livekit_up")
async def test_readyz_database_down(app: FastAPI, client: httpx.AsyncClient) -> None:
    class Broken:
        async def execute(self, *_args: Any, **_kwargs: Any) -> None:
            raise ConnectionError("postgresql://user:pw@db/x refused")

    async def broken_session() -> AsyncIterator[AsyncSession]:
        yield Broken()  # type: ignore[misc]

    app.dependency_overrides[get_db_session] = broken_session
    response = await client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "checks": {"database": "fail", "livekit": "ok"},
    }
    assert "pw" not in response.text


async def test_readyz_livekit_down_does_not_leak(app: FastAPI, client: httpx.AsyncClient) -> None:
    async def probe(_url: str) -> None:
        raise httpx.ConnectError("http://key:secret@livekit:7880 refused")

    app.dependency_overrides[get_livekit_probe] = lambda: probe
    response = await client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "ok", "livekit": "fail"}
    assert "secret" not in response.text


async def test_readyz_returns_503_when_database_hangs(
    app: FastAPI, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Hanging:
        async def execute(self, *_args: Any, **_kwargs: Any) -> None:
            await asyncio.sleep(3600)

    async def hanging_session() -> AsyncIterator[AsyncSession]:
        yield Hanging()  # type: ignore[misc]

    monkeypatch.setattr("voicelab.api.health.CHECK_TIMEOUT_S", 0.2)
    app.dependency_overrides[get_db_session] = hanging_session
    app.dependency_overrides[get_livekit_probe] = lambda: _ok_probe
    started = time.perf_counter()
    response = await client.get("/readyz")
    assert time.perf_counter() - started < 3
    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "fail", "livekit": "ok"}


async def _ok_probe(_url: str) -> None:
    return None


async def test_probe_livekit_converts_ws_to_http(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    async def fake_get(self: httpx.AsyncClient, url: str, **_kw: Any) -> httpx.Response:
        seen.append(url)
        return httpx.Response(200)

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    await probe_livekit("ws://livekit:7880")
    await probe_livekit("wss://lk.example.com")
    assert seen == ["http://livekit:7880", "https://lk.example.com"]


# --- logging ----------------------------------------------------------------------------


def log_lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


async def test_request_log_has_no_secret_or_query(
    client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    await client.get("/v1/_ping?token=QUERYSECRET", headers=auth("Bearer-LEAK-ME"))
    await client.get("/v1/_ping", headers=auth())
    output = log_stream.getvalue()
    assert "QUERYSECRET" not in output
    assert "LEAK-ME" not in output
    assert KEY not in output
    entries = [e for e in log_lines(log_stream) if e["event"] == "http_request"]
    assert entries[0]["error"] is False
    assert entries[0]["method"] == "GET"
    assert entries[0]["path"] == "/v1/_ping"
    assert entries[0]["status"] == 401
    assert entries[1]["status"] == 200
    assert entries[0]["request_id"] != entries[1]["request_id"]
    assert entries[0]["timestamp"].endswith("Z")
    assert isinstance(entries[0]["duration_ms"], float)


async def test_request_id_header_matches_log(
    client: httpx.AsyncClient, log_stream: io.StringIO
) -> None:
    response = await client.get("/healthz")
    entry = [e for e in log_lines(log_stream) if e["event"] == "http_request"][-1]
    assert response.headers["x-request-id"] == entry["request_id"]


def test_redaction_of_keys_values_and_nesting() -> None:
    stream = io.StringIO()
    configure_logging("prod", stream=stream)
    bind_call_id("01CALL")
    try:
        log = logging.getLogger("voicelab.test")
        slog = structlog.get_logger("voicelab.test")
        slog.info(
            "turn",
            text="hello this is private speech",
            transcript=["line one"],
            headers={"Authorization": "Bearer abc.def", "x-ok": "visible"},
            note=f"sent {BOT_TOKEN_FIXTURE} and {APP_TOKEN_FIXTURE} and Bearer zzz9",
            url="connect postgresql://dbuser:dbpass@db:5432/x ok",
            api_key="sk-live",
            context="kept",
        )
        log.warning("stdlib line with Bearer stdlibtoken")
    finally:
        structlog.contextvars.clear_contextvars()
    output = stream.getvalue()
    for leaked in (
        "private speech",
        "line one",
        "abc.def",
        BOT_TOKEN_FIXTURE,
        APP_TOKEN_FIXTURE,
        "zzz9",
        "sk-live",
        "stdlibtoken",
        "dbpass",
    ):
        assert leaked not in output
    first = json.loads(output.splitlines()[0])
    assert first["call_id"] == "01CALL"
    assert first["headers"]["x-ok"] == "visible"
    assert first["context"] == "kept"
    assert first["level"] == "info"


def test_exception_traceback_is_redacted() -> None:
    stream = io.StringIO()
    configure_logging("prod", stream=stream)
    try:
        raise RuntimeError("failed with Bearer tracebacksecret")
    except RuntimeError:
        logging.getLogger("voicelab.test").exception("boom")
    assert "tracebacksecret" not in stream.getvalue()
    assert "RuntimeError" in stream.getvalue()


# --- app factory and lifespan -----------------------------------------------------------


async def test_lifespan_migrates_and_seeds_fresh_database(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    db_file = tmp_path / "api.db"
    assert not db_file.exists()
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        assert app.state.session_factory is not None
    con = sqlite3.connect(db_file)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"agent_profile", "provider_config", "call"} <= tables
        assert con.execute("SELECT count(*) FROM agent_profile").fetchone()[0] == 1
        assert con.execute("SELECT count(*) FROM provider_config").fetchone()[0] == 3
    finally:
        con.close()
    # A second start on the same database neither fails nor duplicates the seed.
    async with create_app(settings).router.lifespan_context(app):
        pass
    con = sqlite3.connect(db_file)
    try:
        assert con.execute("SELECT count(*) FROM agent_profile").fetchone()[0] == 1
    finally:
        con.close()


def test_create_app_twice_is_safe(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    first, second = create_app(settings), create_app(settings)
    assert first is not second
    handlers = [h for h in logging.getLogger().handlers if getattr(h, "_voicelab_json_handler", 0)]
    assert len(handlers) == 1
    assert first.state.settings is second.state.settings


def test_invalid_api_port_is_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_PORT", "eighty")
    with pytest.raises(SystemExit, match="API_PORT"):
        run()
