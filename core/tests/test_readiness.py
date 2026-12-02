"""S4 readiness: requirement evaluation and verdicts for known pass / warn / fail / stale scenarios (the phase gate),
dependencies, host limits, profile validation, runs, comparison, refresh, scheduled evaluation, retention, the API,
the device summary and the CLI. Plus the HTTP check's JSON field capture that readiness assertions use.
"""

from __future__ import annotations

import datetime as dt
import http.server
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import infra_sentinel.cli as cli
from conftest import T0, bearer
from infra_sentinel.checks import CheckOutcome, normalize_params
from infra_sentinel.checks import http as http_check
from infra_sentinel.clock import FixedClock
from infra_sentinel.config import Settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.checks import CheckRecord, CheckRepository
from infra_sentinel.db.repositories.readiness import ReadinessError, ReadinessRepository
from infra_sentinel.domain.readiness import (
    CheckEvidence,
    HostEvidence,
    Requirement,
    changes,
    evaluate,
)
from infra_sentinel.domain.states import CheckState, HealthState, ReadinessVerdict
from infra_sentinel.monitor import run_retention
from infra_sentinel.readiness import ProfileError, parse_profile, run_profile, run_scheduled

S = dt.timedelta(seconds=1)
AGE = dt.timedelta(seconds=300)
PROFILE_FILE = Path(__file__).resolve().parents[2] / "profiles" / "example-test-bench.json"


def req(name: str, mandatory: bool = True, **kw: Any) -> Requirement:
    kw.setdefault("check", name)
    return Requirement(name=name, mandatory=mandatory, max_age=AGE, **kw)


def checks(**states: tuple[CheckState, int] | CheckEvidence) -> Any:
    """Evidence lookup: name -> (outcome, seconds ago), or a full CheckEvidence."""

    def lookup(name: str) -> CheckEvidence:
        value = states.get(name)
        if value is None:
            return CheckEvidence(exists=False)
        if isinstance(value, CheckEvidence):
            return value
        outcome, ago = value
        return CheckEvidence(True, True, outcome, T0 - ago * S, f"observed {outcome.value}")

    return lookup


def no_hosts(name: str) -> HostEvidence:
    return HostEvidence(exists=False)


P, W, F, U = CheckState.PASS, CheckState.WARN, CheckState.FAIL, CheckState.UNKNOWN


# --- The phase gate: known scenarios, deterministic verdicts --------------------------------------------------------


@pytest.mark.parametrize(
    ("evidence", "verdict"),
    [
        ({"a": (P, 10), "b": (P, 10), "c": (P, 10)}, ReadinessVerdict.READY),
        ({"a": (P, 10), "b": (W, 10), "c": (P, 10)}, ReadinessVerdict.READY_WITH_WARNINGS),  # mandatory WARN
        ({"a": (P, 10), "b": (P, 10), "c": (F, 10)}, ReadinessVerdict.READY_WITH_WARNINGS),  # optional FAIL
        ({"a": (P, 10), "b": (P, 10)}, ReadinessVerdict.READY_WITH_WARNINGS),  # optional missing
        ({"a": (F, 10), "b": (P, 10), "c": (P, 10)}, ReadinessVerdict.NOT_READY),
        ({"a": (P, 10), "b": (P, 400), "c": (P, 10)}, ReadinessVerdict.UNKNOWN),  # stale PASS is not a pass
        ({"a": (F, 400), "b": (P, 10), "c": (P, 10)}, ReadinessVerdict.UNKNOWN),  # stale FAIL says nothing about now
        ({"a": (P, 10), "c": (P, 10)}, ReadinessVerdict.UNKNOWN),  # mandatory check missing
        ({"a": (U, 10), "b": (P, 10), "c": (P, 10)}, ReadinessVerdict.UNKNOWN),
        ({"a": (F, 10), "b": (U, 10), "c": (P, 10)}, ReadinessVerdict.NOT_READY),  # a failure outranks unknown
    ],
)
def test_known_scenarios(evidence: dict[str, Any], verdict: ReadinessVerdict) -> None:
    requirements = [req("a"), req("b"), req("c", mandatory=False)]
    first = evaluate(requirements, checks(**evidence), no_hosts, T0)
    assert first.verdict is verdict
    assert evaluate(requirements, checks(**evidence), no_hosts, T0) == first  # deterministic


