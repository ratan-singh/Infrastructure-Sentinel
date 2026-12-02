"""Trends and forecasts (S8, ADR-0018): hourly rollups, line fits, forecast levels, risks through the incident rules,
and the trend endpoints."""

from __future__ import annotations

import datetime as dt
import random
from typing import Any

import pytest
from fastapi.testclient import TestClient

import infra_sentinel.incidents as incidents_module
import infra_sentinel.monitor as monitor_module
from conftest import T0, bearer
from infra_sentinel.checks import CheckOutcome, normalize_params
from infra_sentinel.clock import FixedClock, isoformat_z
from infra_sentinel.config import Settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.migrate import load_migrations
from infra_sentinel.db.repositories.checks import CheckRepository
from infra_sentinel.db.repositories.hosts import HostRepository, ReportData, SampleData
from infra_sentinel.db.repositories.incidents import IncidentRepository
from infra_sentinel.db.repositories.trends import TrendRepository
from infra_sentinel.domain.hosts import HostPolicy
from infra_sentinel.domain.incidents import IncidentPolicy
from infra_sentinel.domain.states import CheckState
from infra_sentinel.incidents import evaluate_incidents
from infra_sentinel.monitor import Scheduler
from infra_sentinel.selfhealth import check_self
from infra_sentinel.trends import (
    MIN_POINTS,
    Forecast,
    ForecastPolicy,
    aggregate_check,
    aggregate_host,
    evaluate_risks,
    forecast,
    linear_fit,
    risk_level,
    rollup,
)

H = dt.timedelta(hours=1)
POLICY = ForecastPolicy()


def metrics(disk: float, mem: float = 40.0, **extra: Any) -> dict[str, Any]:
    return {
        "cpu_used_pct": 10.0, "mem_used_pct": mem, "load_1m": 0.2, "swap_total_bytes": 0, "temp_c": 50.0,
        "disks": {"/": {"used_pct": disk, "inodes_used_pct": 5.0, "free_bytes": 1, "read_only": False}},
    } | extra  # fmt: skip


def ingest(db: Database, clock: FixedClock, host_id: str, samples: list[tuple[dt.datetime, dict[str, Any]]]) -> None:
    with db.connect() as conn:
        repo = HostRepository(conn, clock)
        for i in range(0, len(samples), 50):
            batch = [SampleData(at, m) for at, m in samples[i : i + 50]]
            repo.ingest(host_id, ReportData("pi", "0.3.0", clock.now(), 0, batch))


@pytest.fixture
def host(db: Database, clock: FixedClock) -> str:
    with db.connect() as conn:
        record, _ = HostRepository(conn, clock).create("pi", "", "test")
    return record.id


# --- Pure parts -------------------------------------------------------------------------------------------------------


def test_aggregate_host() -> None:
    hour = [
        metrics(
            50.0, cpu_used_pct=10.0, net={"rx_bps": 100.0, "tx_bps": 10.0}, disk_io={"read_bps": 0, "write_bps": 50}
        ),
        metrics(51.0, cpu_used_pct=30.0, swap_total_bytes=100, swap_used_pct=20.0),
    ]
    out = aggregate_host(hour)
    assert out["cpu"] == [20.0, 30.0] and out["mem"] == [40.0, 40.0] and out["temp"] == [50.0, 50.0]
    assert out["disks"] == {"/": 51.0} and out["inodes"] == {"/": 5.0}  # filesystems: the last value
    assert out["swap"] == 20.0  # only samples with swap configured count
    assert out["net"] == [100.0, 10.0] and out["io"] == [0.0, 50.0]
    assert aggregate_host([{"cpu_used_pct": True}]) == {}  # nothing usable: nothing invented


def test_aggregate_check() -> None:
    rows = [("t", "PASS", 10.0), ("t", "WARN", 30.0), ("t", "FAIL", None), ("t", "PASS", 20.0)]
    assert aggregate_check(rows) == (4, 3, 20.0, 29.0, 30.0)
    assert aggregate_check([("t", "FAIL", None)]) == (1, 0, None, None, None)


