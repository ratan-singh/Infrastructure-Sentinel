"""Background monitoring: host state evaluation, service checks and retention. Deterministic; never calls an LLM.

The scheduler runs `tick()` every `evaluate_every_s` seconds in a worker thread (SQLite is synchronous). Each tick:
- collects finished check runs, times out hung ones and submits due checks to a bounded thread pool (non-blocking:
  a slow check never delays host evaluation);
- re-assesses every enabled host from its latest evidence and records state changes as host events ("offline",
  "recovered", "state_changed");
- marks checks without a recent result UNKNOWN;
- applies the incident rules to every host and check (open / escalate / resolve / reopen, ADR-0011);
- routes incident changes to the notification channels and delivers due messages (non-blocking as well);
- evaluates readiness profiles whose schedule is due (from existing evidence; ADR-0012);
- once an hour deletes samples, results, events and resolved incidents older than their retention.
A failing tick is logged and reported by the self-check; it never stops the loop.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import datetime as dt
import logging
import threading
import time
from dataclasses import dataclass, field

from infra_sentinel.checks import Allowlist, CheckConfigError, CheckOutcome, ensure_allowed, runner
from infra_sentinel.clock import Clock
from infra_sentinel.config import Settings
from infra_sentinel.db.backups import prune_backups
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.checks import CheckRecord, CheckRepository
from infra_sentinel.db.repositories.hosts import HostRepository
from infra_sentinel.db.repositories.incidents import IncidentRepository
from infra_sentinel.db.repositories.notifications import NotificationRepository
from infra_sentinel.db.repositories.readiness import ReadinessRepository
from infra_sentinel.db.repositories.trends import TrendRepository
from infra_sentinel.domain.hosts import HostPolicy, assess_host
from infra_sentinel.domain.states import CheckState, HealthState
from infra_sentinel.incidents import evaluate_incidents, incident_policy
from infra_sentinel.notifier import Notifier, notify_policy
from infra_sentinel.readiness import run_scheduled
from infra_sentinel.trends import evaluate_risks, forecast_policy, rollup

log = logging.getLogger(__name__)
RETENTION_EVERY = dt.timedelta(hours=1)
TRENDS_EVERY = dt.timedelta(minutes=10)  # rollups of completed hours and forecasts (S8)
TIMEOUT_GRACE_S = 5  # a check thread may overrun its own timeout by this much before it is declared hung


@dataclass(frozen=True)
class StateChange:
    host: str
    from_state: HealthState
    to_state: HealthState


@dataclass
class SchedulerStatus:
    interval_s: int
    last_run_at: dt.datetime | None = None
    last_error: str | None = None
    runs: int = 0
    last_retention_at: dt.datetime | None = None
    last_trends_at: dt.datetime | None = None
    trends_error: str | None = None  # the last rollup / forecast failure (S8): reported, never blocks monitoring


def host_policy(settings: Settings) -> HostPolicy:
    return HostPolicy(
        stale_after=dt.timedelta(seconds=settings.host_stale_after_s),
        offline_after=dt.timedelta(seconds=settings.host_offline_after_s),
    )


def parse_ts(value: str | None) -> dt.datetime | None:
    return dt.datetime.fromisoformat(value) if value else None


# --- Hosts ----------------------------------------------------------------------------------------------------------


def evaluate_hosts(db: Database, clock: Clock, policy: HostPolicy) -> list[StateChange]:
    changes: list[StateChange] = []
    with db.connect() as conn:
        repo = HostRepository(conn, clock)
        now = clock.now()
        for host in repo.list_hosts(enabled_only=True):
            latest = repo.latest_sample(host.id)
            assessment = assess_host(
                now,
                parse_ts(host.last_seen_at),
                parse_ts(latest.observed_at) if latest else None,
                latest.metrics if latest else None,
                latest.errors if latest else [],
                policy,
                previous={r["check"]: HealthState(r["level"]) for r in host.state_reasons if "level" in r},
                clock_skew_s=host.clock_skew_s,
            )
            reasons = [r.as_dict() for r in assessment.reasons]
            if assessment.state is not host.state:
                if assessment.state is HealthState.OFFLINE:
                    event = "offline"
                elif host.state is HealthState.OFFLINE:
                    event = "recovered"
                else:
                    event = "state_changed"
                repo.set_state(host, assessment.state, reasons, event)
                changes.append(StateChange(host.name, host.state, assessment.state))
                log.info(
                    "host state changed",
                    extra={"host": host.name, "from": host.state.value, "to": assessment.state.value, "event": event},
                )
            elif reasons != host.state_reasons:
                repo.set_state(host, assessment.state, reasons, None)
    return changes


# --- Checks ---------------------------------------------------------------------------------------------------------


def execute_check(check: CheckRecord, allowlist: Allowlist) -> CheckOutcome:
    """Run one check now. The allowlist is re-checked at every run (it may have changed since the check was added)."""
    try:
        ensure_allowed(check.kind, check.target, allowlist)
    except CheckConfigError as e:
        return CheckOutcome(
            CheckState.UNKNOWN, f"not run: {e}"[:300], "target on the allowlist", error="NotAllowlisted"
        )
    return runner(check.kind)(check.target, check.params, check.timeout_s)


@dataclass
class _InFlight:
    check: CheckRecord
    future: concurrent.futures.Future[CheckOutcome]
    started: list[float] = field(default_factory=list)  # set by the worker when it actually starts


class CheckRunner:
    """Submits due checks to a bounded pool and collects results without ever blocking the scheduler."""

    def __init__(self, db: Database, clock: Clock, settings: Settings) -> None:
        self.db, self.clock, self.settings = db, clock, settings
        self.pool = concurrent.futures.ThreadPoolExecutor(settings.check_concurrency, thread_name_prefix="check")
        self.inflight: dict[str, _InFlight] = {}
        self.abandoned: dict[str, concurrent.futures.Future[CheckOutcome]] = {}  # timed out, thread still running
        self._lock = threading.Lock()

    def tick(self) -> list[StateChange]:
        changes = self.harvest()
        self.submit_due()
        with self.db.connect() as conn:
            CheckRepository(conn, self.clock).mark_stale(self.clock.now())
        return changes

    def run_now(self, check: CheckRecord) -> CheckOutcome:
        """Run one check synchronously (CLI `check run`) and record the result."""
        outcome = execute_check(check, self.settings.allowlist)
        with self.db.connect() as conn:
            CheckRepository(conn, self.clock).record(check, outcome, self.clock.now())
        return outcome

    def shutdown(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)

    def submit_due(self) -> None:
        with self.db.connect() as conn:
            due = CheckRepository(conn, self.clock).due(self.clock.now())
        allowlist = self.settings.allowlist
        for check in due:
            with self._lock:
                if check.id in self.inflight:
                    continue
                old = self.abandoned.get(check.id)
                if old is not None and not old.done():
                    continue  # never pile up threads behind a hung check
                self.abandoned.pop(check.id, None)
                started: list[float] = []

                def work(c: CheckRecord = check, s: list[float] = started) -> CheckOutcome:
                    s.append(time.monotonic())
                    return execute_check(c, allowlist)

                self.inflight[check.id] = _InFlight(check, self.pool.submit(work), started)

    def harvest(self) -> list[StateChange]:
        finished: list[tuple[CheckRecord, CheckOutcome]] = []
        now_mono = time.monotonic()
        with self._lock:
            for check_id, item in list(self.inflight.items()):
                if item.future.done():
                    try:
                        outcome = item.future.result()
                    except Exception as e:  # a runner bug: recorded as no evidence, never as a pass
                        log.exception("check failed unexpectedly", extra={"check": item.check.name})
                        outcome = CheckOutcome(
                            CheckState.UNKNOWN, f"check error ({type(e).__name__})", "a result", error=type(e).__name__
                        )
                    finished.append((item.check, outcome))
                    del self.inflight[check_id]
                elif item.started and now_mono - item.started[0] > item.check.timeout_s + TIMEOUT_GRACE_S:
                    hung = CheckOutcome(
                        CheckState.UNKNOWN,
                        f"timed out after {item.check.timeout_s} s",
                        "a result within the timeout",
                        error="Timeout",
                    )
                    finished.append((item.check, hung))
                    self.abandoned[check_id] = item.future
                    del self.inflight[check_id]
        changes = []
        if finished:
            with self.db.connect() as conn:
                repo = CheckRepository(conn, self.clock)
                for check, outcome in finished:
                    before = repo.get(check.id)
                    if before is None or not before.enabled:
                        continue  # removed or disabled while it ran: the result no longer belongs to a live check
                    state = repo.record(check, outcome, self.clock.now())
                    if state is not before.state:
                        changes.append(StateChange(check.name, before.state, state))
                        log.info(
                            "check state changed",
                            extra={"check": check.name, "from": before.state.value, "to": state.value},
                        )
        return changes


# --- Retention and the loop -----------------------------------------------------------------------------------------


def run_retention(db: Database, clock: Clock, settings: Settings) -> tuple[int, int]:
    """Delete old samples/results, events, resolved incidents and test messages. Returns (samples + check results,
    host + check events + incidents + test messages) removed."""
    now = clock.now()
    data_before = now - dt.timedelta(days=settings.metrics_retention_days)
    events_before = now - dt.timedelta(days=settings.events_retention_days)
    with db.connect() as conn:
        hosts = HostRepository(conn, clock).purge(data_before, events_before)
        checks = CheckRepository(conn, clock).purge(data_before, events_before)
        incidents = IncidentRepository(conn, clock).purge(events_before)
        tests = NotificationRepository(conn, clock).purge(events_before)
        runs = ReadinessRepository(conn, clock).purge(events_before)
        rollups = TrendRepository(conn, clock).purge_rollups(now - dt.timedelta(days=settings.trend_retention_days))
    pruned = prune_backups(settings.backups_dir, settings.backup_keep)
    if pruned:
        log.info("backups pruned", extra={"removed": pruned, "keep": settings.backup_keep})
    removed = (hosts[0] + checks[0] + rollups, hosts[1] + checks[1] + incidents + tests + runs)
    if any(removed):
        log.info("retention", extra={"rows_removed": removed[0], "events_removed": removed[1]})
    return removed


class Scheduler:
    def __init__(self, db: Database, clock: Clock, settings: Settings) -> None:
        self.db, self.clock, self.settings = db, clock, settings
        self.policy = host_policy(settings)
        self.status = SchedulerStatus(settings.evaluate_every_s)
        self.checks = CheckRunner(db, clock, settings)
        self.incident_policy = incident_policy(settings)
        self.forecast_policy = forecast_policy(settings)
        self.notifier = Notifier(db, clock, notify_policy(settings))

    def tick(self) -> None:
        try:
            self.checks.tick()
            evaluate_hosts(self.db, self.clock, self.policy)
            self.trends_tick()
            changes = evaluate_incidents(self.db, self.clock, self.incident_policy)
            self.notifier.tick(changes)
            run_scheduled(self.db, self.clock)
            now = self.clock.now()
            if self.status.last_retention_at is None or now - self.status.last_retention_at >= RETENTION_EVERY:
                run_retention(self.db, self.clock, self.settings)
                self.status.last_retention_at = now
            self.status.last_error = None
        except Exception as e:  # reported by the self-check; the loop carries on
            log.exception("monitoring tick failed")
            self.status.last_error = type(e).__name__
        self.status.last_run_at = self.clock.now()
        self.status.runs += 1

    def trends_tick(self) -> None:
        """Hourly rollups and forecasts, every TRENDS_EVERY (S8): before incidents, so a new risk is seen at once.
        A failure here is logged and reported by the self-check; checks, incidents and notifications carry on."""
        now = self.clock.now()
        if self.status.last_trends_at is not None and now - self.status.last_trends_at < TRENDS_EVERY:
            return
        self.status.last_trends_at = now  # a failure is retried at the next interval, not at every tick
        try:
            with self.db.connect() as conn:
                rollup(conn, self.clock, now)
                evaluate_risks(conn, self.clock, now, self.policy, self.forecast_policy)
            self.status.trends_error = None
        except Exception as e:
            log.exception("trends and forecasts failed; monitoring carries on without them")
            self.status.trends_error = type(e).__name__

    async def run(self) -> None:
        try:
            while True:
                await asyncio.to_thread(self.tick)
                await asyncio.sleep(self.settings.evaluate_every_s)
        finally:
            self.checks.shutdown()
            self.notifier.shutdown()
