"""S3: incident rules (sustained windows, hysteresis, flapping, missing data), the incident engine and its
persistence, host value hysteresis, notifications (routing, quiet hours, cooldown, relevance, reminders, retries,
bounded queue, webhook and Telegram against loopback mocks), the API, the device summary, self-health and the CLI.
"""

from __future__ import annotations

import datetime as dt
import http.server
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import infra_sentinel.cli as cli
import infra_sentinel.db.repositories.notifications as notifications_repo
from conftest import T0, bearer
from infra_sentinel.checks import CheckOutcome, normalize_params
from infra_sentinel.clock import FixedClock
from infra_sentinel.config import ConfigError, Settings, load_settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.migrate import load_migrations
from infra_sentinel.db.repositories.checks import CheckRecord, CheckRepository
from infra_sentinel.db.repositories.hosts import HostRepository
from infra_sentinel.db.repositories.incidents import IncidentError, IncidentRecord, IncidentRepository
from infra_sentinel.db.repositories.notifications import NotificationRepository
from infra_sentinel.domain.hosts import HostPolicy, assess_host
from infra_sentinel.domain.incidents import Action, IncidentPolicy, IncidentView, Tracking, decide, track
from infra_sentinel.domain.states import CheckState, HealthState, Severity
from infra_sentinel.incidents import IncidentChange, evaluate_incidents
from infra_sentinel.monitor import run_retention
from infra_sentinel.notifier import MAX_ATTEMPTS, Notifier, NotifyPolicy
from infra_sentinel.notify import (
    ChannelConfigError,
    DeliveryError,
    Told,
    format_message,
    normalize_channel,
    parse_quiet_hours,
    quiet_until,
    relevance,
    told_from,
)
from infra_sentinel.notify import telegram as telegram_channel
from infra_sentinel.selfhealth import check_self

S = dt.timedelta(seconds=1)
POLICY = IncidentPolicy()  # critical 60 s, warning 300 s, no data 600 s, resolve 120 s, reopen 900 s
H, D, C, OFF, U = (HealthState.HEALTHY, HealthState.DEGRADED, HealthState.CRITICAL, HealthState.OFFLINE,
                 HealthState.UNKNOWN)  # fmt: skip


# --- Pure rules -----------------------------------------------------------------------------------------------------


def run_rules(states: list[tuple[int, HealthState]], policy: IncidentPolicy = POLICY) -> list[tuple[int, Action]]:
    """Feed (second, state) observations through track/decide like the engine does; return the actions taken."""
    tracking = Tracking()
    incident: IncidentView | None = None
    taken: list[tuple[int, Action]] = []
    for second, state in states:
        now = T0 + second * S
        tracking = track(tracking, state, now)
        decision = decide(tracking, state, incident, now, policy)
        if decision.action in (Action.OPEN, Action.REOPEN):
            assert decision.severity is not None
            incident = IncidentView("inc_00000001", True, decision.severity, None)
        elif decision.action is Action.ESCALATE:
            assert incident is not None
            incident = IncidentView(incident.id, True, Severity.CRITICAL, None)
        elif decision.action is Action.RESOLVE:
            assert incident is not None
            incident = IncidentView(incident.id, False, incident.severity, now)
        if decision.action not in (Action.NONE, Action.OBSERVE):
            taken.append((second, decision.action))
    return taken


def every(seconds: range, state: HealthState) -> list[tuple[int, HealthState]]:
    return [(s, state) for s in seconds]