def test_linear_fit() -> None:
    fit = linear_fit([(x, 2 * x + 1) for x in range(10)])
    assert fit is not None and fit.slope == pytest.approx(2) and fit.intercept == pytest.approx(1) and fit.r2 == 1
    flat = linear_fit([(x, 5.0) for x in range(10)])
    assert flat is not None and flat.slope == 0 and flat.r2 == 1
    assert linear_fit([(1, 1)]) is None and linear_fit([(1, 1), (1, 2)]) is None  # no spread in x


def line(start: float, per_day: float, days: float = 3.0, noise: float = 0.0) -> list[tuple[float, float]]:
    rng = random.Random(7)  # noqa: S311 (test noise, not security)
    n = int(days * 24)
    return [(-days + i / 24, start + per_day * i / 24 + rng.uniform(-noise, noise)) for i in range(n)]


def test_forecast() -> None:
    pts = line(80.0, 2.0)  # 80% three days ago, +2%/day: about 86% now
    now = pts[-1][1]
    fc = forecast(pts, now, 85, 95)
    assert fc.computable and fc.steady and fc.slope_per_day == pytest.approx(2, rel=0.01) and fc.r2 > 0.99
    assert fc.eta_warn is None  # already past 85%
    assert fc.eta_crit == pytest.approx((95 - now) / 2, rel=0.01) and fc.eta_full == pytest.approx(
        (100 - now) / 2, rel=0.01
    )
    # Too little data, or too short a span: no claim at all.
    assert not forecast(pts[: MIN_POINTS - 1], now, 85, 95).computable
    assert not forecast(line(80, 2, days=1.5), 83, 85, 95).computable
    # Noise without a trend, or a falling series: computable, but nothing is predicted.
    noisy = forecast(line(50, 0.0, noise=10), 50, 85, 95)
    assert noisy.computable and not noisy.steady and noisy.eta_crit is None
    falling = forecast(line(60, -1.0), 57, 85, 95)
    assert not falling.steady and falling.eta_crit is None


def fc(value: float, eta_warn: float | None, eta_crit: float | None) -> Forecast:
    return Forecast(True, value, 1.0, 0.9, True, eta_warn, eta_crit, None, 72, 3.0)


@pytest.mark.parametrize(
    ("forecast_", "previous", "level"),
    [
        (fc(80, 5, 15), None, "watch"),  # the warning level within the watch horizon
        (fc(88, None, 6), None, "warn"),  # the critical level within 7 days
        (fc(88, None, 9), None, "watch"),
        (fc(88, None, 9), "warn", "warn"),  # a warning is kept until 10.5 days away (no flapping)
        (fc(88, None, 11), "warn", "watch"),
        (fc(96, None, None), None, "watch"),  # already critical: the host rules alert, the forecast only watches
        (fc(50, 60, 70), None, "ok"),
        (Forecast(False, 50, None, None, False, None, None, None, 3, 0.1), None, "ok"),
    ],
)
def test_risk_level(forecast_: Forecast, previous: str | None, level: str) -> None:
    assert risk_level(forecast_, 85, 95, previous, POLICY) == level


# --- Rollups and risks against the database ------------------------------------------------------------------------


def test_rollup_completed_hours_and_late_samples(db: Database, clock: FixedClock, host: str) -> None:
    start = T0 - 3 * H
    ingest(db, clock, host, [(start + i * dt.timedelta(minutes=30), metrics(50 + i)) for i in range(7)])  # 07:00-10:00
    with db.connect() as conn:
        checks = CheckRepository(conn, clock)
        c = checks.create(name="web", kind="http", target="http://127.0.0.1:1/", params=normalize_params("http", {}),
                          interval_s=60, timeout_s=5, host_id=None, actor="t")  # fmt: skip
        for i, (state, lat) in enumerate([(CheckState.PASS, 10.0), (CheckState.FAIL, None), (CheckState.PASS, 30.0)]):
            checks.record(c, CheckOutcome(state, "x", "y", lat), T0 - 2 * H + i * dt.timedelta(minutes=10))
        assert rollup(conn, clock, T0 + dt.timedelta(minutes=5)) == 3 + 1
        repo = TrendRepository(conn, clock)
        rows = repo.host_rollups(host, "")
        assert [(r.hour[11:16], r.samples, r.data["disks"]["/"]) for r in rows] == [
            ("07:00", 2, 51.0), ("08:00", 2, 53.0), ("09:00", 2, 55.0)]  # fmt: skip
        # the sample at 10:00 belongs to the hour still running: not rolled up yet
        [crow] = repo.check_rollups(c.id, "")
        assert (crow.hour[11:16], crow.runs, crow.answered, crow.latency_avg) == ("08:00", 3, 2, 20.0)
    # A late sample for 08:00 (an agent's queue flushed after an outage) is folded in on the next run.
    ingest(db, clock, host, [(T0 - 2 * H + dt.timedelta(minutes=45), metrics(99.0))])
    with db.connect() as conn:
        rollup(conn, clock, T0 + dt.timedelta(minutes=15))
        rows = TrendRepository(conn, clock).host_rollups(host, "")
    assert [(r.hour[11:16], r.samples) for r in rows][1] == ("08:00", 3)


