"""S6 console endpoints for the board (device scope): bounded ASCII replies under the board's 16 KB buffer, and the
two quick actions (acknowledge, re-check), audited and rate limited."""

from __future__ import annotations

import datetime as dt
import json

from fastapi.testclient import TestClient

from conftest import bearer
from infra_sentinel.checks import CheckOutcome, normalize_params
from infra_sentinel.clock import FixedClock
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.audit import AuditRepository
from infra_sentinel.db.repositories.checks import CheckRepository
from infra_sentinel.db.repositories.hosts import HostRepository
from infra_sentinel.db.repositories.readiness import ReadinessRepository
from infra_sentinel.domain.incidents import IncidentPolicy
from infra_sentinel.domain.states import CheckState
from infra_sentinel.incidents import evaluate_incidents
from infra_sentinel.readiness import parse_profile

PATHS = ["/api/v1/device/systems", "/api/v1/device/incidents", "/api/v1/device/readiness"]


def failing_checks(db: Database, clock: FixedClock, n: int, observed: str = "no response") -> list[str]:
    ids = []
    with db.connect() as conn:
        repo = CheckRepository(conn, clock)
        for i in range(n):
            c = repo.create(
                name=f"svc-{i:02d}",
                kind="http",
                target=f"http://127.0.0.1:{1000 + i}/",
                params=normalize_params("http", {}),
                interval_s=60,
                timeout_s=5,
                host_id=None,
                actor="t",
            )
            repo.record(c, CheckOutcome(CheckState.FAIL, observed, "HTTP 200 " + "x" * 200), clock.now())
            ids.append(c.id)
    for _ in range(2):
        evaluate_incidents(db, clock, IncidentPolicy(critical_after=dt.timedelta(0)))
        clock.advance(dt.timedelta(seconds=10))
    return ids


def test_device_endpoints_need_a_device_or_admin_token(
    app_client: TestClient, admin_token: str, device_token: str
) -> None:
    for path in PATHS:  # admin may call everything (scope_allows); no token, never
        assert app_client.get(path).status_code == 401
        assert app_client.get(path, headers=bearer(admin_token)).status_code == 200
        assert app_client.get(path, headers=bearer(device_token)).status_code == 200


def test_replies_are_ascii_and_fit_the_board(
    app_client: TestClient, db: Database, clock: FixedClock, device_token: str
) -> None:
    ids = failing_checks(db, clock, 60, observed="réponse — timeout \U0001f525")
    with db.connect() as conn:
        HostRepository(conn, clock).create("pi", "", "t")
        ReadinessRepository(conn, clock).save_profile(
            parse_profile(
                {
                    "name": "big",
                    "title": "Big",
                    "requirements": [
                        {"name": f"r{i}", "check": f"svc-{i:02d}", "remediation": "fix " * 60} for i in range(40)
                    ],
                }
            ),
            "t",
        )
    h = bearer(device_token)
    for path in [*PATHS, f"/api/v1/device/systems/service/{ids[0]}", "/api/v1/device/systems/host/x"]:
        response = app_client.get(path, headers=h)
        if path.endswith("/x"):
            assert response.status_code == 404
            continue
        assert response.status_code == 200, path
        assert len(response.content) <= 16384 and response.content.isascii(), path
        assert "\\u" not in response.text, f"{path}: escaped non-ASCII reached the board"
    systems = app_client.get("/api/v1/device/systems", headers=h).json()
    assert systems["total"] == 61 and len(systems["items"]) == 30
    first = systems["items"][0]
    assert first["state"] == "CRITICAL" and first["line"].startswith("r?ponse ? timeout ?")
    incidents = app_client.get("/api/v1/device/incidents", headers=h).json()
    assert incidents["active"] == 15 and all(i["severity"] == "CRITICAL" for i in incidents["items"])
    detail = app_client.get(f"/api/v1/device/systems/service/{ids[0]}", headers=h).json()
    assert detail["lines"][0].startswith("State: CRITICAL") and "Passed 0 of the last 1 runs" in detail["lines"]
    assert app_client.get("/api/v1/device/systems/printer/1", headers=h).status_code == 404


def test_acknowledge_from_the_board(app_client: TestClient, db: Database, clock: FixedClock, device_token: str) -> None:
    failing_checks(db, clock, 1)
    h = bearer(device_token)
    [item] = app_client.get("/api/v1/device/incidents", headers=h).json()["items"]
    detail = app_client.get(f"/api/v1/device/incidents/{item['id']}", headers=h).json()
    assert detail["can_ack"] is True and "Not acknowledged" in detail["lines"]
    acked = app_client.post(f"/api/v1/device/incidents/{item['id']}/ack", headers=h).json()
    assert acked["changed"] is True and acked["can_ack"] is False
    assert any(line.startswith("Acknowledged 0 s ago by device:test") for line in acked["lines"])
    again = app_client.post(f"/api/v1/device/incidents/{item['id']}/ack", headers=h).json()
    assert again["changed"] is False
    assert app_client.post("/api/v1/device/incidents/inc_00000000/ack", headers=h).status_code == 404
    with db.connect() as conn:
        events = [(e.event, e.actor) for e in AuditRepository(conn, clock).list_events()]
    assert ("incident.acknowledged", "device:test") in events


def test_board_actions_are_rate_limited(
    app_client: TestClient, db: Database, clock: FixedClock, device_token: str
) -> None:
    failing_checks(db, clock, 1)
    h = bearer(device_token)
    [item] = app_client.get("/api/v1/device/incidents", headers=h).json()["items"]
    codes = [app_client.post(f"/api/v1/device/incidents/{item['id']}/ack", headers=h).status_code for _ in range(8)]
    assert codes[:6] == [200] * 6 and codes[6:] == [429, 429]


def test_recheck_from_the_board(app_client: TestClient, db: Database, clock: FixedClock, device_token: str) -> None:
    with db.connect() as conn:
        ReadinessRepository(conn, clock).save_profile(
            parse_profile(
                {
                    "name": "lab",
                    "title": "Lab",
                    "requirements": [{"name": "pi", "host": "nope", "remediation": "enroll it"}],
                }
            ),
            "t",
        )
    h = bearer(device_token)
    result = app_client.post("/api/v1/device/readiness/lab/run", headers=h).json()
    [item] = result["items"]
    assert item["verdict"] == "UNKNOWN" and item["lines"][0]["state"] == "UNKNOWN"
    assert item["lines"][0]["fix"] == "enroll it"
    assert app_client.post("/api/v1/device/readiness/nope/run", headers=h).status_code == 404
    listing = app_client.get("/api/v1/device/readiness", headers=h).json()
    assert [i["name"] for i in listing["items"]] == ["lab"]
    assert json.dumps(listing).isascii()
