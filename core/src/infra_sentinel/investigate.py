"""Read-only investigations (S8, ADR-0018): fixed steps, each with a finding, and a conclusion drawn by rules.

An investigation only reads Sentinel's own data and probes targets the way checks do: through the check runners, and
only toward addresses on SENTINEL_CHECK_ALLOWLIST (an address that is not on it is reported, not probed). It re-runs
the subject's check (recording the result like "Run now"), pings the target host and tries its port, resolves its
name, looks at the host it runs on, compares latency with the usual, counts what else answers, and lists recent
changes. Nothing runs on any host and nothing is changed.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from infra_sentinel.checks import CheckConfigError, CheckOutcome, ensure_allowed, normalize_params, runner
from infra_sentinel.clock import Clock, isoformat_z
from infra_sentinel.config import Settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.checks import CheckRecord, CheckRepository
from infra_sentinel.db.repositories.hosts import HostRecord, HostRepository
from infra_sentinel.db.repositories.incidents import IncidentRecord, IncidentRepository
from infra_sentinel.db.repositories.trends import InvestigationRecord, TrendRepository
from infra_sentinel.domain.states import CheckState, HealthState
from infra_sentinel.incidents import is_remote
from infra_sentinel.monitor import execute_check
from infra_sentinel.trends import percentile

PROBE_TIMEOUT_S = 5
RECENT = dt.timedelta(hours=2)
LINKED_MAX = 3


class InvestigationError(LookupError):
    pass


@dataclass
class Findings:
    steps: list[dict[str, Any]] = field(default_factory=list)

    def add(self, title: str, status: str, finding: str, **evidence: Any) -> None:
        self.steps.append({"title": title, "status": status, "finding": finding[:300], "evidence": evidence})


def _ago(value: str | None, now: dt.datetime) -> str:
    if not value:
        return "never"
    s = int((now - dt.datetime.fromisoformat(value)).total_seconds())
    return f"{s} s ago" if s < 120 else f"{s // 60} min ago" if s < 7200 else f"{s // 3600} h ago"


def _probe(kind: str, target: str, settings: Settings, params: dict[str, Any] | None = None) -> CheckOutcome | None:
    """One probe the way a check would make it, or None when the target is not on the allowlist."""
    try:
        ensure_allowed(kind, target, settings.allowlist)
    except CheckConfigError:
        return None
    return runner(kind)(target, normalize_params(kind, params or {}), PROBE_TIMEOUT_S)


def endpoint(check: CheckRecord) -> tuple[str | None, int | None]:
    """The host and port a check talks to."""
    if check.kind in ("http", "jenkins"):
        parts = urllib.parse.urlsplit(check.target)
        default = 443 if parts.scheme == "https" else 80
        try:
            return parts.hostname, parts.port or default
        except ValueError:
            return parts.hostname, default
    if check.kind == "tcp":
        host, _, port = check.target.rpartition(":")
        return host.strip("[]") or None, int(port) if port.isdigit() else None
    if check.kind == "ping":
        return check.target, None
    return None, None


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


# --- Steps ---------------------------------------------------------------------------------------------------------


def _step_rerun(f: Findings, db: Database, clock: Clock, settings: Settings, check: CheckRecord) -> CheckOutcome:
    outcome = execute_check(check, settings.allowlist)
    with db.connect() as conn:
        CheckRepository(conn, clock).record(check, outcome, clock.now())
    ok = outcome.outcome in (CheckState.PASS, CheckState.WARN)
    f.add(f"Run {check.name} now", "ok" if ok else "fail", f"{outcome.outcome.value}: {outcome.observed}",
          latency_ms=outcome.latency_ms)  # fmt: skip
    return outcome


def _step_reach(f: Findings, settings: Settings, host: str | None, port: int | None) -> tuple[bool | None, bool | None]:
    """(answers ping, accepts the port), each None when not tried."""
    if not host:
        return None, None
    pinged: bool | None = None
    ping = _probe("ping", host, settings, {"count": 2})
    if ping is None:
        f.add(f"Ping {host}", "info", f"not tried: {host} is not on SENTINEL_CHECK_ALLOWLIST")
    else:
        pinged = ping.outcome in (CheckState.PASS, CheckState.WARN)
        f.add(f"Ping {host}", "ok" if pinged else "fail", ping.observed, latency_ms=ping.latency_ms)
    opened: bool | None = None
    if port is not None:
        tcp = _probe("tcp", f"[{host}]:{port}" if ":" in host else f"{host}:{port}", settings)
        if tcp is not None:
            opened = tcp.outcome in (CheckState.PASS, CheckState.WARN)
            f.add(f"Connect to port {port}", "ok" if opened else "fail", tcp.observed, latency_ms=tcp.latency_ms)
    if not _is_ip(host):
        dns = _probe("dns", host, settings)
        if dns is not None:
            f.add(f"Resolve {host}", "ok" if dns.outcome is CheckState.PASS else "fail", dns.observed)
    return pinged, opened


def _step_host(f: Findings, host: HostRecord, now: dt.datetime, title: str) -> None:
    reasons = "; ".join(f"{r.get('check')} {r.get('observed')}" for r in host.state_reasons[:4])
    status = {HealthState.HEALTHY: "ok", HealthState.DEGRADED: "warn"}.get(host.state, "fail")
    f.add(title, status,
          f"{host.state.value}, last report {_ago(host.last_seen_at, now)}" + (f": {reasons}" if reasons else ""),
          host_id=host.id)  # fmt: skip


def _step_latency(f: Findings, repo: TrendRepository, check: CheckRecord, outcome: CheckOutcome,
                  now: dt.datetime) -> None:  # fmt: skip
    week = [r.latency_avg for r in repo.check_rollups(check.id, isoformat_z(now - dt.timedelta(days=7)))
            if r.latency_avg is not None]  # fmt: skip
    usual = percentile(week, 50) if len(week) >= 12 else None
    if usual is None or outcome.latency_ms is None:
        f.add("Latency against the usual", "info", "not enough history (or no answer) to compare")
        return
    slow = outcome.latency_ms > max(2 * usual, usual + 50)
    f.add("Latency against the usual", "warn" if slow else "ok",
          f"{outcome.latency_ms:.0f} ms now, usually about {usual:.0f} ms", usual_ms=round(usual, 1))  # fmt: skip


def _step_network(f: Findings, checks: CheckRepository, now: dt.datetime) -> int:
    """How many remote checks answered in the last 10 minutes (other than through Sentinel's own machine)."""
    recent = isoformat_z(now - dt.timedelta(minutes=10))
    remote = [c for c in checks.list_checks(enabled_only=True) if is_remote(c.kind, c.target)]
    successes = checks.last_successes()
    answering = [c.name for c in remote if (successes.get(c.id) or "") >= recent]
    status = "ok" if answering else ("fail" if remote else "info")
    names = ", ".join(answering[:4]) + (", ..." if len(answering) > 4 else "")
    f.add("Other targets on the network", status,
          f"{len(answering)} of {len(remote)} remote checks answered in the last 10 minutes"
          + (f" ({names})" if answering else ""))  # fmt: skip
    return len(answering) if remote else -1


def _step_changes(f: Findings, conn: Any, clock: Clock, now: dt.datetime, host_id: str | None,
                  check_id: str | None) -> list[str]:  # fmt: skip
    since = isoformat_z(now - RECENT)
    changes = []
    if host_id:
        for e in HostRepository(conn, clock).events(host_id, 20):
            if e.at >= since and e.event in ("rebooted", "offline", "recovered", "state_changed", "first_report"):
                changes.append(f"{_ago(e.at, now)}: host {e.event}" + (f" ({e.from_state} -> {e.to_state})"
                                                                       if e.to_state else ""))  # fmt: skip
    if check_id:
        for c in CheckRepository(conn, clock).events(check_id, 20):
            if c.at >= since and c.to_state:
                changes.append(f"{_ago(c.at, now)}: check {c.from_state} -> {c.to_state}")
    f.add("Recent changes (2 h)", "info", "; ".join(changes[:6]) or "none")
    return changes


# --- Investigations ------------------------------------------------------------------------------------------------


def investigate_check(db: Database, clock: Clock, settings: Settings, check: CheckRecord) -> tuple[str, Findings]:
    f = Findings()
    outcome = _step_rerun(f, db, clock, settings, check)
    host_name, port = endpoint(check)
    pinged, opened = _step_reach(f, settings, host_name, port)
    now = clock.now()
    with db.connect() as conn:
        checks = CheckRepository(conn, clock)
        linked = HostRepository(conn, clock).get(check.host_id) if check.host_id else None
        if linked is not None:
            _step_host(f, linked, now, f"The host it runs on: {linked.name}")
        _step_latency(f, TrendRepository(conn, clock), check, outcome, now)
        answering = _step_network(f, checks, now)
        changes = _step_changes(f, conn, clock, now, linked.id if linked else None, check.id)
    if outcome.outcome in (CheckState.PASS, CheckState.WARN) and check.state is HealthState.HEALTHY and not changes:
        summary = f"It answers ({outcome.observed}) and nothing looks wrong."
    elif outcome.outcome in (CheckState.PASS, CheckState.WARN):
        summary = (
            f"It answers now ({outcome.observed}). If it keeps answering, it recovers and its incident, if any, "
            "resolves by itself."
        )
    elif answering == 0 and is_remote(check.kind, check.target):
        summary = "Nothing on the network answers Sentinel: the problem is probably Sentinel's own network."
    elif linked is not None and linked.state is HealthState.OFFLINE:
        summary = f"{linked.name} is offline (no agent reports): look at that host first."
    elif pinged is False and opened is not True:
        summary = f"{host_name} does not answer at all: it is probably off, rebooting or disconnected."
    elif opened is False:
        summary = f"{host_name} is up but nothing answers on port {port}: the service is down or not listening."
    elif opened is True:
        summary = f"The service accepts connections but answers wrongly ({outcome.observed}): look at the service."
    else:
        summary = f"It still fails ({outcome.observed}); the steps did not narrow it down further."
    return summary, f


def investigate_host(db: Database, clock: Clock, settings: Settings, host: HostRecord) -> tuple[str, Findings]:
    f = Findings()
    now = clock.now()
    _step_host(f, host, now, f"Agent reports from {host.name}")
    with db.connect() as conn:
        linked = [c for c in CheckRepository(conn, clock).list_checks(enabled_only=True) if c.host_id == host.id]
        risks = [r for r in TrendRepository(conn, clock).risks(host.id) if r.level != "ok"]
    answered = None
    if not linked:
        f.add("Its service checks", "info", "none linked to this host (link them with 'Runs on' on a service's page)")
    for check in linked[:LINKED_MAX]:
        outcome = _step_rerun(f, db, clock, settings, check)
        answered = (answered or False) or outcome.outcome in (CheckState.PASS, CheckState.WARN)
    for r in risks:
        f.add(f"Forecast: {r.detail.get('label', r.metric)}", "warn" if r.level == "warn" else "info",
              str(r.detail.get("summary", "")))  # fmt: skip
    with db.connect() as conn:
        changes = _step_changes(f, conn, clock, now, host.id, None)
    silent = host.state in (HealthState.OFFLINE, HealthState.UNKNOWN)
    if silent and answered:
        summary = (
            f"{host.name} answers on the network but its agent does not report: check and restart the agent "
            "(sentinel-agent) on it."
        )
    elif silent and answered is False:
        summary = f"{host.name} does not answer on the network either: it is probably off or disconnected."
    elif silent:
        summary = (
            f"{host.name}'s agent does not report; link its service checks to tell an agent problem from a dead host."
        )
    elif host.state_reasons:
        reasons = "; ".join(f"{r.get('check')} {r.get('observed')}" for r in host.state_reasons[:3])
        summary = f"The agent reports trouble: {reasons}. See the suggested fixes."
    elif any(r.level == "warn" for r in risks):
        summary = "Healthy now, but a forecast reaches a critical level soon: see the forecast steps."
    else:
        services = f" and its {len(linked[:LINKED_MAX])} linked check(s) answer" if answered else ""
        summary = f"Nothing wrong now: the agent reports{services}" + (
            f"; recent change: {changes[0]}" if changes else "."
        )
    return summary, f


def investigate_network(db: Database, clock: Clock, settings: Settings) -> tuple[str, Findings]:
    f = Findings()
    with db.connect() as conn:
        remote = [c for c in CheckRepository(conn, clock).list_checks(enabled_only=True) if is_remote(c.kind, c.target)]
    pings = [c for c in remote if c.kind == "ping"][:LINKED_MAX] or remote[:LINKED_MAX]
    answered = 0
    for check in pings:
        outcome = _step_rerun(f, db, clock, settings, check)
        answered += outcome.outcome in (CheckState.PASS, CheckState.WARN)
    if answered:
        summary = f"{answered} of {len(pings)} targets answer now: Sentinel's network is back (or was briefly down)."
    else:
        summary = "Still nothing answers: check the network connection of the computer Sentinel runs on."
    return summary, f


def investigate(db: Database, clock: Clock, settings: Settings, kind: str, subject_id: str,
                actor: str) -> InvestigationRecord:  # fmt: skip
    started = time.monotonic()
    with db.connect() as conn:
        incident: IncidentRecord | None = None
        if kind == "incident":
            incident = IncidentRepository(conn, clock).get(subject_id)
            if incident is None:
                raise InvestigationError("unknown incident")
        resource_kind = incident.resource_kind if incident else kind
        resource_id = incident.resource_id if incident else subject_id
        check = CheckRepository(conn, clock).get(resource_id) if resource_kind == "check" else None
        host = HostRepository(conn, clock).get(resource_id) if resource_kind == "host" else None
    if resource_kind == "sentinel":
        summary, findings = investigate_network(db, clock, settings)
    elif check is not None:
        summary, findings = investigate_check(db, clock, settings, check)
    elif host is not None:
        summary, findings = investigate_host(db, clock, settings, host)
    else:
        raise InvestigationError(f"unknown {resource_kind}")
    duration = int((time.monotonic() - started) * 1000)
    with db.connect() as conn:
        return TrendRepository(conn, clock).record_investigation(kind, subject_id, actor, summary, findings.steps,
                                                                 duration)  # fmt: skip


def investigation_view(r: InvestigationRecord) -> dict[str, Any]:
    return {"id": r.id, "subject_kind": r.subject_kind, "subject_id": r.subject_id, "created_at": r.created_at,
            "actor": r.actor, "duration_ms": r.duration_ms, "summary": r.summary, "steps": r.steps}  # fmt: skip
