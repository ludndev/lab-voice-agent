"""OpenAPI document (T-023): validity, conventions, freshness and the Scalar page."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import re
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from openapi_spec_validator import validate

from voicelab.api.docs import SCALAR_JS_URL, SCALAR_SRI
from voicelab.api.main import API_VERSION, create_app
from voicelab.core.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "export_openapi.py"
COMMITTED = REPO_ROOT / "openapi.json"
HTTP_METHODS = {"get", "put", "post", "delete", "patch", "options", "head", "trace"}
# Public operations under /v1 (one-time join key in the body instead of the bearer token).
PUBLIC_V1 = {("post", "/v1/calls/{call_id}/join")}
CAMEL_CASE = re.compile(r"^[a-z][a-zA-Z0-9]*$")


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("export_openapi", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


export = load_script()


def operations(schema: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (method, path, operation)
        for path, item in schema["paths"].items()
        for method, operation in item.items()
        if method in HTTP_METHODS
    ]


@pytest.fixture(scope="module")
def schema() -> dict[str, Any]:
    return export.build_schema()


@pytest.fixture
async def client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'doc.db'}",
        admin_api_key="k" * 40,
    )
    app: FastAPI = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


# --- the document -----------------------------------------------------------------------


def test_document_is_valid_openapi(schema: dict[str, Any]) -> None:
    assert schema["openapi"].startswith("3.1")
    validate(schema)


def test_version_comes_from_package_metadata(schema: dict[str, Any]) -> None:
    assert importlib.metadata.version("voicelab") == API_VERSION
    assert schema["info"]["version"] == API_VERSION


def test_operation_ids_are_unique_camel_case(schema: dict[str, Any]) -> None:
    ids = [operation["operationId"] for _, _, operation in operations(schema)]
    assert ids
    assert len(ids) == len(set(ids))
    assert all(CAMEL_CASE.match(operation_id) for operation_id in ids), ids


def test_every_operation_has_summary_and_tag(schema: dict[str, Any]) -> None:
    for method, path, operation in operations(schema):
        assert operation.get("summary"), f"{method} {path}: no summary"
        assert operation.get("tags"), f"{method} {path}: no tag"


def test_v1_operations_declare_bearer_and_problem_responses(schema: dict[str, Any]) -> None:
    scheme = schema["components"]["securitySchemes"]["AdminBearer"]
    assert scheme == {
        "type": "http",
        "scheme": "bearer",
        "description": scheme["description"],
    }
    v1 = [(m, p, o) for m, p, o in operations(schema) if p.startswith("/v1/")]
    assert v1
    for method, path, operation in v1:
        if (method, path) in PUBLIC_V1:
            assert operation["security"] == []
            continue
        assert {"AdminBearer": []} in operation["security"], f"{method} {path}"
        for status in ("401", "422"):
            content = operation["responses"][status]["content"]
            assert list(content) == ["application/problem+json"], f"{method} {path} {status}"
            assert content["application/problem+json"]["schema"]["$ref"].endswith("/ProblemDetail")


def test_public_operations_declare_empty_security(schema: dict[str, Any]) -> None:
    # Explicit `security: []` (not a missing key): honoured by generated clients and the
    # document. Scalar with `preferredSecurityScheme` still sends the key there (same origin).
    public = {p for _, p, o in operations(schema) if o.get("security") == []}
    assert public == {"/healthz", "/readyz", "/v1/calls/{call_id}/join", "/webhooks/livekit"}
    assert all("security" in o for _, _, o in operations(schema))


def test_scalar_and_openapi_routes_are_not_documented(schema: dict[str, Any]) -> None:
    assert "/scalar" not in schema["paths"]
    assert "/openapi.json" not in schema["paths"]
    assert "/docs" not in schema["paths"]


# --- freshness and the export script ----------------------------------------------------


async def test_served_document_equals_committed_file(client: httpx.AsyncClient) -> None:
    response = await client.get("/openapi.json")
    assert response.status_code == 200
    assert json.loads(COMMITTED.read_text(encoding="utf-8")) == response.json()


def test_committed_file_is_exactly_what_the_script_writes() -> None:
    assert COMMITTED.read_text(encoding="utf-8") == export.render(export.build_schema())


def test_export_is_byte_identical_across_runs(tmp_path: Path) -> None:
    first, second = tmp_path / "a.json", tmp_path / "b.json"
    assert export.main(["--output", str(first)]) == 0
    assert export.main(["--output", str(second)]) == 0
    assert first.read_bytes() == second.read_bytes() == COMMITTED.read_bytes()


def test_export_format_is_deterministic(schema: dict[str, Any]) -> None:
    text = export.render(schema)
    assert text.endswith("}\n")
    assert not text.endswith("\n\n")
    assert json.dumps(json.loads(text), indent=2, sort_keys=True, ensure_ascii=False) + "\n" == text
    assert str(REPO_ROOT) not in text
    assert "\r" not in text


def test_check_passes_on_fresh_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fresh = tmp_path / "openapi.json"
    fresh.write_bytes(COMMITTED.read_bytes())
    assert export.main(["--check", "--output", str(fresh)]) == 0
    assert "up to date" in capsys.readouterr().out


def test_check_fails_on_mutated_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    stale = tmp_path / "openapi.json"
    stale.write_text(COMMITTED.read_text(encoding="utf-8").replace("getStatus", "getStatusX"))
    assert export.main(["--check", "--output", str(stale)]) == 1
    err = capsys.readouterr().err
    assert "stale" in err
    assert "make openapi" in err
    assert "-" in err and "+" in err
    assert "getStatusX" in err and "getStatus" in err


def test_check_fails_on_missing_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert export.main(["--check", "--output", str(tmp_path / "nope.json")]) == 1
    assert "missing" in capsys.readouterr().err


BLOCKED_RUN = """
import runpy, socket, sqlite3, sys
def _deny(*a, **k):
    raise RuntimeError("network or database access during OpenAPI export")