def test_each_result_is_explained() -> None:
    result = evaluate([req("a"), req("b")], checks(a=(P, 10), b=(F, 70)), no_hosts, T0)
    a, b = result.results
    assert (a.state, a.rationale, a.remediation) == (P, "check a passed 10 s ago", None)
    assert a.expected == "check a passing, result under 5 min old" and a.observed_at == T0 - 10 * S
    assert (b.state, b.rationale) == (F, "check b failed 70 s ago: observed FAIL")
    stale = evaluate([req("a", remediation="fix it")], checks(a=(P, 301)), no_hosts, T0).results[0]
    assert stale.state is U and "stale (5 min old)" in stale.rationale and stale.remediation is not None
    missing = evaluate([req("x")], checks(), no_hosts, T0).results[0]
    assert (missing.state, missing.observed) == (U, "no such check") and "sentinel check add" in str(
        missing.remediation
    )
    disabled = CheckEvidence(True, False, P, T0, "ok")
    assert evaluate([req("a")], checks(a=disabled), no_hosts, T0).results[0].observed == "check disabled"
    never = CheckEvidence(True, True)
    assert evaluate([req("a")], checks(a=never), no_hosts, T0).results[0].observed == "no result yet"


def test_field_assertions() -> None:
    def ev(**captured: str) -> CheckEvidence:
        return CheckEvidence(True, True, P, T0 - 5 * S, "HTTP 200", captured)

    version = req("v", check="api", field="version", equals="v2.15.1")
    runner = req("r", check="runner", field="state", one_of=("idle",))
    good = evaluate([version, runner], checks(api=ev(version="v2.15.1"), runner=ev(state="idle")), no_hosts, T0)
    assert good.verdict is ReadinessVerdict.READY
    assert [r.observed for r in good.results] == ["version = v2.15.1", "state = idle"]
    bad = evaluate([version, runner], checks(api=ev(version="v2.16.0"), runner=ev(state="running")), no_hosts, T0)
    assert bad.verdict is ReadinessVerdict.NOT_READY
    assert [r.rationale for r in bad.results] == [
        "api reports version = v2.16.0, not v2.15.1",
        "runner reports state = running, not idle",
    ]
    unreported = evaluate([version], checks(api=ev()), no_hosts, T0).results[0]
    assert unreported.state is U and "--capture version" in str(unreported.remediation)
    failed = CheckEvidence(True, True, F, T0, "no response", {})
    assert evaluate([version], checks(api=failed), no_hosts, T0).results[0].state is F  # the check's own failure


def test_dependencies_are_explained_not_evaluated() -> None:
    requirements = [req("net"), req("api", depends_on=("net",)), req("extra", mandatory=False, depends_on=("api",))]
    result = evaluate(requirements, checks(net=(F, 5), api=(P, 5), extra=(P, 5)), no_hosts, T0)
    assert [(r.name, r.state) for r in result.results] == [("net", F), ("api", U), ("extra", U)]
    assert result.results[1].rationale == "depends on net, which is FAIL"
    assert result.results[2].rationale == "depends on api, which is UNKNOWN"
    assert result.verdict is ReadinessVerdict.NOT_READY
    warned = evaluate(requirements, checks(net=(W, 5), api=(P, 5), extra=(P, 5)), no_hosts, T0)
    assert warned.verdict is ReadinessVerdict.READY_WITH_WARNINGS  # a WARN dependency does not block


# --- Hosts ----------------------------------------------------------------------------------------------------------


GOOD_METRICS = {
    "cpu_used_pct": 20.0, "mem_used_pct": 40.0, "temp_c": 55.0, "processes": {"dockerd": 1},
    "disks": {"/": {"used_pct": 60.0, "free_bytes": 20e9}},
}  # fmt: skip


def host_req(**kw: Any) -> Requirement:
    limits = {"max_cpu_pct": 90, "max_mem_pct": 90, "max_disk_pct": 90, "min_disk_free_gb": 5, "max_temp_c": 80,
              "processes": ("dockerd",)} | kw  # fmt: skip
    return Requirement(name="pi", mandatory=True, max_age=AGE, host="lab-pi-1", **limits)


