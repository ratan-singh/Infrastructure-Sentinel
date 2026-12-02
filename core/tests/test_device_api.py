"""Device summary for the Mosaico console (ADR-0007): compact, ASCII, under 16 KB, honest about state."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from conftest import bearer
from infra_sentinel.api.device import MAX_DEVICE_RESPONSE_BYTES, AsciiJSONResponse
from infra_sentinel.app import create_app
from infra_sentinel.clock import FixedClock
from infra_sentinel.config import Settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.migrate import Migration, load_migrations

DEVICE = "/api/v1/device/summary"


def test_summary_shape(app_client: TestClient, device_token: str) -> None:
    response = app_client.get(DEVICE, headers=bearer(device_token))
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {
        "v": 1,
        "core_state": "HEALTHY",
        "generated_at": "2026-11-24T10:00:00Z",
        "poll_after_s": 15,
        "stale_after_s": 60,
        "hosts": {"total": 0, "healthy": 0, "degraded": 0, "critical": 0, "offline": 0, "unknown": 0},
        "services": {"total": 0, "healthy": 0, "degraded": 0, "critical": 0, "offline": 0, "unknown": 0},
        "attention": [],
        "incidents": {"active": 0, "critical": 0, "unacknowledged": 0, "list": []},
        "readiness": [],
        "readiness_counts": {"total": 0, "ready": 0, "warnings": 0, "not_ready": 0, "unknown": 0},
    }
    response.content.decode("ascii")  # raises if anything non-ASCII slipped in
    assert len(response.content) < MAX_DEVICE_RESPONSE_BYTES


def test_summary_reports_degraded_core(settings: Settings, db: Database, clock: FixedClock, device_token: str) -> None:
    future = Migration(len(load_migrations()) + 1, "future", "CREATE TABLE future (x INTEGER) STRICT;\n")
    app = create_app(settings, clock=clock, migrations=[*load_migrations(), future], run_scheduler=False)
    with TestClient(app) as client:
        assert client.get(DEVICE, headers=bearer(device_token)).json()["core_state"] == "DEGRADED"


def test_summary_uses_configured_timings(
    tmp_path: object, db: Database, clock: FixedClock, settings: Settings, device_token: str
) -> None:
    tuned = settings.model_copy(update={"device_poll_after_s": 10, "device_stale_after_s": 45})
    with TestClient(create_app(tuned, clock=clock, run_scheduler=False)) as client:
        body = client.get(DEVICE, headers=bearer(device_token)).json()
    assert (body["poll_after_s"], body["stale_after_s"]) == (10, 45)


def test_non_ascii_is_escaped() -> None:
    assert AsciiJSONResponse({"x": "café"}).body == b'{"x":"caf\\u00e9"}'


def test_oversized_device_response_is_refused() -> None:
    with pytest.raises(ValueError, match="the board reads at most"):
        AsciiJSONResponse({"x": "a" * MAX_DEVICE_RESPONSE_BYTES})
