"""`GET /scalar`: Scalar API reference of the OpenAPI document (public, not in the schema).

The page only renders the schema; every call it makes still needs the Bearer key. The Scalar
script is pinned to an exact release with a Subresource Integrity hash (the library default
floats on the latest version). Bump `SCALAR_VERSION` and `SCALAR_SRI` together (docs/api-docs.md).
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from scalar_fastapi import AgentScalarConfig, get_scalar_api_reference

from voicelab.api.auth import bearer_scheme

SCALAR_VERSION = "1.78.1"
SCALAR_JS_URL = f"https://cdn.jsdelivr.net/npm/@scalar/api-reference@{SCALAR_VERSION}/dist/browser/standalone.js"
# sha384 of dist/browser/standalone.js of the npm package (identical on the CDN).
SCALAR_SRI = "sha384-HVpqul+lojb2wwVK554SYr5rD2XqgJZqkYKGl4MyZarBSg+rHR9F0x1LVgzgj7JZ"
# Inline favicon: the library default would load an image from a third-party host.
FAVICON = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg'/%3E"

router = APIRouter()


@router.get("/scalar", include_in_schema=False)
async def scalar(request: Request) -> HTMLResponse:
    app = request.app
    page = get_scalar_api_reference(
        openapi_url=app.openapi_url,
        title=app.title,
        scalar_js_url=SCALAR_JS_URL,
        scalar_favicon_url=FAVICON,
        # Preselect the Bearer scheme declared by `bearer_scheme` in the OpenAPI document.
        authentication={"preferredSecurityScheme": bearer_scheme.scheme_name},
        telemetry=False,
        # No third-party traffic: no Scalar fonts (system fonts instead), no AI agent, no
        # developer tools bar (both may talk to Scalar servers on localhost when used).
        # scalar-fastapi 1.12.0 documents with_default_fonts as deprecated/no effect, but Scalar
        # 1.78.1 still honours it and a test asserts it: re-check when bumping SCALAR_VERSION.
        with_default_fonts=False,
        agent=AgentScalarConfig(disabled=True),
        show_developer_tools="never",
    )
    html = bytes(page.body).decode()
    tag = f'<script src="{SCALAR_JS_URL}"></script>'
    if tag not in html:  # the library changed its markup: fail loudly, never ship an unpinned page
        raise RuntimeError("Scalar page markup changed: cannot add the integrity attribute")
    pinned = f'<script src="{SCALAR_JS_URL}" integrity="{SCALAR_SRI}" crossorigin="anonymous">'
    return HTMLResponse(html.replace(tag, pinned + "</script>"))