def host(**kw: Any) -> Any:
    base = {"exists": True, "state": HealthState.HEALTHY, "last_seen_at": T0 - 10 * S, "observed_at": T0 - 10 * S,
            "metrics": GOOD_METRICS} | kw  # fmt: skip
    return lambda name: HostEvidence(**base)


@pytest.mark.parametrize(
    ("evidence", "state", "text"),
    [
        ({}, P, "CPU 20%; memory 40%; disk / 60% used; disk / 20 GB free; temperature 55 C; dockerd running"),
        ({"exists": False}, U, "not enrolled"),
        ({"enabled": False}, U, "monitoring disabled"),
        ({"last_seen_at": None}, U, "never reported"),
        ({"state": HealthState.OFFLINE, "last_seen_at": T0 - 600 * S}, F, "offline, last report 10 min ago"),
        ({"observed_at": T0 - 900 * S}, U, "metrics stale"),
        ({"metrics": GOOD_METRICS | {"mem_used_pct": 95.0}}, F, "memory 95% (above 90%)"),
        (
            {"metrics": GOOD_METRICS | {"disks": {"/": {"used_pct": 60.0, "free_bytes": 2e9}}}},
            F,
            "disk / 2 GB free (below 5 GB free)",
        ),
        ({"metrics": GOOD_METRICS | {"processes": {"dockerd": 0}}}, F, "dockerd not running"),
        ({"metrics": GOOD_METRICS | {"processes": {}}}, U, "not reported: process dockerd"),
        ({"metrics": {k: v for k, v in GOOD_METRICS.items() if k != "temp_c"}}, U, "not reported: temperature"),
        (
            {"state": HealthState.DEGRADED, "reasons": [{"check": "swap", "observed": "70%"}]},
            W,
            "CPU 20%; memory 40%; disk / 60% used; disk / 20 GB free; temperature 55 C; dockerd running",
        ),
    ],
)
def test_host_requirements(evidence: dict[str, Any], state: CheckState, text: str) -> None:
    result = evaluate([host_req()], checks(), host(**evidence), T0).results[0]
    assert (result.state, result.observed) == (state, text), result.rationale


def test_changes_between_runs() -> None:
    before = [("a", "PASS"), ("b", "PASS"), ("gone", "PASS")]
    after = [("a", "PASS"), ("b", "FAIL"), ("new", "UNKNOWN")]
    assert changes(before, after) == [
        {"name": "b", "from": "PASS", "to": "FAIL"},
        {"name": "new", "from": None, "to": "UNKNOWN"},
        {"name": "gone", "from": "PASS", "to": None},
    ]


# --- Profile validation ---------------------------------------------------------------------------------------------


def profile(*requirements: dict[str, Any], **kw: Any) -> dict[str, Any]:
    return {"name": "lab", "title": "Lab", "requirements": list(requirements)} | kw


@pytest.mark.parametrize(
    ("definition", "problem"),
    [
        (profile({"name": "a"}), "needs exactly one source"),
        (profile({"name": "a", "check": "x", "host": "y"}), "needs exactly one source"),
        (profile({"name": "a", "check": "x", "field": "version"}), "exactly one of equals or one_of"),
        (profile({"name": "a", "check": "x", "equals": "1"}), "equals and one_of need a field"),
        (profile({"name": "a", "check": "x", "max_cpu_pct": 50}), "host limits"),
        (profile({"name": "a", "host": "h", "field": "f", "equals": "1"}), "field applies to check requirements"),
        (profile({"name": "a", "check": "x"}, {"name": "a", "check": "y"}), "appears twice"),
        (profile({"name": "a", "check": "x", "depends_on": ["b"]}, {"name": "b", "check": "y"}), "listed before it"),
        (profile({"name": "a", "check": "x", "mandatory": False}), "at least one requirement must be mandatory"),
        (profile({"name": "a", "check": "x", "colour": "red"}), "Extra inputs are not permitted"),
        (profile({"name": "a", "check": "x"}, schedule_every_s=30), "schedule_every_s must be 0"),
        (profile({"name": "a", "check": "x"}, max_age_s=5), "max_age_s"),
        (profile(), "requirements"),
        ({"name": "bad name", "title": "t", "requirements": [{"name": "a", "check": "x"}]}, "name"),
    ],
)
def test_profile_validation(definition: dict[str, Any], problem: str) -> None:
    with pytest.raises(ProfileError) as info:
        parse_profile(definition)
    assert problem in str(info.value)


