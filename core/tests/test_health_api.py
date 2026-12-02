"""Liveness, self-status, the S0 route contract and the error envelope."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import infra_sentinel.api.health as health_api
import infra_sentinel.selfhealth as selfhealth
from conftest import T0, bearer
from infra_sentinel import __version__
from infra_sentinel.app import create_app
from infra_sentinel.clock import FixedClock
from infra_sentinel.config import Settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.migrate import Migration, load_migrations
from infra_sentinel.domain.states import HealthState
from infra_sentinel.selfhealth import check_self


def test_health_needs_no_token_and_reveals_nothing_internal(app_client: TestClient) -> None:
    response = app_client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "infra-sentinel", "version": __version__}


def test_self_status_healthy(app_client: TestClient, admin_token: str) -> None:
    body = app_client.get("/api/v1/status/self", headers=bearer(admin_token)).json()
    assert body["state"] == "HEALTHY"
    assert body["checked_at"] == "2026-11-24T10:00:00Z" and body["started_at"] == "2026-11-24T10:00:00Z"
    assert body["components"] == [
        {"name": "core", "state": "HEALTHY", "detail": "process is serving requests"},
        {
            "name": "database",
            "state": "HEALTHY",
            "detail": "reachable; schema up to date",
            "schema_version": len(load_migrations()),
            "latest_schema_version": len(load_migrations()),
            "pending_migrations": [],
        },
    ]


def _client(settings: Settings, clock: FixedClock, migrations: list[Migration]) -> TestClient:
    return TestClient(
        create_app(settings, clock=clock, migrations=migrations, run_scheduler=False), raise_server_exceptions=False
    )


def test_pending_migration_is_degraded(settings: Settings, db: Database, clock: FixedClock, admin_token: str) -> None:
    future = Migration(len(load_migrations()) + 1, "future", "CREATE TABLE future (x INTEGER) STRICT;\n")
    with _client(settings, clock, [*load_migrations(), future]) as client:
        body = client.get("/api/v1/status/self", headers=bearer(admin_token)).json()
    assert body["state"] == "DEGRADED"
    assert body["components"][1]["pending_migrations"] == [future.label]


def test_untrusted_schema_is_critical(settings: Settings, db: Database, clock: FixedClock, admin_token: str) -> None:
    original = load_migrations()[0]
    edited = Migration(1, original.name, original.sql + "\n-- edited\n")
    with _client(settings, clock, [edited]) as client:
        body = client.get("/api/v1/status/self", headers=bearer(admin_token)).json()
    assert body["state"] == "CRITICAL"
    assert "checksum mismatch" in body["components"][1]["detail"]


def test_unreachable_database_is_critical(tmp_path: Path, clock: FixedClock) -> None:
    # Over HTTP this case is a 503 (the token store is unreadable, see test_auth); the self-check itself says CRITICAL.
    report = check_self(Database(tmp_path / "nowhere.sqlite3"), clock, T0, load_migrations())
    assert report.state is HealthState.CRITICAL
    assert report.components[1].detail == "database unreachable (OperationalError)"


def test_failing_database_check_is_unknown_not_healthy(
    app_client: TestClient, admin_token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*args: object) -> None:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(selfhealth, "schema_status", explode)
    body = app_client.get("/api/v1/status/self", headers=bearer(admin_token)).json()
    assert body["state"] == "UNKNOWN"
    assert body["components"][1]["state"] == "UNKNOWN"


def test_failing_self_check_is_unknown_not_healthy(
    app_client: TestClient, admin_token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*args: object) -> None:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(health_api, "check_self", explode)
    body = app_client.get("/api/v1/status/self", headers=bearer(admin_token)).json()
    assert body["state"] == "UNKNOWN"
    assert body["components"] == [
        {"name": "self_check", "state": "UNKNOWN", "detail": "self-check failed (RuntimeError)"}
    ]


def _api_routes(routes: list[object]) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for route in routes:
        if isinstance(route, APIRoute):
            found.update((method, route.path) for method in route.methods)
        inner = getattr(route, "original_router", None)  # FastAPI >= 0.16x wraps included routers
        if inner is not None:
            found |= _api_routes(inner.routes)
    return found


def test_route_contract(app_client: TestClient) -> None:
    routes = _api_routes(app_client.app.routes)  # type: ignore[attr-defined]
    assert routes == {
        ("GET", "/api/v1/health"),
        ("GET", "/api/v1/status/self"),
        ("GET", "/api/v1/device/summary"),
        ("GET", "/api/v1/device/systems"),
        ("GET", "/api/v1/device/systems/{kind}/{item_id}"),
        ("GET", "/api/v1/device/incidents"),
        ("GET", "/api/v1/device/incidents/{incident_id}"),
        ("POST", "/api/v1/device/incidents/{incident_id}/ack"),
        ("GET", "/api/v1/device/readiness"),
        ("POST", "/api/v1/device/readiness/{name}/run"),
        ("GET", "/api/v1/device/voice"),
        ("POST", "/api/v1/device/voice/played"),
        ("POST", "/api/v1/device/voice/test"),
        ("GET", "/api/v1/device/voice/clips/{name}"),
        ("POST", "/api/v1/device/pair-codes"),
        ("GET", "/api/v1/device/pair-codes"),
        ("POST", "/api/v1/device/pair-codes/{code_id}/cancel"),
        ("POST", "/api/v1/device/pair"),
        ("POST", "/api/v1/agent/report"),
        ("GET", "/api/v1/hosts"),
        ("GET", "/api/v1/hosts/{host_id}"),
        ("GET", "/api/v1/hosts/{host_id}/metrics"),
        ("GET", "/api/v1/hosts/{host_id}/events"),
        ("GET", "/api/v1/checks"),
        ("GET", "/api/v1/checks/{check_id}"),
        ("GET", "/api/v1/incidents"),
        ("GET", "/api/v1/incidents/{incident_id}"),
        ("POST", "/api/v1/incidents/{incident_id}/ack"),
        ("GET", "/api/v1/notifications"),
        ("GET", "/api/v1/readiness/profiles"),
        ("GET", "/api/v1/readiness/profiles/{name}"),
        ("PUT", "/api/v1/readiness/profiles/{name}"),
        ("POST", "/api/v1/readiness/profiles/{name}/run"),
        ("GET", "/api/v1/readiness/runs/{run_id}"),
        ("DELETE", "/api/v1/readiness/profiles/{name}"),
        ("POST", "/api/v1/hosts"),
        ("POST", "/api/v1/hosts/{host_id}/rotate-token"),
        ("PATCH", "/api/v1/hosts/{host_id}"),
        ("DELETE", "/api/v1/hosts/{host_id}"),
        ("POST", "/api/v1/checks"),
        ("PATCH", "/api/v1/checks/{check_id}"),
        ("POST", "/api/v1/checks/{check_id}/run"),
        ("DELETE", "/api/v1/checks/{check_id}"),
        ("POST", "/api/v1/notifications/channels"),
        ("PATCH", "/api/v1/notifications/channels/{channel_id}"),
        ("POST", "/api/v1/notifications/channels/{channel_id}/test"),
        ("DELETE", "/api/v1/notifications/channels/{channel_id}"),
        ("GET", "/api/v1/auth/whoami"),
        ("GET", "/api/v1/tokens"),
        ("POST", "/api/v1/tokens"),
        ("POST", "/api/v1/tokens/{token_id}/revoke"),
        ("GET", "/api/v1/admin/settings"),
        ("GET", "/api/v1/admin/storage"),
        ("GET", "/api/v1/admin/audit"),
        ("GET", "/api/v1/admin/backups"),
        ("POST", "/api/v1/admin/backups"),
        ("POST", "/api/v1/admin/backups/{name}/restore"),
        ("GET", "/api/v1/ai/status"),
        ("POST", "/api/v1/ai/incidents/{incident_id}/explain"),
        ("GET", "/api/v1/ai/incidents/{incident_id}"),
        ("POST", "/api/v1/ai/readiness/{name}/explain"),
        ("GET", "/api/v1/ai/readiness/{name}"),
        ("POST", "/api/v1/ai/ask"),
        ("GET", "/api/v1/ai/history"),
        ("GET", "/api/v1/ai/explanations/{explanation_id}"),
        ("GET", "/api/v1/hosts/{host_id}/trends"),
        ("GET", "/api/v1/checks/{check_id}/trends"),
        ("GET", "/api/v1/risks"),
        ("POST", "/api/v1/investigations"),
        ("GET", "/api/v1/investigations"),
        ("GET", "/api/v1/investigations/{investigation_id}"),
        ("GET", "/"),
        ("GET", "/dashboard"),
        ("GET", "/dashboard/"),
        ("GET", "/dashboard/{name}"),
    }


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/api/v1/openapi.json"])
def test_no_unauthenticated_docs(app_client: TestClient, path: str) -> None:
    assert app_client.get(path).status_code == 404


def test_error_envelope(app_client: TestClient) -> None:
    missing = app_client.get("/api/v1/nope")
    assert missing.status_code == 404 and missing.json() == {"error": {"code": "not_found", "message": "Not Found"}}
    wrong_method = app_client.post("/api/v1/health")
    assert wrong_method.status_code == 405 and wrong_method.json()["error"]["code"] == "method_not_allowed"


def test_request_ids(app_client: TestClient) -> None:
    generated = app_client.get("/api/v1/health").headers["x-request-id"]
    assert len(generated) == 16 and all(c in "0123456789abcdef" for c in generated)
    assert app_client.get("/api/v1/health", headers={"X-Request-ID": "abc-123"}).headers["x-request-id"] == "abc-123"
    replaced = app_client.get("/api/v1/health", headers={"X-Request-ID": "not valid!"}).headers["x-request-id"]
    assert replaced != "not valid!" and len(replaced) == 16


# --- F3: an unhandled error's 500 carries the request id (body, header and log) -----------------------------------


def _raise_probe() -> None:
    raise RuntimeError("probe failure")


@pytest.mark.parametrize("incoming", [None, "probe-123"])
def test_internal_error_carries_the_request_id(
    settings: Settings, db: Database, clock: FixedClock, incoming: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(settings, clock=clock, run_scheduler=False)
    app.add_api_route("/api/v1/probe-error", _raise_probe)  # test-only route
    headers = {"X-Request-ID": incoming} if incoming else {}
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/api/v1/probe-error", headers=headers)
    assert response.status_code == 500
    request_id = response.headers["x-request-id"]
    assert request_id and (incoming is None or request_id == incoming)
    assert response.json() == {
        "error": {"code": "internal_error", "message": "internal error", "request_id": request_id}
    }
    assert any(r.getMessage() == "unhandled error" and r.exc_info for r in caplog.records)
