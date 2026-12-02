"""Host inventory, clock and kernel health (S6+): Docker containers, serial devices, systemd services, time sync and
clock offset, out-of-memory kills, filesystem errors, read-only filesystems and kernel oops. The core's judgement,
readiness requirements on them, and the whole path from the real agent's sample to a host state."""

from __future__ import annotations

import datetime as dt
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import T0, bearer
from infra_sentinel.clock import FixedClock
from infra_sentinel.config import Settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.hosts import HostRepository
from infra_sentinel.domain.hosts import HostPolicy, assess_host
from infra_sentinel.domain.readiness import HostEvidence, Requirement, evaluate
from infra_sentinel.domain.states import CheckState, HealthState
from infra_sentinel.monitor import evaluate_hosts, host_policy
from test_agent import FIXTURE, agent, config, fake_statvfs

C, D, H = HealthState.CRITICAL, HealthState.DEGRADED, HealthState.HEALTHY
BASE = {"cpu_used_pct": 10.0, "mem_used_pct": 20.0}


def reasons(metrics: dict[str, Any], skew: float | None = None) -> set[tuple[str, HealthState, str]]:
    a = assess_host(T0, T0, T0, BASE | metrics, [], HostPolicy(), clock_skew_s=skew)
    return {(r.check, r.level, r.observed) for r in a.reasons}


class TestRules:
    def test_containers(self) -> None:
        containers = {
            "app-backend": {"state": "running", "health": "healthy"},
            "app-db": {"state": "exited", "health": "none", "status": "Exited (1) 2 minutes ago"},
            "app-ui": {"state": "running", "health": "unhealthy"},
            "otbr": {"state": "restarting", "health": "none"},
            "scratch": {"state": "exited", "health": "none"},
        }
        got = reasons({"containers": containers, "containers_required": ["app-backend", "app-db", "app-ui", "gone"]})
        assert got == {
            ("container:app-db", C, "Exited (1) 2 minutes ago"),
            ("container:app-ui", C, "unhealthy"),
            ("container:gone", C, "not found"),
            ("container:otbr", D, "restarting"),  # not required: degraded
        }  # an exited container nobody requires ("scratch") is not a problem
        assert reasons({"containers": {"x": {"state": "running", "health": "unhealthy"}}}) == {
            ("container:x", D, "unhealthy")
        }
        # agent 0.5.1: Docker stopped, its socket not asked: say so, rather than "not found"
        assert reasons({"containers": {}, "containers_required": ["app-backend"], "docker_stopped": True}) == {
            ("docker", D, "Docker not running"),
            ("container:app-backend", C, "Docker not running"),
        }

    def test_devices_and_units(self) -> None:
        got = reasons(
            {
                "devices_required": {"303a:1001": ["ttyACM0"], "serial:42": []},
                "units": {"docker": "running", "otbr-agent": "stopped", "x": "unknown"},
            }
        )
        assert got == {
            ("device:serial:42", C, "not attached"),
            ("unit:otbr-agent", C, "not running"),
            ("unit:x", D, "state unknown"),
        }

    def test_clock(self) -> None:
        assert reasons({"time_synced": False}) == {("time:sync", D, "clock not synchronised (NTP)")}
        assert reasons({"time_synced": True}, skew=2.0) == set()
        assert reasons({}, skew=-7.0) == {("time:offset", D, "-7 s from Sentinel")}
        assert reasons({}, skew=400.0) == {("time:offset", C, "+400 s from Sentinel")}

    def test_kernel(self) -> None:
        got = reasons(
            {
                "disks": {"/": {"used_pct": 50.0, "read_only": True}, "/data": {"read_only": False}},
                "fs_errors": {"mmcblk0p2": 3, "sda1": 0},
                "oom_kills_1h": 2,
                "kernel_tainted": {"value": 640, "oops": True, "warning": True},
            }
        )
        assert got == {
            ("disk:/", C, "read-only"),
            ("fs:mmcblk0p2", D, "3 error(s) since mount"),
            ("kernel:oom", D, "2 process(es) killed for lack of memory in the last hour"),
            ("kernel:oops", D, "kernel oops since boot"),
        }
        assert reasons({"oom_kills_1h": 0, "kernel_tainted": {"oops": False, "warning": True}}) == set()

    def test_overall_state(self) -> None:
        bad = BASE | {"units": {"docker": "stopped"}, "time_synced": False}
        assert assess_host(T0, T0, T0, bad, [], HostPolicy()).state is C


def host_req(**kw: Any) -> Requirement:
    return Requirement(name="pi", mandatory=True, max_age=dt.timedelta(minutes=5), host="pi", **kw)


def evidence(metrics: dict[str, Any], skew: float | None = 1.0) -> Any:
    return lambda name: HostEvidence(True, True, H, T0, T0, BASE | metrics, (), skew)