def test_shipped_example_profile_is_valid() -> None:
    definition = parse_profile(json.loads(PROFILE_FILE.read_text()))
    names = [r["name"] for r in definition["requirements"]]
    assert names[:4] == ["bench-reachable", "app-backend", "app-version", "runner-idle"]
    assert all(r.get("remediation") for r in definition["requirements"])
    assert definition["requirements"][2]["equals"] == "v2.4.1"


# --- Runs against the database --------------------------------------------------------------------------------------


def add_check(db: Database, clock: FixedClock, name: str, target: str = "http://127.0.0.1/",
              params: dict[str, Any] | None = None) -> CheckRecord:  # fmt: skip
    with db.connect() as conn:
        return CheckRepository(conn, clock).create(
            name=name, kind="http", target=target, params=normalize_params("http", params or {}), interval_s=60,
            timeout_s=5, host_id=None, actor="test",
        )  # fmt: skip


def record(db: Database, clock: FixedClock, check: CheckRecord, state: CheckState, **captured: str) -> None:
    with db.connect() as conn:
        CheckRepository(conn, clock).record(
            check, CheckOutcome(state, "HTTP 200", "HTTP 200", 5.0, data={"captured": captured}), clock.now()
        )


def save(db: Database, clock: FixedClock, definition: dict[str, Any]) -> None:
    with db.connect() as conn:
        ReadinessRepository(conn, clock).save_profile(parse_profile(definition), "test")


LAB = profile(
    {"name": "api", "check": "api"},
    {"name": "version", "check": "api", "field": "version", "equals": "2", "depends_on": ["api"]},
    {"name": "extra", "check": "extra", "mandatory": False},
)