class TestRules:
    def test_critical_opens_after_the_window_exactly_once(self) -> None:
        assert run_rules(every(range(0, 600, 10), C)) == [(60, Action.OPEN)]

    def test_brief_failures_open_nothing(self) -> None:
        states = every(range(0, 50, 10), C) + every(range(50, 200, 10), H) + every(range(200, 250, 10), OFF)
        assert run_rules(states) == []

    def test_warning_needs_the_longer_window(self) -> None:
        assert run_rules(every(range(0, 600, 10), D)) == [(300, Action.OPEN)]

    def test_flapping_between_warning_and_critical_counts_as_bad(self) -> None:
        states = [(s, C if (s // 10) % 2 else D) for s in range(0, 400, 10)]
        assert run_rules(states) == [(300, Action.OPEN)]

    def test_escalation_needs_sustained_critical_and_severity_never_drops(self) -> None:
        states = every(range(0, 310, 10), D) + every(range(310, 400, 10), C) + every(range(400, 600, 10), D)
        assert run_rules(states) == [(300, Action.OPEN), (370, Action.ESCALATE)]

    def test_recovery_needs_sustained_health(self) -> None:
        states = every(range(0, 100, 10), C) + every(range(100, 200, 10), H) + every(range(200, 260, 10), C)
        states += every(range(260, 500, 10), H)
        # opens at 60; 100 s of health is not enough (120 needed); bad again; resolves 120 s into the final recovery
        assert run_rules(states) == [(60, Action.OPEN), (380, Action.RESOLVE)]

    def test_unknown_never_resolves_and_does_not_end_a_bad_streak(self) -> None:
        states = every(range(0, 100, 10), C) + every(range(100, 2000, 10), U)
        assert run_rules(states) == [(60, Action.OPEN)]
        # bad for 40 s, unknown for 40 s, bad again: the streak continues, so it opens 60 s after it began
        states = every(range(0, 40, 10), C) + every(range(40, 80, 10), U) + every(range(80, 200, 10), C)
        assert run_rules(states) == [(80, Action.OPEN)]

    def test_opening_needs_current_evidence(self) -> None:
        # critical for 50 s, then no data: the 60 s window passes during the gap, but nothing confirms the failure
        states = every(range(0, 50, 10), C) + every(range(50, 400, 10), U)
        assert run_rules(states) == []

    def test_missing_data_opens_a_warning_after_its_window(self) -> None:
        tracking, incident, opened = Tracking(), None, None
        for second in range(0, 700, 10):
            now = T0 + second * S
            tracking = track(tracking, U, now)
            decision = decide(tracking, U, incident, now, POLICY)
            if decision.action is Action.OPEN:
                opened = (second, decision.severity, decision.no_data)
                break
        assert opened == (600, Severity.WARNING, True)

    def test_return_soon_after_recovery_reopens_later_is_new(self) -> None:
        resolved = IncidentView("inc_00000001", False, Severity.CRITICAL, T0)
        bad = Tracking(bad_since=T0 + 100 * S, critical_since=T0 + 100 * S)
        soon = decide(bad, C, resolved, T0 + 200 * S, POLICY)
        assert (soon.action, soon.severity) == (Action.REOPEN, Severity.CRITICAL)
        later = Tracking(bad_since=T0 + 1000 * S, critical_since=T0 + 1000 * S)
        assert decide(later, C, resolved, T0 + 1100 * S, POLICY).action is Action.OPEN

    def test_flapping_service_gives_one_incident_and_bounded_transitions(self) -> None:
        # 2 minutes failing, 3 minutes healthy, for an hour: one incident, opened once, then reopened, never duplicated
        states = []
        for cycle in range(12):
            base = cycle * 300
            states += every(range(base, base + 120, 10), C) + every(range(base + 120, base + 300, 10), H)
        actions = run_rules(states)
        assert actions[0] == (60, Action.OPEN)
        assert all(a in (Action.RESOLVE, Action.REOPEN) for _, a in actions[1:])
        assert sum(1 for _, a in actions if a is Action.OPEN) == 1

    def test_one_observation_held_for_long_never_opens(self) -> None:
        # A check that failed once keeps its CRITICAL state until its next run: that is one piece of evidence,
        # however long it is held (the production case that motivated evidence-time windows).
        tracking, observed = Tracking(), T0
        for second in range(0, 600, 10):
            tracking = track(tracking, C, observed)
            assert decide(tracking, C, None, T0 + second * S, POLICY, evidence_at=observed).action is Action.NONE
        second_failure = T0 + 60 * S
        tracking = track(tracking, C, second_failure)
        assert decide(tracking, C, None, T0 + 600 * S, POLICY, evidence_at=second_failure).action is Action.OPEN

    def test_policy_validation(self) -> None:
        with pytest.raises(ValueError):
            IncidentPolicy(critical_after=-S)
        with pytest.raises(ValueError):
            IncidentPolicy(no_data_after=30 * S)


class TestHostHysteresis:
    def test_level_holds_until_below_the_margin(self) -> None:
        policy = HostPolicy()
        now = T0

        def level(cpu: float, previous: dict[str, HealthState] | None = None) -> tuple[HealthState, str]:
            a = assess_host(now, now, now, {"cpu_used_pct": cpu}, [], policy, previous)
            return a.state, a.reasons[0].expected if a.reasons else ""

        assert level(84.0) == (H, "")
        assert level(86.0) == (D, "< 85%")
        assert level(82.0, {"cpu": D}) == (D, "< 80% to clear")
        assert level(79.0, {"cpu": D}) == (H, "")
        assert level(92.0, {"cpu": C}) == (C, "< 90% to clear")
        assert level(89.0, {"cpu": C}) == (D, "< 80% to clear")
        assert level(92.0, {"cpu": D}) == (D, "< 80% to clear")
        assert level(96.0, {"cpu": D})[0] is C


# --- Engine against the database ------------------------------------------------------------------------------------


def add_check(db: Database, clock: FixedClock, name: str = "svc", target: str = "http://127.0.0.1/") -> CheckRecord:
    with db.connect() as conn:
        return CheckRepository(conn, clock).create(
            name=name, kind="http", target=target, params=normalize_params("http", {}),
            interval_s=60, timeout_s=5, host_id=None, actor="test",
        )  # fmt: skip


# The outcome each check currently produces: run_for() records it again on every tick, as if the check ran then.
CURRENT: dict[tuple[str, str], tuple[CheckState, str]] = {}


def result(db: Database, clock: FixedClock, check: CheckRecord, state: CheckState, observed: str = "HTTP 503") -> None:
    CURRENT[(str(db.path), check.id)] = (state, observed)
    with db.connect() as conn:
        CheckRepository(conn, clock).record(check, CheckOutcome(state, observed, "HTTP 200"), clock.now())


def rerun_checks(db: Database, clock: FixedClock) -> None:
    with db.connect() as conn:
        repo = CheckRepository(conn, clock)
        for (path, check_id), (state, observed) in list(CURRENT.items()):
            check = repo.get(check_id) if path == str(db.path) else None
            if check is not None and check.enabled:
                repo.record(check, CheckOutcome(state, observed, "HTTP 200"), clock.now())


def active(db: Database, clock: FixedClock) -> list[IncidentRecord]:
    with db.connect() as conn:
        return IncidentRepository(conn, clock).active()


def events_of(db: Database, clock: FixedClock, incident_id: str) -> list[str]:
    with db.connect() as conn:
        return [e.event for e in reversed(IncidentRepository(conn, clock).events(incident_id))]


def run_for(db: Database, clock: FixedClock, seconds: int, each: Callable[[], None] | None = None,
            policy: IncidentPolicy = POLICY, rerun: bool = True) -> list[IncidentChange]:  # fmt: skip
    """Advance the clock in 10 s ticks; on each, checks produce a fresh result (unless `rerun` is False), `each`
    runs, and incidents are evaluated."""
    changes: list[IncidentChange] = []
    for _ in range(seconds // 10):
        clock.advance(10 * S)
        if rerun:
            rerun_checks(db, clock)
        if each:
            each()
        changes += evaluate_incidents(db, clock, policy)
    return changes


class TestEngine:
    def test_sustained_failure_opens_exactly_one_incident(self, db: Database, clock: FixedClock) -> None:
        check = add_check(db, clock)
        result(db, clock, check, CheckState.FAIL)
        changes = run_for(db, clock, 600, lambda: result(db, clock, check, CheckState.FAIL))
        assert [(c.event, c.incident.severity) for c in changes] == [("opened", Severity.CRITICAL)]
        [incident] = active(db, clock)
        assert incident.title == "svc failing" and "HTTP 503" in incident.summary
        assert incident.key == f"check:{check.id}" and incident.started_at == "2026-11-24T10:00:10Z"
        with db.connect() as conn:
            assert conn.execute("SELECT count(*) FROM incidents").fetchone()[0] == 1

    def test_a_single_failed_run_never_opens_an_incident(self, db: Database, clock: FixedClock) -> None:
        check = add_check(db, clock)
        result(db, clock, check, CheckState.FAIL)
        assert run_for(db, clock, 300, rerun=False) == []  # one result, held for 5 minutes
        result(db, clock, check, CheckState.PASS)
        assert run_for(db, clock, 60, rerun=False) == []
        result(db, clock, check, CheckState.FAIL)
        assert run_for(db, clock, 60, rerun=False) == []  # observed by the engine, held until the next run
        result(db, clock, check, CheckState.FAIL)  # confirmed by the next run, 60 s later
        assert [c.event for c in run_for(db, clock, 10, rerun=False)] == ["opened"]

    def test_recovery_resolves_and_acknowledgement_persists(self, db: Database, clock: FixedClock) -> None:
        check = add_check(db, clock)
        result(db, clock, check, CheckState.FAIL)
        run_for(db, clock, 120)
        [incident] = active(db, clock)
        with db.connect() as conn:
            acked, changed = IncidentRepository(conn, clock).acknowledge(incident.id, "cli:tester", "looking")
        assert changed and acked.acknowledged_by == "cli:tester" and acked.ack_note == "looking"
        result(db, clock, check, CheckState.PASS, "HTTP 200")
        changes = run_for(db, clock, 200)
        assert [c.event for c in changes] == ["resolved"]
        with db.connect() as conn:
            done = IncidentRepository(conn, clock).get(incident.id)
            with pytest.raises(IncidentError, match="already resolved"):
                IncidentRepository(conn, clock).acknowledge(incident.id, "cli:tester", None)
        assert done is not None and done.status == "RESOLVED" and done.acknowledged_at is not None
        assert done.resolution == "recovered: HEALTHY for at least 120 s" and done.current_state is H
        assert events_of(db, clock, incident.id) == ["opened", "acknowledged", "resolved"]

    def test_state_survives_a_restart(self, db: Database, clock: FixedClock, settings: Settings) -> None:
        check = add_check(db, clock)
        result(db, clock, check, CheckState.FAIL)
        run_for(db, clock, 40)  # 40 s into the 60 s window
        reopened_db = Database(settings.db_path)  # a new process: only the database carries over
        changes = run_for(reopened_db, clock, 30)
        assert [c.event for c in changes] == ["opened"]  # the window continued from the tracked start
        changes = run_for(Database(settings.db_path), clock, 300)
        assert changes == [] and len(active(db, clock)) == 1

    def test_one_active_incident_per_resource_is_enforced_by_the_database(
        self, db: Database, clock: FixedClock
    ) -> None:
        check = add_check(db, clock)
        result(db, clock, check, CheckState.FAIL)
        run_for(db, clock, 70)
        [incident] = active(db, clock)
        with db.connect() as conn, pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO incidents (id, key, resource_kind, resource_id, resource_name, severity, status, title,"
                " summary, current_state, started_at, opened_at, last_observed_at, updated_at) VALUES"
                " ('inc_0000dead', ?, 'check', 'x', 'x', 'CRITICAL', 'ACTIVE', 't', 's', 'CRITICAL',"
                " 'a', 'a', 'a', 'a')",
                (incident.key,),
            )

    def test_reopen_after_quick_return(self, db: Database, clock: FixedClock) -> None:
        check = add_check(db, clock)
        result(db, clock, check, CheckState.FAIL)
        run_for(db, clock, 70)
        result(db, clock, check, CheckState.PASS)
        run_for(db, clock, 130)
        result(db, clock, check, CheckState.FAIL)
        changes = run_for(db, clock, 70)
        assert [c.event for c in changes] == ["reopened"]
        [incident] = active(db, clock)
        assert incident.reopen_count == 1 and incident.acknowledged_at is None
        assert events_of(db, clock, incident.id) == ["opened", "resolved", "reopened"]

    def test_escalation_and_warning_for_degraded(self, db: Database, clock: FixedClock) -> None:
        check = add_check(db, clock)
        result(db, clock, check, CheckState.WARN, "HTTP 200 in 1500 ms")
        changes = run_for(db, clock, 310)
        assert [(c.event, c.incident.severity, c.incident.title) for c in changes] == [
            ("opened", Severity.WARNING, "svc degraded")
        ]
        result(db, clock, check, CheckState.FAIL)
        changes = run_for(db, clock, 70)
        # The title follows the problem (2026-11-26): the escalation is announced as "failing", not "degraded".
        assert [(c.event, c.incident.severity, c.incident.title) for c in changes] == [
            ("escalated", Severity.CRITICAL, "svc failing")
        ]
        assert "retitled" in events_of(db, clock, changes[0].incident.id)

    def test_a_no_data_incident_takes_the_problem_found_when_data_returns(
        self, db: Database, clock: FixedClock
    ) -> None:
        """Seen on 2026-11-26: a host enrolled before its agent ran was "no current data"; its first reports showed
        another problem, and the escalation still said "no current data" (the board said it had stopped reporting)."""
        check = add_check(db, clock)
        changes = run_for(db, clock, 620, rerun=False)  # never a result: UNKNOWN, then the no-data WARNING
        assert [(c.event, c.incident.title) for c in changes] == [("opened", "svc: no current data")]
        result(db, clock, check, CheckState.FAIL)
        changes = run_for(db, clock, 70)
        assert [(c.event, c.incident.title) for c in changes] == [("escalated", "svc failing")]
        result(db, clock, check, CheckState.PASS, "HTTP 200")
        changes = run_for(db, clock, 130)
        assert [(c.event, c.incident.title) for c in changes] == [("resolved", "svc failing")]  # kept on recovery

    def test_disabled_or_removed_resources_resolve(self, db: Database, clock: FixedClock) -> None:
        a, b = add_check(db, clock, "a"), add_check(db, clock, "b")
        result(db, clock, a, CheckState.FAIL)
        result(db, clock, b, CheckState.FAIL)
        run_for(db, clock, 70)
        assert len(active(db, clock)) == 2
        with db.connect() as conn:
            CheckRepository(conn, clock).set_enabled("a", False, "test")
            CheckRepository(conn, clock).remove("b", "test")
        changes = run_for(db, clock, 10)
        assert sorted(c.event for c in changes) == ["resolved", "resolved"] and active(db, clock) == []
        with db.connect() as conn:  # only the vantage point (sentinel:network) is still tracked
            assert [r[0] for r in conn.execute("SELECT key FROM incident_tracking")] == ["sentinel:network"]

    def test_hosts_offline_and_never_reporting(self, db: Database, clock: FixedClock) -> None:
        with db.connect() as conn:
            hosts = HostRepository(conn, clock)
            down, _ = hosts.create("lab-pi-1", "", "test")
            hosts.create("ghost", "", "test")  # never reports: UNKNOWN
            hosts.set_state(down, OFF, [{"check": "heartbeat", "level": "OFFLINE", "observed": "no report for 130 s",
                                       "expected": "a report at least every 120 s"}], "offline")  # fmt: skip
        changes = run_for(db, clock, 620)  # the no-data window (600 s) counts from the first evaluation
        got = {(c.incident.title, c.incident.severity) for c in changes}
        assert got == {("lab-pi-1 OFFLINE", Severity.CRITICAL), ("ghost: no current data", Severity.WARNING)}
        offline = next(i for i in active(db, clock) if i.resource_name == "lab-pi-1")
        assert offline.summary == "heartbeat no report for 130 s (expected a report at least every 120 s)"


class TestObserverGate:
    def test_pure_rules(self) -> None:
        from infra_sentinel.domain.incidents import corroborated, vantage_state

        at = {"a": T0 + 100 * S, "b": T0 + 50 * S}
        assert corroborated("a", T0 + 40 * S, at) and not corroborated("a", T0 + 60 * S, at)
        assert corroborated("a", T0 + 60 * S, {"a": T0}) and corroborated("a", None, at)  # nothing to compare with
        assert vantage_state({"a": C, "b": OFF}, at) is D
        assert vantage_state({"a": C, "b": H}, at) is H
        assert vantage_state({"a": C, "b": U}, at) is D  # missing data is not an answer
        assert vantage_state({"a": C, "b": C}, {"a": T0}) is H  # fewer than two ever answered: not assessed
        assert vantage_state({"a": U, "b": U}, at) is H  # nothing failing

    def lab(self, db: Database, clock: FixedClock) -> list[CheckRecord]:
        checks = [add_check(db, clock, n, f"http://192.0.2.{i}/") for i, n in enumerate(("pi1", "build", "board"), 1)]
        loopback = add_check(db, clock, "local-api")
        for c in [*checks, loopback]:
            result(db, clock, c, CheckState.PASS, "HTTP 200")
        run_for(db, clock, 60)
        return checks

    def test_sentinel_off_the_network_blames_nobody_but_itself(self, db: Database, clock: FixedClock) -> None:
        # Replays the first production night: every lab target failed for hours, only loopback passed.
        checks = self.lab(db, clock)
        for c in checks:
            result(db, clock, c, CheckState.FAIL, "no response: [Errno 65] No route to host")
        changes = run_for(db, clock, 3 * 3600)
        assert [(c.event, c.incident.title, c.incident.severity) for c in changes] == [
            ("opened", "Sentinel cannot reach any monitored target", Severity.WARNING)
        ]
        [vantage] = active(db, clock)
        assert vantage.resource_kind == "sentinel" and "none of the 3 remote targets answered" in vantage.summary
        for c in checks:
            result(db, clock, c, CheckState.PASS, "HTTP 200")
        changes = run_for(db, clock, 300)
        assert [(c.event, c.incident.title) for c in changes] == [
            ("resolved", "Sentinel cannot reach any monitored target")
        ]
        assert active(db, clock) == []

    def test_one_target_failing_while_others_answer_is_blamed(self, db: Database, clock: FixedClock) -> None:
        pi1, *_ = self.lab(db, clock)
        result(db, clock, pi1, CheckState.FAIL)
        changes = run_for(db, clock, 120)
        assert [(c.event, c.incident.title) for c in changes] == [("opened", "pi1 failing")]

    def test_target_that_died_during_an_outage_is_blamed_once_the_network_is_back(
        self, db: Database, clock: FixedClock
    ) -> None:
        pi1, build, board = self.lab(db, clock)
        for c in (pi1, build, board):
            result(db, clock, c, CheckState.FAIL)
        run_for(db, clock, 900)
        for c in (build, board):
            result(db, clock, c, CheckState.PASS, "HTTP 200")
        changes = run_for(db, clock, 300)
        assert sorted((c.event, c.incident.title) for c in changes) == [
            ("opened", "pi1 failing"),
            ("resolved", "Sentinel cannot reach any monitored target"),
        ]
        th35_incident = next(i for i in active(db, clock) if i.resource_name == "pi1")
        assert th35_incident.started_at == "2026-11-24T10:01:10Z"  # when its trouble really began

    def test_a_single_remote_target_is_judged_alone(self, db: Database, clock: FixedClock) -> None:
        only = add_check(db, clock, "only", "http://192.0.2.9/")
        result(db, clock, only, CheckState.PASS, "HTTP 200")
        run_for(db, clock, 30)
        result(db, clock, only, CheckState.FAIL)
        assert [c.incident.title for c in run_for(db, clock, 120)] == ["only failing"]

    def test_targets_that_never_answered_do_not_block_others(self, db: Database, clock: FixedClock) -> None:
        with db.connect() as conn:
            HostRepository(conn, clock).create("never-reported", "", "test")
        pi1, *_ = self.lab(db, clock)
        result(db, clock, pi1, CheckState.FAIL)
        titles = {c.incident.title for c in run_for(db, clock, 700)}
        assert "pi1 failing" in titles and "Sentinel cannot reach any monitored target" not in titles


# --- Notifications: pure parts --------------------------------------------------------------------------------------


class TestNotifyPure:
    def test_channel_validation(self, tmp_path: Path) -> None:
        assert normalize_channel("webhook", {"url": "https://hooks.example/x"}) == {"url": "https://hooks.example/x"}
        assert normalize_channel("telegram", {"chat_id": "-1001234", "credential_file": "/x/t"}) == {
            "chat_id": "-1001234", "credential_file": "/x/t"}  # fmt: skip
        bad = [
            ("webhook", {"url": "ftp://x/"}),
            ("webhook", {"url": "https://user:pw@x/"}),
            ("webhook", {"url": "https://x/#frag"}),
            ("webhook", {"url": "https://x/", "chat_id": "1"}),
            ("telegram", {"chat_id": "12"}),  # no credential file
            ("telegram", {"chat_id": "abc", "credential_file": "/x"}),
            ("telegram", {"chat_id": "1", "credential_file": "relative"}),
            ("sms", {}),
        ]
        for kind, params in bad:
            with pytest.raises(ChannelConfigError):
                normalize_channel(kind, params)

    def test_quiet_hours(self) -> None:
        assert parse_quiet_hours("") is None
        window = parse_quiet_hours("22:00-07:00")
        for bad in ("22-07", "25:00-07:00", "07:00-07:00", "x"):
            with pytest.raises(ValueError):
                parse_quiet_hours(bad)
        at = dt.datetime(2026, 11, 24, 23, 30, tzinfo=dt.UTC)
        assert quiet_until(at, window, dt.UTC) == dt.datetime(2026, 11, 25, 7, 0, tzinfo=dt.UTC)
        assert quiet_until(at.replace(hour=6), window, dt.UTC) == at.replace(hour=7, minute=0)
        assert quiet_until(at.replace(hour=12), window, dt.UTC) is None
        day = parse_quiet_hours("12:00-13:00")
        assert quiet_until(at.replace(hour=12, minute=5), day, dt.UTC) == at.replace(hour=13, minute=0)

    def test_settings_validate_quiet_hours_and_reminders(self, tmp_path: Path) -> None:
        for bad in ({"notify_quiet_hours": "late"}, {"notify_remind_every_s": 60}):
            with pytest.raises(ConfigError):
                load_settings(tmp_path / "absent.env", data_dir=tmp_path, **bad)
        assert load_settings(tmp_path / "absent.env", data_dir=tmp_path, notify_remind_every_s=0).settings

    def test_told_and_relevance(self) -> None:
        told = told_from([("opened", "WARNING", "a"), ("escalated", "CRITICAL", "b"), ("reminder", "CRITICAL", "c")])
        assert told == Told(True, Severity.CRITICAL, "c", 1)
        assert told_from([("opened", "CRITICAL", "a"), ("resolved", "CRITICAL", "b")]) == Told(False, None, "b", 0)

        class Inc:
            def __init__(self, active: bool, acked: bool = False, sev: Severity = Severity.CRITICAL) -> None:
                self.active, self.severity = active, sev
                self.acknowledged_at = "x" if acked else None

        assert relevance("opened", "CRITICAL", Inc(True), Told()) is None
        assert relevance("opened", "CRITICAL", Inc(False), Told()) == "resolved before it was sent"
        assert relevance("opened", "WARNING", Inc(True), Told(True, Severity.CRITICAL)) == "already notified"
        assert relevance("reopened", "CRITICAL", Inc(True), Told(True, Severity.WARNING)) is None
        assert relevance("escalated", "CRITICAL", Inc(True), Told(True, Severity.CRITICAL)) == "already notified"
        assert relevance("reminder", "CRITICAL", Inc(True, acked=True), Told(True)) == "acknowledged"
        assert relevance("resolved", "CRITICAL", Inc(False), Told(True)) is None
        assert relevance("resolved", "CRITICAL", Inc(True), Told(True)) == "active again before it was sent"
        assert relevance("resolved", "CRITICAL", Inc(False), Told()) == "the channel was never told it was open"
        assert relevance("opened", "CRITICAL", None, Told()) == "incident no longer exists"


# --- Notifications: delivery against loopback mocks -----------------------------------------------------------------


class MockReceiver:
    """A loopback HTTP server that records POSTed JSON and answers with queued statuses (default 200)."""

    def __init__(self) -> None:
        self.received: list[tuple[str, dict[str, str], Any]] = []
        self.statuses: list[int] = []
        self.reply: dict[str, Any] = {"ok": True}
        mock = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                mock.received.append((self.path, dict(self.headers), json.loads(self.rfile.read(length))))
                status = mock.statuses.pop(0) if mock.statuses else 200
                body = json.dumps(mock.reply if status == 200 else {"ok": False, "description": "Bad Request: chat"
                                  " not found"}).encode()  # fmt: skip
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def texts(self) -> list[str]:
        return [body.get("text", "") for _, _, body in self.received]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def receiver() -> Iterator[MockReceiver]:
    mock = MockReceiver()
    yield mock
    mock.close()


def add_channel(db: Database, clock: FixedClock, name: str, url: str, min_severity: Severity = Severity.WARNING,
                kind: str = "webhook", params: dict[str, Any] | None = None) -> str:  # fmt: skip
    with db.connect() as conn:
        return (
            NotificationRepository(conn, clock)
            .add_channel(name, kind, params if params is not None else {"url": url + "/hook"}, min_severity, "test")
            .id
        )


def settle(notifier: Notifier, changes: list[IncidentChange] | None = None) -> None:
    """One notifier tick, then wait for the sends and collect their outcomes."""
    notifier.tick(changes or [])
    deadline = time.monotonic() + 5
    while notifier.inflight:  # each send records its own outcome and leaves `inflight`
        if time.monotonic() > deadline:
            raise AssertionError("sends did not finish")
        time.sleep(0.01)


def statuses(db: Database, clock: FixedClock) -> list[tuple[str, str, str | None]]:
    with db.connect() as conn:
        rows = NotificationRepository(conn, clock).history(500)
    return [(n.event, n.status, n.reason) for n in reversed(rows)]


@pytest.fixture
def notifier(db: Database, clock: FixedClock) -> Iterator[Notifier]:
    n = Notifier(db, clock, NotifyPolicy(tz=dt.UTC))
    yield n
    n.shutdown()


def fail_for(db: Database, clock: FixedClock, check: CheckRecord, notifier: Notifier, seconds: int,
             state: CheckState = CheckState.FAIL) -> None:  # fmt: skip
    result(db, clock, check, state)
    for _ in range(seconds // 10):
        clock.advance(10 * S)
        rerun_checks(db, clock)
        settle(notifier, evaluate_incidents(db, clock, POLICY))


class TestDelivery:
    def test_open_and_resolve_reach_the_webhook(
        self, db: Database, clock: FixedClock, notifier: Notifier, receiver: MockReceiver
    ) -> None:
        add_channel(db, clock, "ops", receiver.url)
        check = add_check(db, clock)
        fail_for(db, clock, check, notifier, 70)
        fail_for(db, clock, check, notifier, 130, CheckState.PASS)
        texts = receiver.texts()
        assert len(texts) == 2
        assert texts[0].startswith("[CRITICAL] svc failing: HTTP 503 (expected HTTP 200). Since 10:00.")
        assert texts[1].startswith("[RESOLVED] svc failing (CRITICAL) after 3 min: recovered: HEALTHY")
        path, headers, body = receiver.received[0]
        assert path == "/hook" and body["event"] == "opened" and body["incident"]["resource"] == "svc"
        assert headers["Content-Type"] == "application/json" and "Authorization" not in headers
        assert [s[:2] for s in statuses(db, clock)] == [("opened", "SENT"), ("resolved", "SENT")]
        with db.connect() as conn:
            [channel] = NotificationRepository(conn, clock).channels()
        assert channel.last_success_at is not None and not channel.failing

    def test_severity_routing(
        self, db: Database, clock: FixedClock, notifier: Notifier, receiver: MockReceiver
    ) -> None:
        add_channel(db, clock, "pager", receiver.url, Severity.CRITICAL)
        check = add_check(db, clock)
        fail_for(db, clock, check, notifier, 310, CheckState.WARN)
        assert receiver.received == [] and statuses(db, clock) == []
        fail_for(db, clock, check, notifier, 70)
        assert [b["event"] for _, _, b in receiver.received] == ["escalated"]

    def test_quiet_hours_defer_warnings_but_not_critical(
        self, db: Database, clock: FixedClock, receiver: MockReceiver
    ) -> None:
        clock.set(dt.datetime(2026, 11, 24, 23, 0, tzinfo=dt.UTC))
        quiet = Notifier(
            db, clock, NotifyPolicy(quiet_hours=parse_quiet_hours("22:00-07:00"), remind_every=None, tz=dt.UTC)
        )
        try:
            add_channel(db, clock, "ops", receiver.url)
            slow, down = add_check(db, clock, "slow"), add_check(db, clock, "down")
            result(db, clock, slow, CheckState.WARN)
            fail_for(db, clock, down, quiet, 310)
            assert [b["event"] for _, _, b in receiver.received] == ["opened"]  # only the critical one
            assert ("opened", "PENDING", "deferred: quiet hours") in statuses(db, clock)
            clock.set(dt.datetime(2026, 11, 25, 7, 0, 5, tzinfo=dt.UTC))
            result(db, clock, slow, CheckState.WARN)
            result(db, clock, down, CheckState.FAIL)
            settle(quiet, evaluate_incidents(db, clock, POLICY))
            assert sorted(b["incident"]["resource"] for _, _, b in receiver.received) == ["down", "slow"]
        finally:
            quiet.shutdown()

    def test_flapping_does_not_storm(
        self, db: Database, clock: FixedClock, notifier: Notifier, receiver: MockReceiver
    ) -> None:
        add_channel(db, clock, "ops", receiver.url)
        check = add_check(db, clock)
        for _ in range(6):  # 30 minutes of: 2 min failing, 3 min healthy
            fail_for(db, clock, check, notifier, 120)
            fail_for(db, clock, check, notifier, 180, CheckState.PASS)
        sent = [b["event"] for _, _, b in receiver.received]
        assert sent.count("opened") == 1 and len(sent) <= 6, sent  # opened/resolved, then at most one pair per cooldown
        with db.connect() as conn:
            assert conn.execute("SELECT count(*) FROM incidents").fetchone()[0] == 1
        assert any(reason and "cooldown" in reason for _, _, reason in statuses(db, clock))

    def test_reminders_until_acknowledged(self, db: Database, clock: FixedClock, receiver: MockReceiver) -> None:
        reminding = Notifier(db, clock, NotifyPolicy(remind_every=dt.timedelta(minutes=30), tz=dt.UTC))
        try:
            add_channel(db, clock, "ops", receiver.url)
            check = add_check(db, clock)
            fail_for(db, clock, check, reminding, 70)
            fail_for(db, clock, check, reminding, 1800)
            assert [b["event"] for _, _, b in receiver.received] == ["opened", "reminder"]
            assert receiver.texts()[1].startswith("[REMINDER] svc failing is still CRITICAL after 31 min")
            [incident] = active(db, clock)
            with db.connect() as conn:
                IncidentRepository(conn, clock).acknowledge(incident.id, "test", None)
            fail_for(db, clock, check, reminding, 3600)
            assert [b["event"] for _, _, b in receiver.received] == ["opened", "reminder"]
        finally:
            reminding.shutdown()

    def test_failures_retry_with_backoff_then_fail_and_show_in_self_health(
        self, db: Database, clock: FixedClock, notifier: Notifier, receiver: MockReceiver
    ) -> None:
        add_channel(db, clock, "ops", receiver.url)
        receiver.statuses = [500] * MAX_ATTEMPTS
        check = add_check(db, clock)
        fail_for(db, clock, check, notifier, 70)
        for wait in (30, 120, 600, 1800):
            settle(notifier)  # not yet due
            clock.advance(wait * S)
            settle(notifier)
        assert len(receiver.received) == MAX_ATTEMPTS
        with db.connect() as conn:
            [n] = NotificationRepository(conn, clock).history(10)
        assert (n.status, n.attempts) == ("FAILED", MAX_ATTEMPTS) and n.error and n.error.startswith("HTTP 500")
        health = check_self(db, clock, T0, load_migrations(), _status(clock))
        component = next(c for c in health.components if c.name == "notifications")
        assert component.state is HealthState.DEGRADED and "delivery failing on ops: HTTP 500" in component.detail
        settle(notifier)
        assert Notifier.send_test(notifier, _channel(db, clock, "ops")) is None  # delivery works again
        component = next(c for c in check_self(db, clock, T0, load_migrations(), _status(clock)).components
                         if c.name == "notifications")  # fmt: skip
        assert component.state is HealthState.DEGRADED and "failed after all retries" in component.detail

    def test_queue_is_bounded(self, db: Database, clock: FixedClock, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(notifications_repo, "MAX_PENDING", 3)
        channel_id = add_channel(db, clock, "ops", "http://127.0.0.1:9")
        with db.connect() as conn:
            repo = NotificationRepository(conn, clock)
            for _ in range(5):
                repo.enqueue(channel_id, None, "test", None, clock.now() + 3600 * S)
        assert [s for _, s, _ in statuses(db, clock)] == ["DROPPED", "DROPPED", "PENDING", "PENDING", "PENDING"]

    def test_unreachable_channel_and_disabled_channel(
        self, db: Database, clock: FixedClock, notifier: Notifier
    ) -> None:
        add_channel(db, clock, "dead", "http://127.0.0.1:9")
        check = add_check(db, clock)
        fail_for(db, clock, check, notifier, 70)
        with db.connect() as conn:
            [n] = NotificationRepository(conn, clock).history(10)
            assert n.status == "PENDING" and n.attempts == 1 and n.error and n.error.startswith("no response")
            NotificationRepository(conn, clock).set_channel_enabled("dead", False, "test")
            [n] = NotificationRepository(conn, clock).history(10)
        assert (n.status, n.reason) == ("SUPERSEDED", "channel disabled")


def _status(clock: FixedClock) -> Any:
    from infra_sentinel.monitor import SchedulerStatus

    return SchedulerStatus(10, last_run_at=clock.now(), runs=1)


def _channel(db: Database, clock: FixedClock, name: str) -> Any:
    with db.connect() as conn:
        return NotificationRepository(conn, clock).channel_by_name(name)


class TestTelegram:
    TOKEN = "123456789:AAH_secret-token-value-abcdefghijklmn"

    def test_send_and_never_leak_the_token(
        self, db: Database, clock: FixedClock, notifier: Notifier, receiver: MockReceiver, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:  # fmt: skip
        monkeypatch.setattr(telegram_channel, "API", receiver.url)
        cred = tmp_path / "telegram.token"
        cred.write_text(self.TOKEN + "\n")
        cred.chmod(0o600)
        add_channel(db, clock, "phone", "", kind="telegram",
                    params={"chat_id": "-100123", "credential_file": str(cred)})  # fmt: skip
        check = add_check(db, clock)
        fail_for(db, clock, check, notifier, 70)
        path, _, body = receiver.received[0]
        assert path == f"/bot{self.TOKEN}/sendMessage" and body["chat_id"] == "-100123"
        assert body["text"].startswith("[CRITICAL] svc failing")
        receiver.statuses = [400]
        assert notifier.send_test(_channel(db, clock, "phone")) == "HTTP 400: Bad Request: chat not found"
        receiver.reply = {"ok": False}
        assert notifier.send_test(_channel(db, clock, "phone")) == "Telegram did not confirm the message"
        cred.chmod(0o644)
        assert "chmod 600" in str(notifier.send_test(_channel(db, clock, "phone")))
        with db.connect() as conn:
            dump = "\n".join(str(tuple(r)) for t in ("notifications", "notification_channels", "audit_events")
                             for r in conn.execute(f"SELECT * FROM {t}"))  # noqa: S608  # fmt: skip
        assert "secret-token" not in dump and "secret-token" not in caplog.text

    def test_bad_token_file(self, tmp_path: Path) -> None:
        cred = tmp_path / "t"
        cred.write_text("not-a-token")
        cred.chmod(0o600)
        with pytest.raises(DeliveryError, match="does not hold a Telegram bot token"):
            telegram_channel.send({"chat_id": "1", "credential_file": str(cred)}, _msg(), 1)


def _msg() -> Any:
    from infra_sentinel.notify import Message

    return Message("hello", "test", None, None)


def test_webhook_bearer_token_from_file(
    db: Database, clock: FixedClock, notifier: Notifier, receiver: MockReceiver, tmp_path: Path
) -> None:
    cred = tmp_path / "hook.token"
    cred.write_text("s3cr3t-bearer\n")
    cred.chmod(0o600)
    add_channel(db, clock, "ops", "", params={"url": receiver.url + "/h", "credential_file": str(cred)})
    assert notifier.send_test(_channel(db, clock, "ops")) is None
    assert receiver.received[0][1]["Authorization"] == "Bearer s3cr3t-bearer"
    receiver.statuses = [403]
    assert str(notifier.send_test(_channel(db, clock, "ops"))).startswith("HTTP 403")


def test_message_formats(db: Database, clock: FixedClock) -> None:
    check = add_check(db, clock)
    result(db, clock, check, CheckState.FAIL)
    [change] = run_for(db, clock, 70)
    incident = change.incident
    later = clock.now() + 3700 * S
    assert format_message("escalated", incident, later, dt.UTC).startswith("[CRITICAL] svc failing escalated from")
    assert format_message("reopened", incident, later, dt.UTC).startswith("[CRITICAL] svc failing is back: HTTP 503")
    assert "after 1 h 2 min" in format_message("reminder", incident, later, dt.UTC)
    assert format_message("opened", incident, later, dt.UTC).endswith(f"(Sentinel {incident.id})")
    with pytest.raises(ValueError):
        format_message("bogus", incident, later)


# --- API, device summary, self-health, retention --------------------------------------------------------------------


def test_incidents_api(
    app_client: TestClient, db: Database, clock: FixedClock, admin_token: str, device_token: str, tmp_path: Path
) -> None:
    check = add_check(db, clock)
    result(db, clock, check, CheckState.FAIL)
    run_for(db, clock, 70)
    [incident] = active(db, clock)
    assert app_client.get("/api/v1/incidents").status_code == 401
    assert app_client.get("/api/v1/incidents", headers=bearer(device_token)).status_code == 403
    listing = app_client.get("/api/v1/incidents?status=active", headers=bearer(admin_token)).json()["incidents"]
    assert [(i["id"], i["severity"], i["status"], i["acknowledged"]) for i in listing] == [
        (incident.id, "CRITICAL", "ACTIVE", False)
    ]
    assert listing[0]["duration_s"] == 60 and listing[0]["resource"] == {"kind": "check", "id": check.id,
                                                                         "name": "svc"}  # fmt: skip
    url = f"/api/v1/incidents/{incident.id}"
    assert app_client.post(url + "/ack", json={"note": "x" * 201}, headers=bearer(admin_token)).status_code == 422
    assert app_client.post(url + "/ack", json={"other": 1}, headers=bearer(admin_token)).status_code == 422
    assert app_client.post(url + "/ack", json={}, headers=bearer(device_token)).status_code == 403
    acked = app_client.post(url + "/ack", json={"note": "on it"}, headers=bearer(admin_token)).json()
    assert acked["acknowledged"] is True and acked["changed"] is True and acked["ack_note"] == "on it"
    assert acked["acknowledged_by"].startswith("token:")
    again = app_client.post(url + "/ack", json={}, headers=bearer(admin_token)).json()
    assert again["acknowledged"] is True and again["changed"] is False
    detail = app_client.get(url, headers=bearer(admin_token)).json()
    assert [e["event"] for e in detail["events"]] == ["acknowledged", "opened"]
    assert detail["evidence"]["latest"]["observed"] == "HTTP 503" and detail["notifications"] == []
    assert app_client.get("/api/v1/incidents/inc_00000000", headers=bearer(admin_token)).status_code == 404
    assert app_client.post("/api/v1/incidents/inc_00000000/ack", json={},
                           headers=bearer(admin_token)).status_code == 404  # fmt: skip
    result(db, clock, check, CheckState.PASS)
    run_for(db, clock, 130)
    assert app_client.post(url + "/ack", json={}, headers=bearer(admin_token)).status_code == 409
    assert app_client.get("/api/v1/incidents?status=bogus", headers=bearer(admin_token)).status_code == 422

    cred = tmp_path / "tg"
    cred.write_text("1:x")
    add_channel(db, clock, "phone", "", kind="telegram", params={"chat_id": "42", "credential_file": str(cred)})
    body = app_client.get("/api/v1/notifications", headers=bearer(admin_token)).json()
    assert body["channels"][0]["target"] == "42" and str(tmp_path) not in json.dumps(body)


def test_device_summary_incidents(app_client: TestClient, db: Database, clock: FixedClock, device_token: str) -> None:
    for name in ("a", "b"):
        result(db, clock, add_check(db, clock, name), CheckState.FAIL)
    run_for(db, clock, 70)
    first = active(db, clock)[0]
    with db.connect() as conn:
        IncidentRepository(conn, clock).acknowledge(first.id, "test", None)
    body = app_client.get("/api/v1/device/summary", headers=bearer(device_token)).json()
    assert body["incidents"]["active"] == 2 and body["incidents"]["critical"] == 2
    assert body["incidents"]["unacknowledged"] == 1
    assert [i["ack"] for i in body["incidents"]["list"]] == [False, True]  # unacknowledged first
    assert set(body["incidents"]["list"][0]) == {"id", "name", "severity", "ack"}


def test_self_health_notifications_component(db: Database, clock: FixedClock) -> None:
    def component() -> Any:
        report = check_self(db, clock, T0, load_migrations(), _status(clock))
        return next(c for c in report.components if c.name == "notifications")

    in_app_only = "in-app only (dashboard and board); no remote channel configured"
    assert (component().state, component().detail) == (HealthState.HEALTHY, in_app_only)
    channel_id = add_channel(db, clock, "ops", "http://127.0.0.1:9")
    assert component().detail == "1 remote channel(s) delivering"
    with db.connect() as conn:
        repo = NotificationRepository(conn, clock)
        repo.enqueue(channel_id, None, "test", None, clock.now() - 3600 * S)
    assert component().state is HealthState.DEGRADED and "overdue" in component().detail


def test_retention_removes_old_resolved_incidents(db: Database, clock: FixedClock, settings: Settings) -> None:
    check = add_check(db, clock)
    result(db, clock, check, CheckState.FAIL)
    run_for(db, clock, 70)
    result(db, clock, check, CheckState.PASS)
    run_for(db, clock, 130)
    clock.advance(dt.timedelta(days=89))
    run_retention(db, clock, settings)
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM incidents").fetchone()[0] == 1
    clock.advance(dt.timedelta(days=2))
    run_retention(db, clock, settings)
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM incidents").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM incident_events").fetchone()[0] == 0


# --- CLI ------------------------------------------------------------------------------------------------------------


@pytest.fixture
def cli_env(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> list[str]:
    env = tmp_path / "sentinel.env"
    env.write_text(f"SENTINEL_DATA_DIR={tmp_path / 'data'}\n")
    env.chmod(0o600)
    args = ["--env-file", str(env)]
    assert cli.main([*args, "db", "migrate"]) == 0
    capsys.readouterr()
    return args


def run_cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def test_cli_incidents(capsys: pytest.CaptureFixture[str], cli_env: list[str], tmp_path: Path) -> None:
    assert run_cli(capsys, *cli_env, "incident", "list")[1] == "no active incidents\n"
    db = Database(tmp_path / "data" / "sentinel.sqlite3")
    clock = FixedClock(T0)
    check = add_check(db, clock)
    result(db, clock, check, CheckState.FAIL)
    run_for(db, clock, 70)
    [incident] = active(db, clock)
    code, out, _ = run_cli(capsys, *cli_env, "incident", "list")
    assert code == 0 and incident.id in out and "CRITICAL" in out and "svc failing" in out
    code, out, _ = run_cli(capsys, *cli_env, "incident", "ack", incident.id, "--note", "rebooting")
    assert code == 0 and "acknowledged" in out
    assert "already acknowledged" in run_cli(capsys, *cli_env, "incident", "ack", incident.id)[1]
    code, out, _ = run_cli(capsys, *cli_env, "incident", "show", incident.id)
    assert code == 0 and "acknowledged" in out and "(rebooting)" in out and "opened" in out
    assert run_cli(capsys, *cli_env, "incident", "show", "inc_00000000")[0] == 1


def test_cli_channels(
    capsys: pytest.CaptureFixture[str], cli_env: list[str], tmp_path: Path, receiver: MockReceiver
) -> None:
    code, _, err = run_cli(capsys, *cli_env, "notify", "add", "--name", "x", "--kind", "webhook", "--url", "ftp://x")
    assert code == 2 and "url must be" in err
    cred = tmp_path / "tg"
    cred.write_text("123:abc\n")
    cred.chmod(0o644)
    code, _, err = run_cli(capsys, *cli_env, "notify", "add", "--name", "phone", "--kind", "telegram",
                           "--chat-id", "42", "--credential-file", str(cred))  # fmt: skip
    assert code == 2 and "chmod 600" in err and "abc" not in err
    code, out, _ = run_cli(capsys, *cli_env, "notify", "add", "--name", "ops", "--kind", "webhook",
                           "--url", receiver.url + "/x", "--min-severity", "critical")  # fmt: skip
    assert code == 0 and "for CRITICAL and above" in out
    code, out, _ = run_cli(capsys, *cli_env, "notify", "test", "ops")
    assert (
        code == 0
        and "test message sent" in out
        and receiver.texts() == ["Sentinel test notification: channel ops works (webhook)."]
    )
    receiver.statuses = [502]
    code, _, err = run_cli(capsys, *cli_env, "notify", "test", "ops")
    assert code == 1 and "HTTP 502" in err
    code, out, _ = run_cli(capsys, *cli_env, "notify", "list")
    assert code == 0 and "ops" in out and "HTTP 502" in out
    assert run_cli(capsys, *cli_env, "notify", "disable", "ops")[1] == "channel ops is disabled\n"
    assert run_cli(capsys, *cli_env, "notify", "enable", "ops")[1] == "channel ops is enabled\n"
    assert "removed channel ops" in run_cli(capsys, *cli_env, "notify", "remove", "ops")[1]
    assert run_cli(capsys, *cli_env, "notify", "test", "ops")[0] == 1

    # Moving the core to another host: point the Telegram channel at the token's new place.
    cred.chmod(0o600)
    assert run_cli(capsys, *cli_env, "notify", "add", "--name", "phone", "--kind", "telegram", "--chat-id", "42",
                   "--credential-file", str(cred))[0] == 0  # fmt: skip
    moved = tmp_path / "moved" / "telegram.token"
    moved.parent.mkdir()
    moved.write_text("123:abc\n")
    moved.chmod(0o644)
    code, _, err = run_cli(capsys, *cli_env, "notify", "set-credential", "phone", "--credential-file", str(moved))
    assert code == 2 and "chmod 600" in err and "abc" not in err
    moved.chmod(0o600)
    code, out, _ = run_cli(capsys, *cli_env, "notify", "set-credential", "phone", "--credential-file", str(moved))
    assert code == 0 and f"now reads its credential from {moved}" in out
    assert run_cli(capsys, *cli_env, "notify", "set-credential", "nope", "--credential-file", str(moved))[0] == 1


def test_hung_send_is_given_up_and_its_late_result_ignored(
    db: Database, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    import infra_sentinel.notifier as notifier_module

    release = threading.Event()

    def stuck(params: Any, message: Any, timeout_s: float) -> None:
        release.wait(5)

    monkeypatch.setattr(notifier_module, "sender", lambda kind: stuck)
    monkeypatch.setattr(notifier_module, "SEND_TIMEOUT_S", 0.0)
    monkeypatch.setattr(notifier_module, "SEND_GRACE_S", 0.05)
    n = Notifier(db, clock, NotifyPolicy(tz=dt.UTC))
    try:
        add_channel(db, clock, "ops", "http://127.0.0.1:9")
        check = add_check(db, clock)
        result(db, clock, check, CheckState.FAIL)
        n.tick(run_for(db, clock, 70))
        deadline = time.monotonic() + 5
        while not all(i.started for i in n.inflight.values()):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        time.sleep(0.1)
        assert n.harvest() == 1 and n.inflight == {}
        release.set()
        time.sleep(0.1)
        with db.connect() as conn:
            [item] = NotificationRepository(conn, clock).history(10)
        assert (item.status, item.attempts, item.error) == ("PENDING", 1, "timed out")
    finally:
        release.set()
        n.shutdown()