def test_rising_disk_becomes_a_warning_incident_and_clears(db: Database, clock: FixedClock, host: str) -> None:
    """Three days of a disk filling at 2%/day: a WARNING incident about it; after a clean-up, it resolves."""
    days = 3
    samples = [(T0 - dt.timedelta(days=days) + i * dt.timedelta(minutes=30), metrics(80 + 2 * i / 48))
               for i in range(days * 48 + 1)]  # fmt: skip
    ingest(db, clock, host, samples)
    policy = IncidentPolicy()
    with db.connect() as conn:
        rollup(conn, clock, T0)
        [disk] = [r for r in evaluate_risks(conn, clock, T0, HostPolicy(), POLICY) if r.metric == "disk:/"]
    assert disk.level == "warn" and disk.eta_crit_days == pytest.approx(4.5, abs=0.1)
    assert disk.detail["summary"] == "disk / 86% used, +2.00%/day, 95% in ~4.5 d, full in ~7.0 d"
    evaluate_incidents(db, clock, policy)
    clock.advance(dt.timedelta(minutes=10))
    with db.connect() as conn:
        evaluate_risks(conn, clock, clock.now(), HostPolicy(), POLICY)
    evaluate_incidents(db, clock, policy)
    with db.connect() as conn:
        # (The host's own state incident, "no current data" for its old samples, is the host rules' business.)
        [incident] = [i for i in IncidentRepository(conn, clock).active() if i.key.startswith("risk:")]
    assert incident.severity.value == "WARNING" and incident.key == f"risk:{host}:disk:/"
    assert incident.title == "pi: disk / heading for 95% in ~4.5 d"
    assert incident.evidence["reasons"][0]["check"] == "forecast:disk:/"

    # A clean-up: the disk is at 40% and stays there.
    ingest(db, clock, host, [(clock.now() + i * dt.timedelta(minutes=10), metrics(40.0)) for i in range(1, 4)])
    for _ in range(2):
        clock.advance(dt.timedelta(minutes=10))
        with db.connect() as conn:
            evaluate_risks(conn, clock, clock.now(), HostPolicy(), POLICY)
        evaluate_incidents(db, clock, policy)
    with db.connect() as conn:
        assert [i for i in IncidentRepository(conn, clock).active() if i.key.startswith("risk:")] == []
        [resolved] = [
            i for i in IncidentRepository(conn, clock).list_incidents("resolved", 5) if i.key.startswith("risk:")
        ]
    assert resolved.resolution == "the forecast no longer reaches the critical level soon"


def test_a_new_host_gets_no_forecast_incident(db: Database, clock: FixedClock, host: str) -> None:
    """Without enough history a forecast is "learning": never an incident, not even "no data"."""
    ingest(db, clock, host, [(T0 - i * dt.timedelta(minutes=30), metrics(50.0)) for i in range(4)])
    for _ in range(4):
        with db.connect() as conn:
            rollup(conn, clock, clock.now())
            risks = evaluate_risks(conn, clock, clock.now(), HostPolicy(), POLICY)
        evaluate_incidents(db, clock, IncidentPolicy())
        clock.advance(dt.timedelta(minutes=10))
    assert {r.metric for r in risks} == {"disk:/", "inodes:/", "memory"}  # no swap configured: no swap forecast
    assert all(not r.computable and r.level == "ok" for r in risks)
    assert "learning" in risks[0].detail["summary"]
    with db.connect() as conn:
        assert [i.key for i in IncidentRepository(conn, clock).active() if i.key.startswith("risk:")] == []