class TestRuns:
    def test_run_is_stored_explained_and_compared(self, db: Database, clock: FixedClock, settings: Settings) -> None:
        api, extra = add_check(db, clock, "api"), add_check(db, clock, "extra")
        record(db, clock, api, CheckState.PASS, version="2")
        record(db, clock, extra, CheckState.PASS)
        save(db, clock, LAB)
        first = run_profile(db, clock, settings, "lab", "cli", "tester")
        assert first.evaluation.verdict is ReadinessVerdict.READY and first.run.counts["PASS"] == 3
        clock.advance(60 * S)
        record(db, clock, api, CheckState.PASS, version="3")
        second = run_profile(db, clock, settings, "lab", "api", "token:x")
        assert second.run.verdict is ReadinessVerdict.NOT_READY
        with db.connect() as conn:
            repo = ReadinessRepository(conn, clock)
            stored = repo.results(second.run.id)
            assert [(r.name, r.state) for r in stored] == [
                ("api", CheckState.PASS), ("version", CheckState.FAIL), ("extra", CheckState.PASS)
            ]  # fmt: skip
            assert stored[1].observed == "version = 3" and repo.previous_run(second.run).id == first.run.id  # type: ignore[union-attr]
            profile_row = repo.profile_by_name("lab")
        assert profile_row is not None and profile_row.last_verdict is ReadinessVerdict.NOT_READY
        with pytest.raises(ReadinessError):
            run_profile(db, clock, settings, "nope", "cli", "tester")

    def test_refresh_runs_the_referenced_checks_first(self, db: Database, clock: FixedClock, settings: Settings,
                                                      th: str) -> None:  # fmt: skip
        add_check(db, clock, "app-api", th + "/api/v1/version", {"capture": ["version"]})
        save(db, clock, profile({"name": "th", "check": "app-api", "field": "version", "equals": "v2.4.1"}))
        local = settings.model_copy(update={"check_allowlist": "127.0.0.1"})
        assert run_profile(db, clock, local, "lab", "cli", "t").evaluation.verdict is ReadinessVerdict.UNKNOWN
        fresh = run_profile(db, clock, local, "lab", "cli", "t", refresh=True)
        assert fresh.refreshed == {"app-api": "PASS"} and fresh.evaluation.verdict is ReadinessVerdict.READY
        assert fresh.run.refreshed

    def test_scheduled_runs_store_changes_and_an_hourly_heartbeat(self, db: Database, clock: FixedClock) -> None:
        api, extra = add_check(db, clock, "api"), add_check(db, clock, "extra")
        save(db, clock, LAB | {"schedule_every_s": 60})
        api_state = [CheckState.PASS]

        def minute() -> int:  # the checks keep running every minute; the scheduler evaluates
            clock.advance(60 * S)
            record(db, clock, api, api_state[0], version="2")
            record(db, clock, extra, CheckState.PASS)
            return run_scheduled(db, clock)

        assert minute() == 1  # the first evaluation is stored
        assert sum(minute() for _ in range(30)) == 0  # nothing changed for 30 minutes
        api_state[0] = CheckState.FAIL
        assert minute() == 1  # a change is stored at once
        clock.advance(30 * S)
        assert run_scheduled(db, clock) == 0  # not due yet
        assert sum(minute() for _ in range(61)) == 1  # unchanged for an hour: one heartbeat run
        clock.advance(dt.timedelta(hours=2))  # the checks stop producing results
        assert run_scheduled(db, clock) == 1
        with db.connect() as conn:
            repo = ReadinessRepository(conn, clock)
            lab = repo.profile_by_name("lab")
            assert lab is not None and lab.last_verdict is ReadinessVerdict.UNKNOWN  # stale evidence, not NOT_READY
            assert [r.trigger for r in repo.runs(lab.id)] == ["schedule"] * 4

    def test_retention_keeps_each_profiles_latest_run(
        self, db: Database, clock: FixedClock, settings: Settings
    ) -> None:
        add_check(db, clock, "api")
        save(db, clock, LAB)
        for _ in range(3):
            run_profile(db, clock, settings, "lab", "cli", "t")
        clock.advance(dt.timedelta(days=120))
        run_retention(db, clock, settings)
        with db.connect() as conn:
            repo = ReadinessRepository(conn, clock)
            lab = repo.profile_by_name("lab")
            assert lab is not None and len(repo.runs(lab.id)) == 1 and repo.results(repo.runs(lab.id)[0].id)

    def test_update_keeps_history_and_remove_deletes_it(self, db: Database, clock: FixedClock,
                                                        settings: Settings) -> None:  # fmt: skip
        add_check(db, clock, "api")
        save(db, clock, LAB)
        run_profile(db, clock, settings, "lab", "cli", "t")
        save(db, clock, LAB | {"title": "Lab v2"})
        second = run_profile(db, clock, settings, "lab", "cli", "t")
        with db.connect() as conn:
            repo = ReadinessRepository(conn, clock)
            runs = repo.runs(second.profile.id)
            assert len(runs) == 2 and runs[0].definition_sha != runs[1].definition_sha
            with pytest.raises(ReadinessError, match="already exists"):
                repo.save_profile(parse_profile(LAB), "t", create_only=True)
            repo.remove_profile("lab", "t")
            assert repo.profiles() == [] and conn.execute("SELECT count(*) FROM readiness_results").fetchone()[0] == 0


# --- HTTP capture ---------------------------------------------------------------------------------------------------


class _TH(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = {"/api/v1/version": {"version": "v2.4.1", "build": "a1b2c3d", "nested": {"a": 1}},
                "/api/v1/runner/status": {"state": "idle"}}.get(self.path)  # fmt: skip
        data = json.dumps(body).encode() if body else b"<html>"
        self.send_response(200 if body else 404)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def th() -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _TH)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_http_capture(th: str) -> None:
    out = http_check.run(th + "/api/v1/version", normalize_params("http", {"capture": ["version", "nested.a", "x"]}), 5)
    assert out.data["captured"] == {"version": "v2.4.1", "nested.a": "1"}
    assert out.observed.endswith("; version=v2.4.1, nested.a=1")
    assert http_check.capture_fields(b"not json", ["a"]) == {}
    for bad in (["a b"], [], ["x"] * 6, "version"):
        with pytest.raises(ValueError):
            normalize_params("http", {"capture": bad})


# --- API, device summary, CLI ---------------------------------------------------------------------------------------


