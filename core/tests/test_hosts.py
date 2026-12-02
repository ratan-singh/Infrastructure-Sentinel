"""S1 host monitoring: state rules, agent ingestion, offline/recovery detection, retention, the hosts API, the device
summary, the monitoring scheduler's self-health, rate limits, size limits and the dashboard."""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from conftest import T0, bearer
from infra_sentinel.app import MAX_BODY_BYTES, _size_guard, create_app
from infra_sentinel.clock import FixedClock, isoformat_z
from infra_sentinel.config import Settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.hosts import HostError, HostRepository
from infra_sentinel.db.repositories.tokens import TokenRepository
from infra_sentinel.domain.hosts import HostPolicy, Threshold, assess_host
from infra_sentinel.domain.states import HealthState
from infra_sentinel.monitor import Scheduler, evaluate_hosts, host_policy, run_retention
from infra_sentinel.security.tokens import Scope

POLICY = HostPolicy()
S = dt.timedelta(seconds=1)
GOOD = {
    "cpu_used_pct": 12.0,
    "mem_used_pct": 40.0,
    "swap_total_bytes": 1000,
    "swap_used_pct": 5.0,
    "temp_c": 55.0,
    "disks": {"/": {"used_pct": 50.0, "inodes_used_pct": 10.0}},
    "processes": {"dockerd": 1},
    "boot_id": "boot-a",
}


def assess(
    metrics: dict[str, Any] | None = GOOD,
    *,
    seen: dt.timedelta = 10 * S,
    observed: dt.timedelta | None = 10 * S,
    errors: list[dict[str, Any]] | None = None,
) -> Any:
    return assess_host(T0, T0 - seen, None if observed is None else T0 - observed, metrics, errors or [], POLICY)


# --- Rules --------------------------------------------------------------------------------------------------------


class TestAssessHost:
    def test_never_reported_is_unknown(self) -> None:
        a = assess_host(T0, None, None, None, [], POLICY)
        assert a.state is HealthState.UNKNOWN and a.reasons[0].observed == "none received yet"

    def test_offline_boundary(self) -> None:
        assert assess(seen=120 * S).state is HealthState.HEALTHY  # exactly offline_after: still online
        a = assess(seen=121 * S)
        assert a.state is HealthState.OFFLINE
        assert (a.reasons[0].observed, a.reasons[0].expected) == (
            "no report for 121 s",
            "a report at least every 120 s",
        )

    def test_stale_or_missing_metrics_are_unknown_not_healthy(self) -> None:
        assert assess(observed=75 * S).state is HealthState.HEALTHY
        assert assess(observed=76 * S).state is HealthState.UNKNOWN
        assert assess(observed=None).state is HealthState.UNKNOWN
        assert assess(metrics=None).state is HealthState.UNKNOWN
        assert assess(observed=-120 * S).state is HealthState.UNKNOWN  # stamped 2 min in the future

    @pytest.mark.parametrize(
        ("field", "value", "state"),
        [
            ("cpu_used_pct", 84.9, HealthState.HEALTHY),
            ("cpu_used_pct", 85.0, HealthState.DEGRADED),
            ("cpu_used_pct", 95.0, HealthState.CRITICAL),
            ("mem_used_pct", 90.0, HealthState.DEGRADED),
            ("temp_c", 82.0, HealthState.CRITICAL),  # an ARM board (no platform: the ARM limits)
            ("swap_used_pct", 60.0, HealthState.HEALTHY),  # HOST-2: a full-ish swap file alone is no problem
            ("swap_used_pct", 80.0, HealthState.DEGRADED),
            ("swap_used_pct", 99.7, HealthState.DEGRADED),
            ("swap_used_pct", 100.0, HealthState.CRITICAL),  # exhausted
        ],
    )
    def test_thresholds(self, field: str, value: float, state: HealthState) -> None:
        assert assess(GOOD | {field: value}).state is state

    @pytest.mark.parametrize(
        ("arch", "temp", "state"),
        [
            ("aarch64", 82.0, HealthState.CRITICAL),  # a Raspberry Pi throttles at 80-85 C
            ("x86_64", 89.0, HealthState.HEALTHY),  # a PC under test load (seen on a laptop test host)
            ("x86_64", 90.0, HealthState.DEGRADED),
            ("x86_64", 98.0, HealthState.CRITICAL),  # close to Intel's limit
        ],
    )
    def test_temperature_limits_follow_the_platform(self, arch: str, temp: float, state: HealthState) -> None:
        assert assess(GOOD | {"temp_c": temp, "platform": {"arch": arch}}).state is state

    def test_disk_and_inode_thresholds_name_the_mount(self) -> None:
        a = assess(GOOD | {"disks": {"/": {"used_pct": 96.0, "inodes_used_pct": 86.0}}})
        assert a.state is HealthState.CRITICAL
        assert [(r.check, r.level, r.observed, r.expected) for r in a.reasons] == [
            ("disk:/", HealthState.CRITICAL, "96%", "< 95%"),
            ("inodes:/", HealthState.DEGRADED, "86%", "< 85%"),
        ]

    def test_swap_ignored_without_swap(self) -> None:
        assert assess(GOOD | {"swap_total_bytes": 0, "swap_used_pct": 100.0}).state is HealthState.HEALTHY

    def test_missing_process_is_critical_and_errors_degrade(self) -> None:
        assert assess(GOOD | {"processes": {"dockerd": 0}}).state is HealthState.CRITICAL
        a = assess(errors=[{"collector": "disks", "message": "No such file: /data"}])
        assert a.state is HealthState.DEGRADED and a.reasons[0].check == "collector:disks"

    def test_throttling_now_degrades_but_history_does_not(self) -> None:
        assert assess(GOOD | {"throttling": {"under_voltage_now": True}}).state is HealthState.DEGRADED
        assert assess(GOOD | {"throttling": {"under_voltage_since_boot": True}}).state is HealthState.HEALTHY

    def test_absent_metrics_make_no_claim(self) -> None:
        assert assess({"disks": {}}).state is HealthState.HEALTHY

    def test_policy_validation(self) -> None:
        with pytest.raises(ValueError):
            HostPolicy(stale_after=dt.timedelta(seconds=200), offline_after=dt.timedelta(seconds=100))
        assert Threshold(1, 2).crit == 2


