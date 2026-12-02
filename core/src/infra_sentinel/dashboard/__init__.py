"""The web dashboard: static files only (no build step; ADR-0009; ES modules per view since S5, ADR-0013).
All data comes from the authenticated API.

The assets themselves contain no data, so they are served without a token; the page asks for an admin token and
keeps it in the tab's sessionStorage. A strict Content-Security-Policy allows only this origin's own script and styles.
"""

from __future__ import annotations

import importlib.resources

from fastapi import APIRouter
from fastapi.responses import RedirectResponse, Response

from infra_sentinel.api.deps import api_error

router = APIRouter()

_JS = "text/javascript; charset=utf-8"
ASSETS = {
    "index.html": "text/html; charset=utf-8",
    "app.css": "text/css; charset=utf-8",
    "app.js": _JS,
    "ui.js": _JS,
    "icons.js": _JS,
    "view-overview.js": _JS,
    "view-incidents.js": _JS,
    "view-readiness.js": _JS,
    "view-hosts.js": _JS,
    "view-services.js": _JS,
    "view-notifications.js": _JS,
    "view-admin.js": _JS,
    "view-ai.js": _JS,
    "view-insights.js": _JS,
}
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def _asset(name: str) -> Response:
    if name not in ASSETS:
        raise api_error(404, "not_found", "Not Found")
    body = (importlib.resources.files(__name__) / name).read_bytes()
    return Response(body, media_type=ASSETS[name], headers=SECURITY_HEADERS)


@router.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse("/dashboard/", status_code=307)


@router.get("/dashboard", include_in_schema=False)
def dashboard_redirect() -> RedirectResponse:
    return RedirectResponse("/dashboard/", status_code=307)


@router.get("/dashboard/", include_in_schema=False)
def dashboard_index() -> Response:
    return _asset("index.html")


@router.get("/dashboard/{name}", include_in_schema=False)
def dashboard_asset(name: str) -> Response:
    return _asset(name)