def test_readiness_api(app_client: TestClient, db: Database, clock: FixedClock, admin_token: str,
                       device_token: str) -> None:  # fmt: skip
    api = add_check(db, clock, "api")
    record(db, clock, api, CheckState.PASS, version="2")
    h = bearer(admin_token)
    assert app_client.get("/api/v1/readiness/profiles", headers=bearer(device_token)).status_code == 403
    assert app_client.put("/api/v1/readiness/profiles/lab", json=LAB, headers=bearer(device_token)).status_code == 403
    bad = app_client.put("/api/v1/readiness/profiles/lab", json=profile({"name": "a"}), headers=h)
    assert bad.status_code == 422 and "needs exactly one source" in bad.json()["error"]["message"]
    mismatch = app_client.put("/api/v1/readiness/profiles/other", json=LAB, headers=h)
    assert mismatch.status_code == 422
    created = app_client.put("/api/v1/readiness/profiles/lab", json=LAB, headers=h).json()
    assert created["created"] is True and created["unresolved"] == ["check extra (requirement extra)"]
    assert app_client.put("/api/v1/readiness/profiles/lab", json=LAB, headers=h).json()["created"] is False
    run = app_client.post("/api/v1/readiness/profiles/lab/run", json={}, headers=h).json()
    assert run["verdict"] == "READY_WITH_WARNINGS" and run["changes"] == [] and run["previous"] is None
    assert [r["state"] for r in run["results"]] == ["PASS", "PASS", "UNKNOWN"]
    assert run["results"][2]["remediation"] and run["results"][0]["remediation"] is None
    record(db, clock, api, CheckState.FAIL)
    second = app_client.post("/api/v1/readiness/profiles/lab/run", headers=h).json()
    assert second["verdict"] == "NOT_READY" and second["previous"]["id"] == run["id"]
    assert {"name": "api", "from": "PASS", "to": "FAIL"} in second["changes"]
    listing = app_client.get("/api/v1/readiness/profiles", headers=h).json()["profiles"]
    assert [(p["name"], p["last_verdict"], p["requirements"]) for p in listing] == [("lab", "NOT_READY", 3)]
    detail = app_client.get("/api/v1/readiness/profiles/lab", headers=h).json()
    assert detail["latest_run"]["id"] == second["id"] and len(detail["history"]) == 2
    assert app_client.get(f"/api/v1/readiness/runs/{run['id']}", headers=h).json()["verdict"] == "READY_WITH_WARNINGS"
    assert app_client.get("/api/v1/readiness/runs/9999", headers=h).status_code == 404
    assert app_client.get("/api/v1/readiness/profiles/nope", headers=h).status_code == 404
    assert app_client.post("/api/v1/readiness/profiles/nope/run", headers=h).status_code == 404
    assert app_client.post("/api/v1/readiness/profiles/lab/run", json={"x": 1}, headers=h).status_code == 422
    summary = app_client.get("/api/v1/device/summary", headers=bearer(device_token)).json()
    assert summary["readiness"] == [
        {"name": "lab", "title": "Lab", "verdict": "NOT_READY", "at": "2026-11-24T10:00:00Z"}
    ]
    # Console v3 (ADR-0022): every profile counted by verdict, for Home's READY x/y.
    assert summary["readiness_counts"] == {"total": 1, "ready": 0, "warnings": 0, "not_ready": 1, "unknown": 0}


def test_device_summary_does_not_show_an_old_scheduled_verdict(
    app_client: TestClient, db: Database, clock: FixedClock, device_token: str
) -> None:
    api = add_check(db, clock, "api")
    record(db, clock, api, CheckState.PASS, version="2")
    save(db, clock, LAB | {"schedule_every_s": 60})
    run_scheduled(db, clock)
    assert (
        app_client.get("/api/v1/device/summary", headers=bearer(device_token)).json()["readiness"][0]["verdict"]
        == "READY_WITH_WARNINGS"
    )
    clock.advance(200 * S)  # more than 3 schedule periods without an evaluation (scheduler stopped)
    assert (
        app_client.get("/api/v1/device/summary", headers=bearer(device_token)).json()["readiness"][0]["verdict"]
        == "UNKNOWN"
    )
    counts = app_client.get("/api/v1/device/summary", headers=bearer(device_token)).json()["readiness_counts"]
    assert counts == {"total": 1, "ready": 0, "warnings": 0, "not_ready": 0, "unknown": 1}  # counted as shown


