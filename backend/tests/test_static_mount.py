"""Admin static export mount (T-035): routing order, files, caching, safety."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from voicelab.api.main import create_app
from voicelab.api.static import DEFAULT_DIST_DIR, mount_static, resolve_dist_dir
from voicelab.core.config import Settings

KEY = "k" * 40


def make_dist(root: Path) -> Path:
    dist = root / "out"
    (dist / "admin").mkdir(parents=True)
    (dist / "join").mkdir()
    (dist / "empty").mkdir()
    (dist / "_next" / "static" / "chunks").mkdir(parents=True)
    (dist / "index.html").write_text("<html>root</html>")
    (dist / "admin" / "index.html").write_text("<html>admin</html>")
    (dist / "join" / "index.html").write_text("<html>join</html>")
    (dist / "404.html").write_text("<html>missing</html>")
    (dist / "config.json").write_text('{"apiBaseUrl": ""}')
    (dist / "_next" / "static" / "chunks" / "app.js").write_text("console.log(1)")
    (root / "secret.txt").write_text("outside the dist directory")
    return dist


def make_settings(tmp_path: Path, dist: Path | None) -> Settings:
    return Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'api.db'}",
        admin_api_key=KEY,
        admin_dist_dir=str(dist) if dist else str(tmp_path / "nowhere"),
    )


def client_for(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    return create_app(make_settings(tmp_path, make_dist(tmp_path)))


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with client_for(app) as c:
        yield c


async def test_pages_serve_index_html(client: httpx.AsyncClient) -> None:
    for path, body in [("/", "root"), ("/admin/", "admin"), ("/join/", "join")]:
        response = await client.get(path)
        assert response.status_code == 200, path
        assert body in response.text
        assert response.headers["content-type"].startswith("text/html")


async def test_missing_trailing_slash_redirects(client: httpx.AsyncClient) -> None:
    response = await client.get("/admin")
    assert response.status_code in (301, 307)
    assert response.headers["location"].endswith("/admin/")


async def test_api_routes_are_not_shadowed(client: httpx.AsyncClient) -> None:
    schema = await client.get("/openapi.json")
    assert schema.status_code == 200
    assert schema.json()["openapi"].startswith("3.")
    scalar = await client.get("/scalar")
    assert scalar.status_code == 200
    assert "scalar" in scalar.text.lower()
    health = await client.get("/healthz")
    assert health.status_code == 200
    assert "root" not in health.text
    unauthorized = await client.get("/v1/status")
    assert unauthorized.status_code == 401
    assert unauthorized.headers["content-type"].startswith("application/problem+json")


async def test_openapi_has_no_static_paths(client: httpx.AsyncClient) -> None:
    paths = (await client.get("/openapi.json")).json()["paths"]
    assert "/" not in paths
    assert not any(p.startswith(("/admin", "/join", "/_next")) for p in paths)


async def test_unknown_path_is_404_with_the_export_page(client: httpx.AsyncClient) -> None:
    response = await client.get("/does/not/exist")
    assert response.status_code == 404
    assert "missing" in response.text  # out/404.html


async def test_unknown_api_path_is_problem_json_not_html(client: httpx.AsyncClient) -> None:
    for path in ["/v1/nope", "/v1/nope/deeper", "/v1"]:
        response = await client.get(path)
        assert response.status_code == 404, path
        assert response.headers["content-type"].startswith("application/problem+json")
        assert "missing" not in response.text


async def test_unknown_path_without_404_page_is_problem_json(tmp_path: Path) -> None:
    dist = make_dist(tmp_path)
    (dist / "404.html").unlink()
    async with client_for(create_app(make_settings(tmp_path, dist))) as c:
        response = await c.get("/does/not/exist")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["code"] == "not_found"


async def test_path_traversal_is_blocked(client: httpx.AsyncClient) -> None:
    paths = ["/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt", "/admin/../../secret.txt"]
    for path in paths:
        response = await client.get(path)
        assert "outside the dist directory" not in response.text, path


async def test_no_directory_listing(client: httpx.AsyncClient) -> None:
    for path in ["/empty/", "/_next/static/"]:
        response = await client.get(path)
        assert response.status_code == 404, path
        assert "Index of" not in response.text


async def test_head_works(client: httpx.AsyncClient) -> None:
    response = await client.head("/admin/")
    assert response.status_code == 200
    assert response.content == b""
    assert int(response.headers["content-length"]) > 0


async def test_post_to_static_is_rejected(client: httpx.AsyncClient) -> None:
    response = await client.post("/admin/")
    assert response.status_code == 405


async def test_cache_headers(client: httpx.AsyncClient) -> None:
    html = await client.get("/admin/")
    assert html.headers["cache-control"] == "no-cache"
    config = await client.get("/config.json")
    assert config.json() == {"apiBaseUrl": ""}
    assert config.headers["cache-control"] == "no-cache"
    asset = await client.get("/_next/static/chunks/app.js")
    assert asset.status_code == 200
    assert asset.headers["cache-control"] == "public, max-age=31536000, immutable"


async def test_static_responses_never_send_the_referrer(client: httpx.AsyncClient) -> None:
    # The join link holds a one-shot key in its query: sub-requests must not carry it on.
    for path in ("/admin/", "/config.json", "/_next/static/chunks/app.js", "/no-such-page/"):
        response = await client.get(path)
        assert response.headers["referrer-policy"] == "no-referrer", path


def test_mount_is_the_last_route(app: FastAPI) -> None:
    assert getattr(app.routes[-1], "name", "") == "admin"


def test_missing_dist_dir_skips_the_mount_with_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(make_settings(tmp_path, None))
    assert all(getattr(r, "name", "") != "admin" for r in app.routes)
    warnings = [r for r in caplog.records if "admin_static_missing" in r.getMessage()]
    assert len(warnings) == 1
    assert warnings[0].levelname == "WARNING"


def test_mount_static_returns_flag(tmp_path: Path) -> None:
    assert mount_static(FastAPI(), make_settings(tmp_path, make_dist(tmp_path))) is True
    assert mount_static(FastAPI(), make_settings(tmp_path, None)) is False


def test_dist_dir_resolution(tmp_path: Path) -> None:
    assert resolve_dist_dir(make_settings(tmp_path, tmp_path)) == tmp_path
    default = Settings(_env_file=None, admin_dist_dir="")  # pyright: ignore[reportCallIssue]
    assert resolve_dist_dir(default) == DEFAULT_DIST_DIR
    assert DEFAULT_DIST_DIR.parts[-2:] == ("admin", "out")
