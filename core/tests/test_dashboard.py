"""The web dashboard's static guarantees (ADR-0009, ADR-0013): strict headers on every asset, data inserted only as
text, the page and scripts agree, every API path the dashboard calls exists, and every module import resolves.
Behaviour in a real browser is covered by scripts/ui_smoke.sh (headless Chrome)."""

from __future__ import annotations

import re
from importlib.resources import files

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from infra_sentinel.dashboard import ASSETS

ROOT = files("infra_sentinel.dashboard")
SCRIPTS = {name: (ROOT / name).read_text() for name in ASSETS if name.endswith(".js")}
PAGE = (ROOT / "index.html").read_text()


@pytest.mark.parametrize("name", sorted(ASSETS))
def test_every_asset_is_served_with_a_strict_policy(app_client: TestClient, name: str) -> None:
    response = app_client.get(f"/dashboard/{name}")
    assert response.status_code == 200 and response.headers["content-type"] == ASSETS[name]
    csp = response.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp and "unsafe-eval" not in csp
    assert "frame-ancestors 'none'" in csp and response.headers["x-content-type-options"] == "nosniff"


def test_only_known_assets(app_client: TestClient) -> None:
    for path in ("/dashboard/secrets.txt", "/dashboard/__init__.py", "/dashboard/..%2Fconfig.py", "/dashboard/.env"):
        assert app_client.get(path).status_code == 404, path
    assert app_client.get("/", follow_redirects=False).headers["location"] == "/dashboard/"
    assert app_client.get("/dashboard/").headers["content-type"].startswith("text/html")


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_data_is_inserted_only_as_text(name: str) -> None:
    script = SCRIPTS[name]
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function",
                 "setTimeout(\"", "javascript:"):  # fmt: skip
        assert sink not in script, f"{name} uses {sink}"


def test_page_ids_used_by_scripts_exist() -> None:
    ids = {i for script in SCRIPTS.values() for i in re.findall(r'\$\("([a-z-]+)"\)', script)}
    assert len(ids) >= 10
    assert {i for i in ids if f'id="{i}"' not in PAGE} == set()


def test_page_loads_only_served_assets() -> None:
    referenced = set(re.findall(r"/dashboard/([\w.-]+)", PAGE))
    assert referenced and referenced <= set(ASSETS)


def test_module_imports_resolve() -> None:
    exports = {
        name: set(re.findall(r"^export (?:async )?(?:function|const|let|class) ([\w$]+)", script, re.M))
        for name, script in SCRIPTS.items()
    }
    for name, script in SCRIPTS.items():
        for names, module in re.findall(r'import \{([^}]*)\} from "\./([\w.-]+)"', script, re.S):
            assert module in SCRIPTS, f"{name} imports {module}, which is not served"
            wanted = {n.strip() for n in names.split(",") if n.strip()}
            assert wanted <= exports[module], f"{name}: {sorted(wanted - exports[module])} not exported by {module}"
        for module in re.findall(r'import \* as \w+ from "\./([\w.-]+)"', script):
            assert module in SCRIPTS and "render" in exports[module], f"{name} imports {module} without render()"


def _paths(routes: list[object]) -> list[str]:
    found: list[str] = []
    for route in routes:
        if isinstance(route, APIRoute):
            found.append(route.path)
        inner = getattr(route, "original_router", None)  # FastAPI wraps included routers
        if inner is not None:
            found += _paths(inner.routes)
    return found


def test_every_api_call_has_a_route(app_client: TestClient) -> None:
    routes = [
        re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", path) + "$")
        for path in _paths(app_client.app.routes)  # type: ignore[attr-defined]
        if path.startswith("/api/v1/")
    ]
    calls = set()
    for script in SCRIPTS.values():
        for raw in re.findall(r'api\([`"](/api/v1/[^`"?]*)', script):
            calls.add(re.sub(r"\$\{[^}]+\}", "x", raw))
    assert len(calls) >= 25
    missing = [c for c in sorted(calls) if not any(r.match(c) for r in routes)]
    assert missing == []