@pytest.mark.parametrize(
    ("req", "metrics", "skew", "state", "text"),
    [
        (
            host_req(containers=("app-backend",)),
            {"containers": {"app-backend": {"state": "running"}}},
            1.0,
            CheckState.PASS,
            "app-backend up",
        ),
        (
            host_req(containers=("app-db",)),
            {"containers": {"app-db": {"state": "exited"}}},
            1.0,
            CheckState.FAIL,
            "container app-db exited",
        ),
        (
            host_req(containers=("app-db",)),
            {},
            1.0,
            CheckState.UNKNOWN,
            "not reported: containers (enable docker in the agent)",
        ),
        (
            host_req(devices=("303a:1001",)),
            {"serial_devices": [{"tty": "ttyACM0", "vendor_id": "303a", "product_id": "1001"}]},
            1.0,
            CheckState.PASS,
            "303a:1001 on ttyACM0",
        ),
        (
            host_req(containers=("app-db",)),
            {"containers": {}, "docker_stopped": True},
            1.0,
            CheckState.FAIL,
            "container app-db down: Docker not running",
        ),
        (host_req(devices=("serial:9",)), {"serial_devices": []}, 1.0, CheckState.FAIL, "serial:9 not attached"),
        (  # agent 0.5: a USB device without a serial port (a relay board) can be required too
            host_req(devices=("16c0:05df",)),
            {"serial_devices": [], "usb_devices": [{"port": "1-3", "vendor_id": "16c0", "product_id": "05df"}]},
            1.0,
            CheckState.PASS,
            "16c0:05df on USB 1-3",
        ),
        (
            host_req(devices=("303a:1001",)),
            {
                "serial_devices": [{"tty": "ttyACM0", "vendor_id": "303a", "product_id": "1001"}],
                "usb_devices": [{"port": "1-1", "vendor_id": "303a", "product_id": "1001", "ttys": ["ttyACM0"]}],
            },
            1.0,
            CheckState.PASS,
            "303a:1001 on ttyACM0",  # named by its serial port when it has one
        ),
        (host_req(devices=("ttyACM0",)), {}, 1.0, CheckState.UNKNOWN, "not reported: serial devices"),
        (host_req(units=("docker",)), {"units": {"docker": "stopped"}}, 1.0, CheckState.FAIL, "service docker stopped"),
        (host_req(units=("docker",)), {"units": {}}, 1.0, CheckState.UNKNOWN, "not reported: service docker"),
        (host_req(require_time_sync=True), {"time_synced": False}, 1.0, CheckState.FAIL, "clock not synchronised"),
        (host_req(require_time_sync=True), {}, 1.0, CheckState.UNKNOWN, "not reported: clock sync"),
        (host_req(max_clock_skew_s=2), {}, -3.0, CheckState.FAIL, "clock -3 s from Sentinel (above 2 s)"),
        (host_req(max_clock_skew_s=2), {}, None, CheckState.UNKNOWN, "not reported: clock offset"),
    ],
)
def test_readiness_requirements(
    req: Requirement, metrics: dict[str, Any], skew: float | None, state: CheckState, text: str
) -> None:
    result = evaluate([req], lambda name: None, evidence(metrics, skew), T0).results[0]  # type: ignore[arg-type,return-value]
    assert (result.state, result.observed) == (state, text), result.rationale


def test_readiness_profile_validation() -> None:
    from infra_sentinel.readiness import ProfileError, parse_profile

    good = parse_profile(
        {
            "name": "p",
            "title": "P",
            "requirements": [
                {
                    "name": "pi",
                    "host": "pi",
                    "containers": ["app-backend"],
                    "devices": ["303a:1001"],
                    "units": ["docker"],
                    "require_time_sync": True,
                    "max_clock_skew_s": 5,
                }
            ],
        }
    )
    assert good["requirements"][0]["devices"] == ["303a:1001"]
    for bad in ({"devices": ["/dev/ttyACM0"]}, {"units": ["../x"]}, {"check": "x", "containers": ["a"]}):
        req = {"name": "pi"} | ({"host": "pi"} if "check" not in bad else {}) | bad
        with pytest.raises(ProfileError):
            parse_profile({"name": "p", "title": "P", "requirements": [req]})


def test_agent_sample_to_host_state(
    tmp_path: Path, app_client: TestClient, db: Database, clock: FixedClock, settings: Settings
) -> None:
    """The real agent reads the fixture tree; its report goes through the real API; the core judges it."""
    root = tmp_path / "pi"
    shutil.copytree(FIXTURE, root, symlinks=True)
    with db.connect() as conn:
        host, token = HostRepository(conn, clock).create("lab-pi-1", "", "test")
    cfg = config(devices=["303a:1001", "serial:missing"], units=["docker", "otbr-agent"], processes=["dockerd"])
    collector = agent.Collector(cfg, root=str(root), statvfs=fake_statvfs, clock_state=lambda: agent.TIME_ERROR)
    sample = collector.sample(T0)
    report = {
        "protocol": 1,
        "agent_version": agent.AGENT_VERSION,
        "hostname": "lab-pi-1",
        "seq": 1,
        "sent_at": "2026-11-24T10:00:00Z",
        "dropped": 0,
        "samples": [sample],
    }
    assert app_client.post("/api/v1/agent/report", json=report, headers=bearer(token)).status_code == 200
    evaluate_hosts(db, clock, host_policy(settings))
    with db.connect() as conn:
        stored = HostRepository(conn, clock).get(host.id)
    assert stored is not None and stored.state is C
    checks = {r["check"] for r in stored.state_reasons}
    assert checks == {"device:serial:missing", "unit:otbr-agent", "time:sync"}
