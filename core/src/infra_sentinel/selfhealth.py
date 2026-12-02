"""Sentinel's view of its own health: the core process, its database and (when running) the monitoring scheduler and
notification delivery.

The report is honest about what it could not establish: a check that errors yields UNKNOWN, an unreachable or
untrustworthy database yields CRITICAL, and pending migrations yield DEGRADED. A scheduler that has stopped running is
CRITICAL: monitoring would silently stop. Notification delivery that is failing is DEGRADED: alerts may not arrive.
"""

from __future__ import annotations

import datetime as dt
import logging
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from infra_sentinel import __version__
from infra_sentinel.clock import Clock, isoformat_z
from infra_sentinel.db.connection import Database
from infra_sentinel.db.migrate import Migration, MigrationError, schema_status
from infra_sentinel.db.repositories.notifications import NotificationRepository
from infra_sentinel.domain.evidence import combine_health
from infra_sentinel.domain.states import HealthState
from infra_sentinel.monitor import SchedulerStatus

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ComponentHealth:
    name: str
    state: HealthState
    detail: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SelfHealth:
    state: HealthState
    checked_at: dt.datetime
    started_at: dt.datetime
    components: tuple[ComponentHealth, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "version": __version__,
            "checked_at": isoformat_z(self.checked_at),
            "started_at": isoformat_z(self.started_at),
            "uptime_s": max(0, int((self.checked_at - self.started_at).total_seconds())),
            "components": [
                {"name": c.name, "state": c.state.value, "detail": c.detail, **c.data} for c in self.components
            ],
        }


def check_self(
    db: Database,
    clock: Clock,
    started_at: dt.datetime,
    migrations: Sequence[Migration],
    scheduler: SchedulerStatus | None = None,
) -> SelfHealth:
    now = clock.now()
    components = [
        ComponentHealth("core", HealthState.HEALTHY, "process is serving requests"),
        _check_database(db, migrations),
    ]
    if scheduler is not None:
        components.append(_check_scheduler(scheduler, now, started_at))
        components.append(_check_notifications(db, clock))
    return SelfHealth(combine_health(c.state for c in components), now, started_at, tuple(components))


def _check_scheduler(status: SchedulerStatus, now: dt.datetime, started_at: dt.datetime) -> ComponentHealth:
    allowed = dt.timedelta(seconds=3 * status.interval_s)
    data: dict[str, Any] = {"interval_s": status.interval_s, "runs": status.runs}
    if status.last_run_at is None:
        if now - started_at <= allowed:
            return ComponentHealth("scheduler", HealthState.UNKNOWN, "monitoring has not run yet", data)
        return ComponentHealth("scheduler", HealthState.CRITICAL, "monitoring never completed a run", data)
    age = now - status.last_run_at
    data["last_run_at"] = isoformat_z(status.last_run_at)
    if age > allowed:
        return ComponentHealth(
            "scheduler", HealthState.CRITICAL, f"monitoring stalled: last run {int(age.total_seconds())} s ago", data
        )
    if status.last_error:
        return ComponentHealth(
            "scheduler", HealthState.DEGRADED, f"last monitoring run failed ({status.last_error})", data
        )
    if status.trends_error:
        return ComponentHealth(
            "scheduler",
            HealthState.DEGRADED,
            f"trends and forecasts failed ({status.trends_error}); alerts carry on",
            data,
        )
    return ComponentHealth("scheduler", HealthState.HEALTHY, "monitoring is running", data)


def _check_notifications(db: Database, clock: Clock) -> ComponentHealth:
    now = clock.now()
    try:
        with db.connect() as conn:
            repo = NotificationRepository(conn, clock)
            channels = repo.channels(enabled_only=True)
            failed = repo.failures_since(now - dt.timedelta(hours=24))
            overdue = repo.overdue(now - dt.timedelta(minutes=15))
    except sqlite3.Error as e:
        return ComponentHealth("notifications", HealthState.UNKNOWN, f"delivery state unreadable ({type(e).__name__})")
    data: dict[str, Any] = {"channels": len(channels), "failed_24h": failed, "overdue": overdue}
    if not channels:
        return ComponentHealth(
            "notifications",
            HealthState.HEALTHY,
            "in-app only (dashboard and board); no remote channel configured",
            data,
        )
    failing = [c for c in channels if c.failing]
    if failing:
        detail = f"delivery failing on {', '.join(c.name for c in failing)}: {failing[0].last_error or 'error'}"
        return ComponentHealth("notifications", HealthState.DEGRADED, detail[:200], data)
    if failed:
        return ComponentHealth(
            "notifications", HealthState.DEGRADED, f"{failed} message(s) failed after all retries in 24 h", data
        )
    if overdue:
        return ComponentHealth("notifications", HealthState.DEGRADED, f"{overdue} message(s) overdue", data)
    return ComponentHealth("notifications", HealthState.HEALTHY, f"{len(channels)} remote channel(s) delivering", data)


def unknown_self(clock: Clock, started_at: dt.datetime, reason: str) -> SelfHealth:
    """Report used when the self-check itself could not run."""
    return SelfHealth(
        HealthState.UNKNOWN, clock.now(), started_at, (ComponentHealth("self_check", HealthState.UNKNOWN, reason),)
    )


def _check_database(db: Database, migrations: Sequence[Migration]) -> ComponentHealth:
    latest = max((m.version for m in migrations), default=0)
    try:
        with db.connect() as conn:
            conn.execute("SELECT 1").fetchone()
            status = schema_status(conn, migrations)
    except MigrationError as e:
        return ComponentHealth("database", HealthState.CRITICAL, str(e), {"latest_schema_version": latest})
    except sqlite3.Error as e:
        return ComponentHealth(
            "database",
            HealthState.CRITICAL,
            f"database unreachable ({type(e).__name__})",
            {"latest_schema_version": latest},
        )
    except Exception as e:
        log.exception("database self-check failed")
        return ComponentHealth(
            "database",
            HealthState.UNKNOWN,
            f"database check failed ({type(e).__name__})",
            {"latest_schema_version": latest},
        )
    data = {
        "schema_version": status.current_version,
        "latest_schema_version": status.latest_version,
        "pending_migrations": [m.label for m in status.pending],
    }
    if status.pending:
        return ComponentHealth(
            "database",
            HealthState.DEGRADED,
            f"{len(status.pending)} schema migration(s) pending; run `sentinel db migrate`",
            data,
        )
    return ComponentHealth("database", HealthState.HEALTHY, "reachable; schema up to date", data)