# --- Helpers -------------------------------------------------------------------------------------------------------


@pytest.fixture
def enrolled(db: Database, clock: FixedClock) -> tuple[str, str]:
    """A host and its agent token: (host_id, token)."""
    with db.connect() as conn:
        host, token = HostRepository(conn, clock).create("lab-pi-1", "Lab Pi", "test")
    return host.id, token


def report(observed: dt.datetime, metrics: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    body = {
        "protocol": 1,
        "agent_version": "0.1.0",
        "hostname": "lab-pi",
        "seq": 1,
        "sent_at": isoformat_z(observed),
        "dropped": 0,
        "samples": [{"observed_at": isoformat_z(observed), "metrics": metrics or GOOD}],
    }
    return body | extra


def post(client: TestClient, token: str, body: dict[str, Any]) -> Any:
    return client.post("/api/v1/agent/report", json=body, headers=bearer(token))


def host_state(db: Database, clock: FixedClock, host_id: str) -> HealthState:
    with db.connect() as conn:
        host = HostRepository(conn, clock).get(host_id)
    assert host is not None
    return host.state


def events(db: Database, clock: FixedClock, host_id: str) -> list[str]:
    with db.connect() as conn:
        return [e.event for e in reversed(HostRepository(conn, clock).events(host_id))]


# --- Ingestion ------------------------------------------------------------------------------------------------------


def test_only_host_bound_agent_tokens_may_report(
    app_client: TestClient, enrolled: tuple[str, str], admin_token: str, device_token: str
) -> None:
    _, agent_token = enrolled
    assert post(app_client, device_token, report(T0)).status_code == 403
    response = post(app_client, admin_token, report(T0))
    assert response.status_code == 403 and "bound to a host" in response.json()["error"]["message"]
    assert post(app_client, agent_token, report(T0)).json() == {"accepted": 1, "duplicates": 0, "rejected": 0}


def test_agent_tokens_cannot_read_anything(app_client: TestClient, enrolled: tuple[str, str]) -> None:
    _, token = enrolled
    for path in ("/api/v1/hosts", "/api/v1/status/self", "/api/v1/device/summary"):
        assert app_client.get(path, headers=bearer(token)).status_code == 403


@pytest.mark.parametrize(
    "change",
    [
        {"protocol": 2},
        {"surprise": True},
        {"samples": []},
        {"sent_at": "2026-11-24T10:00:00"},
        {"samples": [{"observed_at": "2026-11-24T10:00:00", "metrics": {}}]},
        {"dropped": -1},
        {"samples": [{"observed_at": "2026-11-24T10:00:00Z", "metrics": {}}] * 51},
    ],
)
def test_malformed_reports_are_rejected(
    app_client: TestClient, enrolled: tuple[str, str], change: dict[str, Any]
) -> None:
    response = post(app_client, enrolled[1], report(T0) | change)
    assert response.status_code == 422 and response.json()["error"]["code"] == "invalid_request"


def test_disabled_host_cannot_report(
    app_client: TestClient, enrolled: tuple[str, str], db: Database, clock: FixedClock
) -> None:
    with db.connect() as conn:
        HostRepository(conn, clock).set_enabled("lab-pi-1", False, "test")
    response = post(app_client, enrolled[1], report(T0))
    assert response.status_code == 403 and "disabled" in response.json()["error"]["message"]


def test_oversized_sample_is_rejected_not_stored(app_client: TestClient, enrolled: tuple[str, str]) -> None:
    big = GOOD | {"blob": "x" * 20_000}
    assert post(app_client, enrolled[1], report(T0, big)).json() == {"accepted": 0, "duplicates": 0, "rejected": 1}


def test_lifecycle_events_and_clock_skew(
    app_client: TestClient, enrolled: tuple[str, str], db: Database, clock: FixedClock
) -> None:
    host_id, token = enrolled
    post(app_client, token, report(T0 - 30 * S, GOOD, sent_at=isoformat_z(T0 - 3 * S)))
    clock.advance(30 * S)
    post(app_client, token, report(T0, GOOD | {"boot_id": "boot-b"}, dropped=4))
    assert events(db, clock, host_id) == ["enrolled", "first_report", "rebooted", "samples_dropped"]
    with db.connect() as conn:
        host = HostRepository(conn, clock).get(host_id)
    assert host is not None and host.boot_id == "boot-b" and host.clock_skew_s == 30.0


def test_agent_reports_are_rate_limited(app_client: TestClient, enrolled: tuple[str, str]) -> None:
    codes = [post(app_client, enrolled[1], report(T0 - n * S)).status_code for n in range(31)]
    assert codes[:30] == [200] * 30 and codes[30] == 429


# --- Evaluation: offline, recovery, thresholds -----------------------------------------------------------------------


def test_offline_detection_and_recovery(
    app_client: TestClient, enrolled: tuple[str, str], db: Database, clock: FixedClock, settings: Settings
) -> None:
    host_id, token = enrolled
    policy = host_policy(settings)
    evaluate_hosts(db, clock, policy)
    assert host_state(db, clock, host_id) is HealthState.UNKNOWN  # enrolled, never reported

    post(app_client, token, report(T0))
    assert [(c.from_state, c.to_state) for c in evaluate_hosts(db, clock, policy)] == [
        (HealthState.UNKNOWN, HealthState.HEALTHY)
    ]

    clock.advance(121 * S)  # the agent stopped: no report for longer than offline_after
    evaluate_hosts(db, clock, policy)
    assert host_state(db, clock, host_id) is HealthState.OFFLINE

    post(app_client, token, report(clock.now()))  # it is back
    evaluate_hosts(db, clock, policy)
    assert host_state(db, clock, host_id) is HealthState.HEALTHY
    assert events(db, clock, host_id) == ["enrolled", "first_report", "state_changed", "offline", "recovered"]


def test_backlog_of_old_samples_is_unknown_until_fresh_data_arrives(
    app_client: TestClient, enrolled: tuple[str, str], db: Database, clock: FixedClock, settings: Settings
) -> None:
    host_id, token = enrolled
    post(
        app_client, token, report(T0 - 10 * dt.timedelta(minutes=1))
    )  # a flushed backlog: reported now, observed 10 min ago
    evaluate_hosts(db, clock, host_policy(settings))
    assert host_state(db, clock, host_id) is HealthState.UNKNOWN


def test_threshold_breach_is_explained(
    app_client: TestClient,
    enrolled: tuple[str, str],
    db: Database,
    clock: FixedClock,
    settings: Settings,
    admin_token: str,
) -> None:
    host_id, token = enrolled
    post(app_client, token, report(T0, GOOD | {"mem_used_pct": 96.5}))
    evaluate_hosts(db, clock, host_policy(settings))
    detail = app_client.get(f"/api/v1/hosts/{host_id}", headers=bearer(admin_token)).json()
    assert detail["state"] == "CRITICAL"
    assert detail["reasons"] == [{"check": "memory", "level": "CRITICAL", "observed": "96.5%", "expected": "< 95%"}]


def test_disabled_hosts_are_not_evaluated(
    db: Database, clock: FixedClock, settings: Settings, enrolled: tuple[str, str]
) -> None:
    with db.connect() as conn:
        HostRepository(conn, clock).set_enabled("lab-pi-1", False, "test")
    assert evaluate_hosts(db, clock, host_policy(settings)) == []


# --- Retention -------------------------------------------------------------------------------------------------------


def test_retention_removes_only_old_rows(
    app_client: TestClient, enrolled: tuple[str, str], db: Database, clock: FixedClock, settings: Settings
) -> None:
    host_id, token = enrolled
    post(app_client, token, report(T0))
    clock.advance(dt.timedelta(days=8))
    post(app_client, token, report(clock.now()))
    samples_removed, events_removed = run_retention(db, clock, settings)
    assert (samples_removed, events_removed) == (1, 0)
    with db.connect() as conn:
        assert [s.observed_at for s in HostRepository(conn, clock).samples(host_id, None, 10)] == [
            isoformat_z(clock.now())
        ]


# --- Hosts API and device summary -----------------------------------------------------------------------------------


def test_host_cards_thresholds_and_chart_history(
    app_client: TestClient,
    enrolled: tuple[str, str],
    admin_token: str,
    db: Database,
    clock: FixedClock,
    settings: Settings,
) -> None:
    """What the fleet cards and charts read: the summary, the rule levels to draw, and a trimmed history."""
    host_id, token = enrolled
    rich = GOOD | {
        "cpu_count": 4,
        "mem_total_bytes": 4_000_000_000,
        "mem_available_bytes": 1_000_000_000,
        "load_5m": 0.5,
        "load_15m": 0.4,
        "swap_total_bytes": 0,
        "net": {"rx_bps": 1000.0, "tx_bps": 50.0, "interfaces": {}},
        "platform": {"os": "Ubuntu 24.04.3 LTS", "kernel": "6.8.0"},
        "units": {"docker": "running", "x": "stopped"},
        "containers": {"a": {"state": "running"}, "b": {"state": "exited"}},
        "serial_devices": [{"tty": "ttyUSB0"}],
        "top_processes": [{"name": "dockerd", "count": 1, "rss_bytes": 1}],
    }
    post(app_client, token, report(T0 - 60 * S, GOOD))
    post(app_client, token, report(T0, rich))
    evaluate_hosts(db, clock, host_policy(settings))
    body = app_client.get("/api/v1/hosts", headers=bearer(admin_token)).json()
    assert body["limits"] == {
        "cpu": [85, 95],
        "memory": [85, 95],
        "swap": [80, 100],
        "disk": [85, 95],
        "inodes": [85, 95],
        "temperature": [75, 82],
    }
    m = body["hosts"][0]["metrics"]
    assert m["disk"]["mount"] == "/" and m["mem_total_bytes"] == 4_000_000_000 and m["net_rx_bps"] == 1000.0
    # The card's filesystem: the one a rule complains about, else "/", else the fullest.
    from infra_sentinel.api.hosts import headline_disk

    disks = {"/": {"used_pct": 20.0}, "/boot": {"used_pct": 40.0}, "/data": {"used_pct": 90.0}}
    assert headline_disk(disks, []) == "/"
    assert (
        headline_disk(disks, [{"check": "disk:/data", "level": "DEGRADED"}, {"check": "cpu", "level": "CRITICAL"}])
        == "/data"
    )
    assert (
        headline_disk(
            disks, [{"check": "disk:/data", "level": "DEGRADED"}, {"check": "inodes:/boot", "level": "CRITICAL"}]
        )
        == "/boot"
    )
    assert headline_disk({"/boot": {"used_pct": 40.0}, "/x": {"used_pct": 50.0}}, []) == "/x"
    assert m["containers"] == {"running": 1, "total": 2} and m["units"] == {"running": 1, "total": 2}
    assert m["serial_devices"] == 1 and m["platform"]["os"] == "Ubuntu 24.04.3 LTS" and m["swap_total_bytes"] == 0
    assert "limits" in app_client.get(f"/api/v1/hosts/{host_id}", headers=bearer(admin_token)).json()

    # `since` in any ISO form (the browser sends milliseconds) selects by time; `fields` trims each sample.
    h = bearer(admin_token)
    since = (T0 - 30 * S).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    trimmed = app_client.get(f"/api/v1/hosts/{host_id}/metrics?since={since}&fields=cpu_used_pct,net", headers=h).json()
    assert [(s["observed_at"], sorted(s["metrics"])) for s in trimmed["samples"]] == [
        (isoformat_z(T0), ["cpu_used_pct", "net"])
    ]
    assert len(app_client.get(f"/api/v1/hosts/{host_id}/metrics", headers=h).json()["samples"]) == 2
    assert app_client.get(f"/api/v1/hosts/{host_id}/metrics?since=yesterday", headers=h).status_code == 422
    assert app_client.get(f"/api/v1/hosts/{host_id}/metrics?since=2026-11-24T10:00:00", headers=h).status_code == 422
    assert app_client.get(f"/api/v1/hosts/{host_id}/metrics?fields=a;b", headers=h).status_code == 422


def test_hosts_api(
    app_client: TestClient,
    enrolled: tuple[str, str],
    admin_token: str,
    device_token: str,
    db: Database,
    clock: FixedClock,
    settings: Settings,
) -> None:
    host_id, token = enrolled
    post(app_client, token, report(T0 - 30 * S))
    post(app_client, token, report(T0, GOOD | {"cpu_used_pct": 33.0}))
    evaluate_hosts(db, clock, host_policy(settings))
    listing = app_client.get("/api/v1/hosts", headers=bearer(admin_token)).json()["hosts"]
    assert [
        (h["name"], h["state"], h["metrics"]["cpu_used_pct"], h["metrics"]["disk_used_pct_max"]) for h in listing
    ] == [("lab-pi-1", "HEALTHY", 33.0, 50.0)]
    history = app_client.get(f"/api/v1/hosts/{host_id}/metrics?limit=1", headers=bearer(admin_token)).json()
    assert [s["observed_at"] for s in history["samples"]] == [isoformat_z(T0)]
    evs = app_client.get(f"/api/v1/hosts/{host_id}/events", headers=bearer(admin_token)).json()["events"]
    assert [e["event"] for e in evs] == ["state_changed", "first_report", "enrolled"]
    assert app_client.get("/api/v1/hosts/host_00000000", headers=bearer(admin_token)).status_code == 404
    assert app_client.get("/api/v1/hosts", headers=bearer(device_token)).status_code == 403


def test_device_summary_counts_and_attention(
    app_client: TestClient, db: Database, clock: FixedClock, settings: Settings, device_token: str
) -> None:
    with db.connect() as conn:
        repo = HostRepository(conn, clock)
        tokens = {name: repo.create(name, "", "test")[1] for name in ("alpha", "bravo", "charlie", "delta")}
    post(app_client, tokens["alpha"], report(T0))
    post(app_client, tokens["bravo"], report(T0, GOOD | {"disks": {"/": {"used_pct": 99.0}}}))
    post(app_client, tokens["charlie"], report(T0, GOOD | {"cpu_used_pct": 90.0}))
    evaluate_hosts(db, clock, host_policy(settings))  # delta never reported: UNKNOWN
    body = app_client.get("/api/v1/device/summary", headers=bearer(device_token)).json()
    assert body["hosts"] == {"total": 4, "healthy": 1, "degraded": 1, "critical": 1, "offline": 0, "unknown": 1}
    assert body["attention"] == [
        {"name": "bravo", "state": "CRITICAL"},
        {"name": "charlie", "state": "DEGRADED"},
        {"name": "delta", "state": "UNKNOWN"},
    ]


# --- Scheduler and self-health --------------------------------------------------------------------------------------


def test_scheduler_self_health(settings: Settings, db: Database, clock: FixedClock, admin_token: str) -> None:
    app = create_app(settings, clock=clock, run_scheduler=False)
    scheduler = Scheduler(db, clock, settings)
    app.state.runtime = app.state.runtime.__class__(**{**app.state.runtime.__dict__, "scheduler": scheduler})
    with TestClient(app) as client:

        def scheduler_component() -> dict[str, Any]:
            body = client.get("/api/v1/status/self", headers=bearer(admin_token)).json()
            return next(c for c in body["components"] if c["name"] == "scheduler") | {"overall": body["state"]}

        assert (scheduler_component()["state"], scheduler_component()["overall"]) == ("UNKNOWN", "UNKNOWN")
        scheduler.tick()
        assert scheduler_component()["state"] == "HEALTHY" and scheduler.status.runs == 1
        clock.advance(31 * S)  # more than 3 intervals of 10 s without a run
        component = scheduler_component()
        assert (component["state"], component["overall"]) == ("CRITICAL", "CRITICAL")
        assert component["detail"] == "monitoring stalled: last run 31 s ago"
        db.path.rename(db.path.with_suffix(".moved"))  # make the next run fail
        scheduler.tick()
        db.path.with_suffix(".moved").rename(db.path)
        assert scheduler.status.last_error == "OperationalError" and scheduler_component()["state"] == "DEGRADED"


def test_live_scheduler_runs_and_stops_with_the_app(settings: Settings, db: Database) -> None:
    app = create_app(settings)  # real clock, live loop
    with TestClient(app):
        scheduler = app.state.runtime.scheduler
        for _ in range(100):
            if scheduler.status.runs:
                break
            asyncio.run(asyncio.sleep(0.02))
        assert scheduler.status.runs >= 1 and scheduler.status.last_error is None


# --- Rate limits, size limits, dashboard ----------------------------------------------------------------------------


def test_repeated_auth_failures_are_throttled(app_client: TestClient, admin_token: str) -> None:
    bad = bearer("sntl_" + "B" * 43)
    codes = [app_client.get("/api/v1/status/self", headers=bad).status_code for _ in range(21)]
    assert codes[:20] == [401] * 20 and codes[20] == 429
    blocked = app_client.get("/api/v1/status/self", headers=bearer(admin_token))
    assert blocked.status_code == 429 and blocked.headers["retry-after"] == "60"
    assert app_client.get("/api/v1/health").status_code == 200  # liveness needs no auth and is never throttled


def _request(method: str, headers: dict[str, str]) -> Request:
    return Request(
        {
            "type": "http",
            "method": method,
            "path": "/x",
            "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        }
    )


def test_body_size_guard() -> None:
    assert _size_guard(_request("GET", {})) is None
    assert _size_guard(_request("POST", {"content-length": "10"})) is None
    for headers, status in (
        ({}, 411),
        ({"content-length": str(MAX_BODY_BYTES + 1)}, 413),
        ({"content-length": "-1"}, 413),
    ):
        response = _size_guard(_request("POST", headers))
        assert response is not None and response.status_code == status


# --- Repository rules -----------------------------------------------------------------------------------------------


def test_host_names_and_token_binding(db: Database, clock: FixedClock, make_token: Callable[..., Any]) -> None:
    with db.connect() as conn:
        repo = HostRepository(conn, clock)
        host, token = repo.create("lab-pi_1.local", "", "test")
        for bad in ("", "-leading", "has space", "x" * 65, "café"):
            with pytest.raises(HostError):
                repo.create(bad, "", "test")
        with pytest.raises(HostError, match="already exists"):
            repo.create("lab-pi_1.local", "", "test")
        record = TokenRepository(conn, clock).lookup(token)
        assert record is not None and record.scope is Scope.AGENT and record.host_id == host.id
        _, new_token, revoked = repo.rotate_token("lab-pi_1.local", "test")
        assert revoked == [record.id]
        assert TokenRepository(conn, clock).lookup(token).active is False  # type: ignore[union-attr]
        assert TokenRepository(conn, clock).lookup(new_token).host_id == host.id  # type: ignore[union-attr]
