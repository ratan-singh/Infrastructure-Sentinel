"""S8 incident insights (ADR-0018): correlation, suggested fixes, read-only investigations, where they are shown
(incident detail, board, messages), and linking a service check to the host it runs on."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from typing import Any

import pytest
from fastapi.testclient import TestClient

import infra_sentinel.investigate as investigate_module
import infra_sentinel.monitor as monitor_module
from conftest import T0, bearer
from infra_sentinel.checks import CheckOutcome, normalize_params
from infra_sentinel.clock import FixedClock
from infra_sentinel.config import Settings
from infra_sentinel.correlation import correlations, probable_cause
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.audit import AuditRepository
from infra_sentinel.db.repositories.checks import CheckRecord, CheckRepository
from infra_sentinel.db.repositories.hosts import HostRecord, HostRepository
from infra_sentinel.db.repositories.incidents import IncidentRecord, IncidentRepository, Observation
from infra_sentinel.domain.states import CheckState, HealthState, Severity
from infra_sentinel.investigate import endpoint, investigate
from infra_sentinel.notify import format_message
from infra_sentinel.remediation import for_incident

M = dt.timedelta(minutes=1)


def add_host(db: Database, clock: FixedClock, name: str = "pi") -> HostRecord:
    with db.connect() as conn:
        record, _ = HostRepository(conn, clock).create(name, "", "test")
    return record


def add_check(db: Database, clock: FixedClock, name: str, target: str, host: HostRecord | None = None,
              kind: str = "http") -> CheckRecord:  # fmt: skip
    with db.connect() as conn:
        return CheckRepository(conn, clock).create(
            name=name, kind=kind, target=target, params=normalize_params(kind, {}), interval_s=60, timeout_s=5,
            host_id=host.id if host else None, actor="test",
        )  # fmt: skip


def open_incident(db: Database, clock: FixedClock, key: str, kind: str, resource_id: str, name: str,
                  started: dt.datetime = T0, evidence: dict[str, Any] | None = None) -> IncidentRecord:  # fmt: skip
    obs = Observation(key, kind, resource_id, name, HealthState.CRITICAL, f"{name} is down", evidence or {})
    with db.connect() as conn:
        return IncidentRepository(conn, clock).open(obs, Severity.CRITICAL, f"{name} down", started, clock.now())


def relations(db: Database, clock: FixedClock) -> dict[str, list[tuple[str, str | None, str]]]:
    with db.connect() as conn:
        found = correlations(conn, clock)
    return {k: [(r.kind, r.incident_id, r.text) for r in v] for k, v in found.items()}


# --- Correlation ------------------------------------------------------------------------------------------------------


def test_a_service_failing_with_its_host_is_probably_the_host(db: Database, clock: FixedClock) -> None:
    pi = add_host(db, clock)
    api = add_check(db, clock, "pi-api", "http://127.0.0.1:8080/", pi)
    host_inc = open_incident(db, clock, f"host:{pi.id}", "host", pi.id, "pi")
    svc_inc = open_incident(db, clock, f"check:{api.id}", "check", api.id, "pi-api", T0 + 10 * M)
    found = relations(db, clock)
    assert found[svc_inc.id] == [("cause", host_inc.id, "pi is critical: this service runs on it")]
    assert found[host_inc.id] == [("effect", svc_inc.id, "pi-api down (runs on pi)")]
    with db.connect() as conn:
        assert probable_cause(correlations(conn, clock)[svc_inc.id]) == "pi is critical: this service runs on it"
        assert probable_cause(correlations(conn, clock)[host_inc.id]) is None


def test_an_offline_host_explains_its_service_before_its_own_incident_opens(db: Database, clock: FixedClock) -> None:
    pi = add_host(db, clock)
    api = add_check(db, clock, "pi-api", "http://127.0.0.1:8080/", pi)
    with db.connect() as conn:
        HostRepository(conn, clock).set_state(pi, HealthState.OFFLINE, [], "offline")
    svc_inc = open_incident(db, clock, f"check:{api.id}", "check", api.id, "pi-api")
    assert relations(db, clock)[svc_inc.id] == [("cause", None, "pi is offline: this service runs on it")]


def test_without_the_network_remote_incidents_point_at_sentinel(db: Database, clock: FixedClock) -> None:
    remote = add_check(db, clock, "lab-api", "http://192.0.2.35/")
    local = add_check(db, clock, "local", "http://127.0.0.1/")
    vantage = open_incident(db, clock, "sentinel:network", "sentinel", "sentinel", "network")
    r_inc = open_incident(db, clock, f"check:{remote.id}", "check", remote.id, "lab-api", T0 + M)
    l_inc = open_incident(db, clock, f"check:{local.id}", "check", local.id, "local", T0 + 20 * M)
    found = relations(db, clock)
    assert found[r_inc.id][0][:2] == ("cause", vantage.id) and "cannot reach the lab network" in found[r_inc.id][0][2]
    assert found[l_inc.id] == []  # loopback does not depend on the network, and it began much later
    assert [k for k, _, _ in found[vantage.id]] == ["effect"]


def test_time_and_same_host_relations(db: Database, clock: FixedClock) -> None:
    pi = add_host(db, clock)
    a = add_check(db, clock, "a", "http://127.0.0.1:1/")
    b = add_check(db, clock, "b", "http://127.0.0.1:2/")
    c = add_check(db, clock, "c", "http://127.0.0.1:3/")
    inc_a = open_incident(db, clock, f"check:{a.id}", "check", a.id, "a")
    inc_b = open_incident(db, clock, f"check:{b.id}", "check", b.id, "b", T0 + 2 * M)
    inc_c = open_incident(db, clock, f"check:{c.id}", "check", c.id, "c", T0 + 10 * M)
    host_inc = open_incident(db, clock, f"host:{pi.id}", "host", pi.id, "pi", T0 + 30 * M)
    risk = open_incident(db, clock, f"risk:{pi.id}:disk:/", "host", pi.id, "pi", T0 + 60 * M)
    found = relations(db, clock)
    assert found[inc_a.id] == [("together", inc_b.id, "began within 2 min of: b down")]
    assert found[inc_b.id] == [("together", inc_a.id, "began within 2 min of: a down")]
    assert found[inc_c.id] == []
    assert found[risk.id] == [("related", host_inc.id, "the same host: pi down")]
    assert found[host_inc.id] == [("related", risk.id, "a forecast on the same host: pi down")]


# --- Suggested fixes --------------------------------------------------------------------------------------------------


def test_fixes_follow_the_evidence_and_are_never_run(db: Database, clock: FixedClock) -> None:
    reasons = [
        {"check": "container:app-api", "observed": "exited", "expected": "running"},
        {"check": "container:app-api", "observed": "exited", "expected": "running"},  # the same problem: one proposal
        {"check": "forecast:disk:/", "observed": "86%", "expected": "below 95% for 7 days"},
        {"check": "unknown:thing", "observed": "?", "expected": "?"},
        "not a reason",
    ]
    proposals = for_incident({"reasons": reasons}, "host", "lab-pi-1", None, "host:x")
    assert [p.title for p in proposals] == ["Container app-api is exited", "Filesystem / is running out of space"]
    docker = proposals[0].steps
    assert docker[0].where == "lab-pi-1" and docker[0].changes is False and "docker logs --tail 50 app-api" in (
        docker[0].command or "")  # fmt: skip
    assert docker[1].changes is True  # restarting changes the host: shown as such, read-only steps first
    vantage = for_incident({}, "sentinel", None, None, "sentinel:network")
    assert vantage[0].steps[0].where == "the Sentinel computer"


def test_fix_commands_carry_only_safe_characters(db: Database, clock: FixedClock) -> None:
    evil = [{"check": "container:x; rm -rf / $(id)`id`", "observed": "exited"}]
    [proposal] = for_incident({"reasons": evil}, "host", "pi", None, "host:x")
    for step in proposal.steps:
        command = step.command or ""
        assert not any(c in command.replace(" && ", " ") for c in ";$`()|") and "rm -rf /" not in command
    tcp = add_check(db, clock, "port", "127.0.0.1:8080", kind="tcp")
    [check_fix] = for_incident({}, "check", None, tcp, f"check:{tcp.id}")
    assert check_fix.steps[0].command == "nc -vz -w 5 127.0.0.1 8080"
    assert check_fix.steps[1].where == "in person"  # not linked to a host: nothing to look at on one


# --- Investigations ---------------------------------------------------------------------------------------------------


Probe = Callable[[str, Mapping[str, Any], int], CheckOutcome]


def fake_probes(monkeypatch: pytest.MonkeyPatch, rerun: CheckState, **kinds: CheckState) -> list[str]:
    """Checks and probes answer as given, and record what was probed (no network in tests)."""
    probed: list[str] = []

    def runner(kind: str) -> Probe:
        def run(target: str, params: Mapping[str, Any], timeout: int) -> CheckOutcome:
            probed.append(f"{kind} {target}")
            return CheckOutcome(kinds[kind], f"{kind} {kinds[kind].value.lower()}", "an answer", latency_ms=1.0)

        return run

    def execute(check: CheckRecord, allowlist: Any) -> CheckOutcome:
        probed.append(f"check {check.name}")
        return CheckOutcome(rerun, "connection refused" if rerun is CheckState.FAIL else "HTTP 200", "HTTP 200",
                            latency_ms=2.0)  # fmt: skip

    monkeypatch.setattr(investigate_module, "runner", runner)
    monkeypatch.setattr(investigate_module, "execute_check", execute)
    return probed


def test_endpoints_of_checks(db: Database, clock: FixedClock) -> None:
    assert endpoint(add_check(db, clock, "h", "https://127.0.0.1/x")) == ("127.0.0.1", 443)
    assert endpoint(add_check(db, clock, "h2", "http://127.0.0.1:8080/")) == ("127.0.0.1", 8080)
    assert endpoint(add_check(db, clock, "t", "[::1]:22", kind="tcp")) == ("::1", 22)
    assert endpoint(add_check(db, clock, "p", "127.0.0.1", kind="ping")) == ("127.0.0.1", None)


def test_a_service_up_host_with_nothing_on_its_port(
    db: Database, clock: FixedClock, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    probed = fake_probes(monkeypatch, CheckState.FAIL, ping=CheckState.PASS, tcp=CheckState.FAIL)
    api = add_check(db, clock, "api", "http://127.0.0.1:9/")
    inc = open_incident(db, clock, f"check:{api.id}", "check", api.id, "api")
    record = investigate(db, clock, settings, "incident", inc.id, "token:admin")
    assert probed == ["check api", "ping 127.0.0.1", "tcp 127.0.0.1:9"]
    assert record.summary == "127.0.0.1 is up but nothing answers on port 9: the service is down or not listening."
    assert [(s["title"], s["status"]) for s in record.steps] == [
        ("Run api now", "fail"), ("Ping 127.0.0.1", "ok"), ("Connect to port 9", "fail"),
        ("Latency against the usual", "info"), ("Other targets on the network", "info"),
        ("Recent changes (2 h)", "info"),
    ]  # fmt: skip
    with db.connect() as conn:
        assert CheckRepository(conn, clock).latest(api.id) is not None  # the re-run is recorded like "Run now"
        [audit] = [a for a in AuditRepository(conn, clock).list_events(limit=10) if a.event == "investigation.run"]
        assert audit.actor == "token:admin" and audit.ref == inc.id


def test_targets_off_the_allowlist_are_never_probed(
    db: Database, clock: FixedClock, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(kind: str) -> Probe:
        raise AssertionError(f"probed a {kind} target off the allowlist")

    monkeypatch.setattr(investigate_module, "runner", refuse)
    monkeypatch.setattr(monitor_module, "runner", refuse)
    lab = add_check(db, clock, "lab", "http://192.0.2.32:8080/")
    record = investigate(db, clock, settings, "check", lab.id, "token:admin")
    steps = {s["title"]: s for s in record.steps}
    assert steps["Run lab now"]["finding"].startswith("UNKNOWN: not run:")
    assert steps["Ping 192.0.2.32"]["finding"] == "not tried: 192.0.2.32 is not on SENTINEL_CHECK_ALLOWLIST"
    assert "Connect to port 8080" not in steps


def test_a_silent_agent_on_a_host_that_answers(
    db: Database, clock: FixedClock, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_probes(monkeypatch, CheckState.PASS)
    pi = add_host(db, clock)
    add_check(db, clock, "pi-api", "http://127.0.0.1:8080/", pi)
    with db.connect() as conn:
        HostRepository(conn, clock).set_state(pi, HealthState.OFFLINE, [], "offline")
        pi = HostRepository(conn, clock).get(pi.id) or pi
    record = investigate(db, clock, settings, "host", pi.id, "token:admin")
    assert record.summary.startswith("pi answers on the network but its agent does not report")
    assert record.steps[0]["title"] == "Agent reports from pi" and record.steps[0]["status"] == "fail"
    assert record.steps[1]["title"] == "Run pi-api now" and record.steps[1]["status"] == "ok"


def test_unknown_subjects(db: Database, clock: FixedClock, settings: Settings) -> None:
    with pytest.raises(LookupError):
        investigate(db, clock, settings, "incident", "inc_00000000", "token:admin")
    with pytest.raises(LookupError):
        investigate(db, clock, settings, "check", "chk_nope", "token:admin")


def test_investigations_api(
    app_client: TestClient, db: Database, clock: FixedClock, admin_token: str, device_token: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    fake_probes(monkeypatch, CheckState.PASS, ping=CheckState.PASS, tcp=CheckState.PASS)
    api = add_check(db, clock, "api", "http://127.0.0.1:9/")
    h = bearer(admin_token)
    url = "/api/v1/investigations"
    assert app_client.post(url, json={"check_id": api.id}, headers=bearer(device_token)).status_code == 403
    assert app_client.post(url, json={}, headers=h).status_code == 422
    assert app_client.post(url, json={"check_id": api.id, "host_id": "x"}, headers=h).status_code == 422
    assert app_client.post(url, json={"check_id": "chk_nope"}, headers=h).status_code == 404
    first = app_client.post(url, json={"check_id": api.id}, headers=h).json()
    assert first["summary"].startswith("It answers now") and first["subject_kind"] == "check"
    assert app_client.get(f"{url}/{first['id']}", headers=h).json() == first
    assert app_client.get(f"{url}/999", headers=h).status_code == 404
    listed = app_client.get(f"{url}?subject_kind=check&subject_id={api.id}", headers=h).json()["investigations"]
    assert [i["id"] for i in listed] == [first["id"]]
    assert app_client.get(f"{url}?subject_kind=check", headers=h).status_code == 422
    codes = [app_client.post(url, json={"check_id": api.id}, headers=h).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 200, 429]  # at most 6 attempts a minute per token (the 404 above counts too)


# --- Where insights are shown -----------------------------------------------------------------------------------------


def test_incident_detail_and_board_show_cause_fix_and_investigation(
    app_client: TestClient, db: Database, clock: FixedClock, admin_token: str, device_token: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    fake_probes(monkeypatch, CheckState.FAIL, ping=CheckState.FAIL, tcp=CheckState.FAIL)
    pi = add_host(db, clock)
    api = add_check(db, clock, "pi-api", "http://127.0.0.1:8080/", pi)
    reasons = [{"check": "container:app-api", "observed": "exited", "expected": "running"}]
    host_inc = open_incident(db, clock, f"host:{pi.id}", "host", pi.id, "pi", evidence={"reasons": reasons})
    svc_inc = open_incident(db, clock, f"check:{api.id}", "check", api.id, "pi-api", T0 + 5 * M)
    h = bearer(admin_token)
    app_client.post("/api/v1/investigations", json={"incident_id": svc_inc.id}, headers=h)
    detail = app_client.get(f"/api/v1/incidents/{svc_inc.id}", headers=h).json()
    assert detail["cause"] == "pi is critical: this service runs on it"
    assert detail["related"] == [{"kind": "cause", "incident_id": host_inc.id, "text": detail["cause"]}]
    assert detail["proposals"][0]["title"] == "pi-api is failing"
    step = {"where": "pi", "text": "On pi, see whether the service behind it runs",
            "command": "docker ps; systemctl --failed", "changes": False}  # fmt: skip
    assert detail["proposals"][0]["steps"][1] == step
    assert detail["investigations"][0]["summary"].startswith("127.0.0.1 does not answer at all")
    on_check = app_client.get(f"/api/v1/investigations?subject_kind=check&subject_id={api.id}", headers=h).json()
    assert [i["subject_id"] for i in on_check["investigations"]] == [svc_inc.id]  # the service's page shows it too
    host_detail = app_client.get(f"/api/v1/incidents/{host_inc.id}", headers=h).json()
    assert host_detail["cause"] is None and host_detail["proposals"][0]["title"] == "Container app-api is exited"

    board = app_client.get(f"/api/v1/device/incidents/{svc_inc.id}", headers=bearer(device_token)).json()
    assert board["lines"][0] == "Likely cause: pi is critical: this service runs on it"
    assert any(line.startswith("Fix: pi-api is failing - try: curl") for line in board["lines"])
    assert any(line.startswith("Investigated ") for line in board["lines"])


def test_messages_carry_the_probable_cause(db: Database, clock: FixedClock) -> None:
    inc = open_incident(db, clock, "check:x", "check", "x", "svc")
    opened = format_message("opened", inc, clock.now(), dt.UTC, cause="pi is offline: this service runs on it")
    assert opened.endswith(f"Likely cause: pi is offline: this service runs on it. (Sentinel {inc.id})")
    assert "Likely cause" not in format_message("opened", inc, clock.now(), dt.UTC)
    with db.connect() as conn:
        resolved = IncidentRepository(conn, clock).resolve(inc, "recovered", clock.now())
    assert "Likely cause" not in format_message("resolved", resolved, clock.now(), dt.UTC, cause="anything")


# --- Linking a service to its host ------------------------------------------------------------------------------------


def test_link_a_check_to_its_host(app_client: TestClient, db: Database, clock: FixedClock, admin_token: str) -> None:
    pi = add_host(db, clock)
    api = add_check(db, clock, "api", "http://127.0.0.1/")
    h = bearer(admin_token)
    url = f"/api/v1/checks/{api.id}"
    linked = app_client.patch(url, json={"host": "pi"}, headers=h).json()
    assert linked["host_id"] == pi.id and linked["enabled"] is True
    both = app_client.patch(url, json={"enabled": False, "host": None}, headers=h).json()
    assert both["host_id"] is None and both["enabled"] is False
    assert app_client.patch(url, json={"host": "nope"}, headers=h).status_code == 422
    assert app_client.patch(url, json={}, headers=h).status_code == 422
    assert app_client.patch(url, json={"enabled": None}, headers=h).status_code == 422
    assert app_client.patch(url, json={"other": 1}, headers=h).status_code == 422
    with db.connect() as conn:
        actions = [a.event for a in AuditRepository(conn, clock).list_events(limit=20)]
    assert "check.linked" in actions and "check.unlinked" in actions


def test_fixes_for_a_mac_use_macos_tools(db: Database, clock: FixedClock) -> None:
    reasons = [
        {"check": "unit:com.docker.vmnetd", "observed": "not running", "expected": "running"},
        {"check": "memory", "observed": "96%", "expected": "below 90%"},
        {"check": "container:runner", "observed": "exited", "expected": "running"},
        {"check": "temperature", "observed": "90 C", "expected": "below 80 C"},  # a Mac never reports one
    ]
    mac = for_incident({"reasons": reasons}, "host", "test-mac", None, "host:x", macos=True)
    commands = [s.command or "" for p in mac for s in p.steps]
    assert [p.title for p in mac] == ["Service com.docker.vmnetd is not running", "Memory is under pressure",
                                      "Container runner is exited"]  # fmt: skip
    assert "sudo launchctl kickstart -k system/com.docker.vmnetd" in commands
    assert any(c.startswith("memory_pressure") for c in commands) and not any("systemctl" in c for c in commands)
    assert "docker start runner" in commands  # Docker Desktop answers the same commands
    silent = for_incident({"reasons": [{"check": "heartbeat", "observed": "no report for 5 min"}]}, "host",
                          "test-mac", None, "host:x", macos=True)  # fmt: skip
    assert "sudo launchctl kickstart -k system/com.infra-sentinel.agent" in [s.command for s in silent[0].steps]


def test_the_incident_page_knows_a_mac_from_its_reports(
    app_client: TestClient, db: Database, clock: FixedClock, admin_token: str
) -> None:
    from infra_sentinel.db.repositories.hosts import ReportData, SampleData

    host = add_host(db, clock, "test-mac")
    with db.connect() as conn:
        sample = SampleData(clock.now(), {"platform": {"os": "macOS 14.5"}, "units": {"com.example.runner": "stopped"}})
        HostRepository(conn, clock).ingest(host.id, ReportData("test-mac", "0.4.0", clock.now(), 0, [sample]))
    reasons = [{"check": "unit:com.example.runner", "observed": "not running", "expected": "running"}]
    inc = open_incident(db, clock, f"host:{host.id}", "host", host.id, "test-mac", evidence={"reasons": reasons})
    detail = app_client.get(f"/api/v1/incidents/{inc.id}", headers=bearer(admin_token)).json()
    assert detail["proposals"][0]["steps"][1]["command"] == "sudo launchctl kickstart -k system/com.example.runner"
