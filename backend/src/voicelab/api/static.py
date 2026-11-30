"""Static admin export (T-035): serves `admin/out` from the API origin.

The export is plain HTML/JS/CSS (Next.js `output: 'export'`, `trailingSlash: true`), so the
API container serves it with `StaticFiles(html=True)` mounted on `/`. That mount catches every
path: `main.create_app` registers it last, after all routers, so `/v1`, `/openapi.json`,
`/scalar`, `/healthz` and `/readyz` are never shadowed. Mounts are not part of the OpenAPI
document.
"""

from __future__ import annotations

from pathlib import Path

import structlog
from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from voicelab.core.config import Settings

log = structlog.get_logger("voicelab.api")

# backend/src/voicelab/api/static.py -> repository root
REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_DIST_DIR = REPO_ROOT / "admin" / "out"

IMMUTABLE_CACHE = "public, max-age=31536000, immutable"
REVALIDATE_CACHE = "no-cache"
REFERRER_POLICY = "no-referrer"
HASHED_PREFIX = "_next/static/"
API_PREFIX = "v1"  # an unknown /v1/... path is an API 404 (problem+json), never an HTML page


class AdminStaticFiles(StaticFiles):
    """`StaticFiles(html=True)` plus cache headers.

    Every response carries `Referrer-Policy: no-referrer`.

    Next.js fingerprints everything under `_next/static/`, so it is cached for a year. Every
    other file (HTML pages, `config.json`, favicon) is always revalidated: the HTML references
    the current hashed assets and `config.json` is edited without a rebuild.
    """

    async def get_response(self, path: str, scope: Scope) -> Response:
        clean = path.lstrip("/")
        if clean == API_PREFIX or clean.startswith(API_PREFIX + "/"):
            raise HTTPException(status_code=404)
        response = await super().get_response(path, scope)
        # The join link carries a one-shot key in its query string: the page, and the CSS and
        # scripts it loads, must never send it on in a Referer header (a <meta> tag placed after
        # the first stylesheet/script tags would be too late).
        response.headers["Referrer-Policy"] = REFERRER_POLICY
        if response.status_code == 200:
            immutable = clean.startswith(HASHED_PREFIX)
            response.headers["Cache-Control"] = IMMUTABLE_CACHE if immutable else REVALIDATE_CACHE
        return response


def resolve_dist_dir(settings: Settings) -> Path:
    configured = settings.admin_dist_dir.strip()
    return Path(configured).expanduser() if configured else DEFAULT_DIST_DIR


def mount_static(app: FastAPI, settings: Settings | None = None) -> bool:
    """Mount the admin export on `/`. Call it after every router. Returns True when mounted.

    Does nothing (one warning, no path of a secret involved) when the directory is missing, so
    the API still starts without the admin build (development, backend-only tests).
    """
    active: Settings = settings or app.state.settings
    dist_dir = resolve_dist_dir(active)
    if not (dist_dir / "index.html").is_file():
        log.warning("admin_static_missing", dist_dir=str(dist_dir), hint="run `make build-admin`")
        return False
    app.mount("/", AdminStaticFiles(directory=dist_dir, html=True), name="admin")
    log.info("admin_static_mounted", dist_dir=str(dist_dir))
    return True