socket.socket.connect = _deny
socket.create_connection = _deny
socket.getaddrinfo = _deny
sqlite3.connect = _deny
sys.argv = [sys.argv[1], "--check"]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def test_export_needs_no_env_network_or_database(tmp_path: Path) -> None:
    # Empty environment (no ADMIN_API_KEY, DATABASE_URL, .env), foreign cwd, sockets and
    # sqlite blocked: the script must still pass `--check` and create no file.
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", BLOCKED_RUN, str(SCRIPT)],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "up to date" in result.stdout
    assert list(tmp_path.iterdir()) == []


# --- Scalar -----------------------------------------------------------------------------


async def test_scalar_page_is_public_and_pinned(client: httpx.AsyncClient) -> None:
    response = await client.get("/scalar")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    html = response.text
    assert '"/openapi.json"' in html
    assert f'src="{SCALAR_JS_URL}"' in html
    assert f'integrity="{SCALAR_SRI}"' in html
    assert 'crossorigin="anonymous"' in html
    assert "@scalar/api-reference@" in html
    assert "api-reference/dist" not in html.replace(SCALAR_JS_URL, "")
    assert re.search(r"@scalar/api-reference@\d+\.\d+\.\d+/", SCALAR_JS_URL)
    assert '"preferredSecurityScheme": "AdminBearer"' in html
    assert "fastapi.tiangolo.com" not in html
    assert '"withDefaultFonts": false' in html
    assert '"showDeveloperTools": "never"' in html
    assert '"agent": {"disabled": true}' in html
    assert '"telemetry": false' in html
    # The only external host the page names is the pinned script CDN.
    assert set(re.findall(r"https?://([^/\"'\s<>]+)", html)) <= {
        "cdn.jsdelivr.net",
        "www.w3.org",
    }


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/docs/oauth2-redirect"])
async def test_default_docs_uis_are_disabled(client: httpx.AsyncClient, path: str) -> None:
    assert (await client.get(path)).status_code == 404