def test_disabled_host_loses_its_risks(db: Database, clock: FixedClock, host: str) -> None:
    ingest(db, clock, host, [(T0, metrics(50.0))])
    with db.connect() as conn:
        evaluate_risks(conn, clock, T0, HostPolicy(), POLICY)
        assert TrendRepository(conn, clock).risks(host)
        HostRepository(conn, clock).set_enabled("pi", False, "t")
        evaluate_risks(conn, clock, T0, HostPolicy(), POLICY)
        assert TrendRepository(conn, clock).risks(host) == []


def test_a_forecast_fault_never_stops_monitoring(
    db: Database, clock: FixedClock, host: str, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rollups or forecasts that fail are reported by the self-check; checks, incidents and alerts carry on, and an
    open forecast incident is neither resolved nor reopened because its forecast could not be read."""
    days = 3
    ingest(db, clock, host, [(T0 - dt.timedelta(days=days) + i * dt.timedelta(minutes=30), metrics(80 + 2 * i / 48))
                             for i in range(days * 48 + 1)])  # fmt: skip
    with db.connect() as conn:
        rollup(conn, clock, T0)
        evaluate_risks(conn, clock, T0, HostPolicy(), POLICY)
    evaluate_incidents(db, clock, IncidentPolicy())
    clock.advance(dt.timedelta(minutes=10))
    with db.connect() as conn:
        evaluate_risks(conn, clock, clock.now(), HostPolicy(), POLICY)
    evaluate_incidents(db, clock, IncidentPolicy())
    with db.connect() as conn:
        assert [i.key for i in IncidentRepository(conn, clock).active() if i.key.startswith("risk:")]

    def broken(*_: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(incidents_module, "risk_observations", broken)
    assert evaluate_incidents(db, clock, IncidentPolicy()) == []  # nothing resolved: the forecast is unreadable
    with db.connect() as conn:
        assert [i.key for i in IncidentRepository(conn, clock).active() if i.key.startswith("risk:")] == [
            f"risk:{host}:disk:/"
        ]

    monkeypatch.setattr(monitor_module, "rollup", broken)
    scheduler = Scheduler(db, clock, settings)
    scheduler.tick()
    assert scheduler.status.last_error is None and scheduler.status.trends_error == "RuntimeError"
    assert scheduler.status.runs == 1  # the rest of the tick (incidents, notifications, readiness) ran
    health = check_self(db, clock, T0, load_migrations(), scheduler.status)
    [component] = [c for c in health.components if c.name == "scheduler"]
    assert component.state.value == "DEGRADED" and "trends and forecasts failed (RuntimeError)" in component.detail


# --- API --------------------------------------------------------------------------------------------------------------


def test_trend_endpoints(app_client: TestClient, admin_token: str, db: Database, clock: FixedClock, host: str,
                         settings: Settings) -> None:  # fmt: skip
    samples = [(T0 - dt.timedelta(days=2) + i * dt.timedelta(minutes=30), metrics(50.0, mem=40 + (i % 5)))
               for i in range(96)]  # fmt: skip
    ingest(db, clock, host, samples)
    with db.connect() as conn:
        rollup(conn, clock, T0)
        evaluate_risks(conn, clock, T0, HostPolicy(), POLICY)
    h = bearer(admin_token)
    body = app_client.get(f"/api/v1/hosts/{host}/trends?days=7", headers=h).json()
    assert len(body["hours"]) == 48 and body["hours"][0]["disks"] == {"/": 50.0}
    assert body["usual"]["mem"] is not None and body["usual"]["temp"] == {"p10": 50.0, "p50": 50.0, "p90": 50.0}
    assert {r["metric"] for r in body["risks"]} == {"disk:/", "inodes:/", "memory"}
    risks = app_client.get("/api/v1/risks", headers=h).json()["risks"]
    assert all(r["host"] == "pi" for r in risks) and {r["level"] for r in risks} == {"ok"}
    assert app_client.get("/api/v1/hosts/nope/trends", headers=h).status_code == 404
    assert app_client.get(f"/api/v1/hosts/{host}/trends?days=400", headers=h).status_code == 422
    assert isoformat_z(T0)  # the clock the rollups were made at