@pytest.fixture
def cli_env(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> list[str]:
    env = tmp_path / "sentinel.env"
    env.write_text(f"SENTINEL_DATA_DIR={tmp_path / 'data'}\nSENTINEL_CHECK_ALLOWLIST=127.0.0.1\n")
    env.chmod(0o600)
    args = ["--env-file", str(env)]
    assert cli.main([*args, "db", "migrate"]) == 0
    capsys.readouterr()
    return args


def run_cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def test_cli_readiness(capsys: pytest.CaptureFixture[str], cli_env: list[str], tmp_path: Path, th: str) -> None:
    for name, path in (("app-api", "/api/v1/version"), ("app-runner", "/api/v1/runner/status")):
        field = "version" if name == "app-api" else "state"
        assert run_cli(capsys, *cli_env, "check", "add", "--name", name, "--kind", "http", "--target", th + path,
                       "--capture", field)[0] == 0  # fmt: skip
    definition = profile(
        {"name": "app-api", "check": "app-api", "field": "version", "equals": "v2.4.1"},
        {"name": "runner", "check": "app-runner", "field": "state", "one_of": ["idle"], "depends_on": ["app-api"]},
        {"name": "pi", "host": "lab-pi-1", "mandatory": False, "max_disk_pct": 90},
    )
    file = tmp_path / "lab.json"
    file.write_text(json.dumps(definition))
    code, out, _ = run_cli(capsys, *cli_env, "readiness", "add", "--file", str(file))
    assert code == 0 and "added readiness profile lab (3 requirements" in out and "host lab-pi-1" in out
    assert run_cli(capsys, *cli_env, "readiness", "add", "--file", str(file))[0] == 1  # exists
    code, out, _ = run_cli(capsys, *cli_env, "readiness", "run", "lab")
    assert code == 3 and out.startswith("lab: UNKNOWN")  # the checks have not run yet
    code, out, _ = run_cli(capsys, *cli_env, "readiness", "run", "lab", "--refresh")
    assert code == 0 and out.startswith("lab: READY_WITH_WARNINGS") and "checks re-run first" in out
    assert "UNKNOWN  pi" in out and "fix: enroll it" in out and "changes since run 1" in out
    code, out, _ = run_cli(capsys, *cli_env, "readiness", "list")
    assert code == 0 and "READY_WITH_WARNINGS" in out and "on demand" in out
    code, out, _ = run_cli(capsys, *cli_env, "readiness", "show", "lab", "--run", "1")
    assert code == 0 and "lab: UNKNOWN  (run 1" in out and "recent runs: 2 READY_WITH_WARNINGS, 1 UNKNOWN" in out
    code, out, _ = run_cli(capsys, *cli_env, "readiness", "export", "lab")
    assert code == 0 and json.loads(out)["requirements"][1]["one_of"] == ["idle"]
    file.write_text(json.dumps(definition | {"requirements": [{"name": "a"}]}))
    code, _, err = run_cli(capsys, *cli_env, "readiness", "update", "--file", str(file))
    assert code == 2 and "requirements.0: needs exactly one source" in err
    file.write_text("{not json")
    assert run_cli(capsys, *cli_env, "readiness", "update", "--file", str(file))[0] == 2
    assert "removed readiness profile lab" in run_cli(capsys, *cli_env, "readiness", "remove", "lab")[1]
    assert run_cli(capsys, *cli_env, "readiness", "run", "lab")[0] == 1
    assert run_cli(capsys, *cli_env, "readiness", "list")[1] == "no readiness profiles\n"


def test_profiles_worst_first() -> None:
    """The board lists a few profiles and Home shows the first: those needing attention come first (2026-11-26)."""
    from types import SimpleNamespace

    from infra_sentinel.db.repositories.readiness import profiles_worst_first
    from infra_sentinel.domain.states import ReadinessVerdict

    def p(name: str, verdict: str | None) -> Any:
        return SimpleNamespace(name=name, last_verdict=ReadinessVerdict(verdict) if verdict else None)

    ordered = profiles_worst_first([p("a", "READY"), p("b", "NOT_READY"), p("c", None), p("d", "READY_WITH_WARNINGS"),
                                    p("e", "UNKNOWN")])  # fmt: skip
    assert [x.name for x in ordered] == ["b", "c", "e", "d", "a"]
