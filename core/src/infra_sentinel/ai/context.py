"""Evidence for the model: minimal, structured, redacted, each item with an id (E1, E2, ...), a time and a source.

Only what Sentinel itself observed goes in: states, reasons, results, metrics, timelines. Never credentials, tokens,
credential file locations, notification channel targets, the audit trail or the settings. URLs lose their user info
and query strings, and every text passes through the log redaction patterns as a last line of defence.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sqlite3
from typing import Any

from infra_sentinel.clock import Clock, isoformat_z
from infra_sentinel.correlation import correlations
from infra_sentinel.db.repositories.checks import CheckRecord, CheckRepository
from infra_sentinel.db.repositories.hosts import HostRecord, HostRepository
from infra_sentinel.db.repositories.incidents import IncidentRecord, IncidentRepository
from infra_sentinel.db.repositories.notifications import NotificationRepository
from infra_sentinel.db.repositories.readiness import ProfileRecord, ReadinessRepository
from infra_sentinel.db.repositories.trends import TrendRepository
from infra_sentinel.domain.states import HealthState
from infra_sentinel.security.tokens import redact
from infra_sentinel.trends import usual_range

ITEMS_MAX = 80
ITEM_TEXT_MAX = 400
_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]*@")
_URL_QUERY = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s?#]*)\?[^\s#]*")
_PATHS = re.compile(r"(?:~|/(?:Users|home|root|etc|var|private))/[^\s,;)\"']*")


def clean(value: Any, limit: int = ITEM_TEXT_MAX) -> str:
    text = str(value)
    text = _URL_USERINFO.sub(r"\1***@", text)
    text = _URL_QUERY.sub(r"\1?***", text)
    text = _PATHS.sub("<path>", text)  # local file locations (credential files among them) are not evidence
    text = redact(" ".join(text.split()))
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


class Evidence:
    def __init__(self, now: dt.datetime) -> None:
        self.now = now
        self.items: list[dict[str, str]] = []

    def add(self, at: str | dt.datetime | None, source: str, text: str) -> str | None:
        if len(self.items) >= ITEMS_MAX:
            return None
        when = isoformat_z(at) if isinstance(at, dt.datetime) else (at or isoformat_z(self.now))
        item = {"id": f"E{len(self.items) + 1}", "at": when, "source": clean(source, 80), "text": clean(text)}
        self.items.append(item)
        return item["id"]

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.items, sort_keys=True).encode()).hexdigest()[:16]

    def index(self) -> dict[str, dict[str, str]]:
        return {i["id"]: {"at": i["at"], "source": i["source"], "text": i["text"]} for i in self.items}

    def message(self, task: str) -> str:
        return json.dumps(
            {"now": isoformat_z(self.now), "task": task, "evidence": self.items}, ensure_ascii=False, indent=0
        )


# --- Resources ------------------------------------------------------------------------------------------------------


def _mb(value: Any) -> str:
    n = _num(value)
    return "?" if n is None else f"{n / 1e6:.1f} MB"


def _stats(values: list[float]) -> str:
    return f"avg {sum(values) / len(values):.0f}, min {min(values):.0f}, max {max(values):.0f}"


def host_evidence(ev: Evidence, repo: HostRepository, host: HostRecord, since: dt.datetime) -> None:
    src = f"host {host.name}"
    role = f" ({host.role})" if host.role else ""
    ev.add(
        host.state_since,
        src,
        f"Host {host.name}{role} is {host.state.value} since {host.state_since}; "
        f"last report {host.last_seen_at or 'never'}"
        f"; agent {host.agent_version or '-'} on {host.hostname or '-'}"
        + (f"; clock offset from Sentinel {host.clock_skew_s:+.1f} s" if host.clock_skew_s is not None else ""),
    )
    for r in host.state_reasons[:8]:
        ev.add(
            host.state_since,
            src,
            f"Rule {r.get('check')}: {r.get('observed')} (expected {r.get('expected')}, {r.get('level', '')})",
        )
    sample = repo.latest_sample(host.id)
    if sample is not None:
        m = sample.metrics
        facts = [
            f"{label} {m[key]:.0f}{unit}"
            for label, key, unit in (
                ("CPU", "cpu_used_pct", "%"),
                ("memory", "mem_used_pct", "%"),
                ("swap", "swap_used_pct", "%"),
                ("temperature", "temp_c", " C"),
            )
            if _num(m.get(key)) is not None
        ]
        if _num(m.get("load_1m")) is not None:
            facts.append(f"load {m.get('load_1m')}/{m.get('load_5m')}/{m.get('load_15m')}")
        if _num(m.get("uptime_s")) is not None:
            facts.append(f"up {m['uptime_s'] / 3600:.1f} h")
        ev.add(sample.observed_at, src, "Latest sample: " + (", ".join(facts) or "no core metrics"))
        disks = [
            f"{mount} {d.get('used_pct', '?')}% used{' READ-ONLY' if d.get('read_only') else ''}"
            for mount, d in sorted((m.get("disks") or {}).items())
            if isinstance(d, dict)
        ]
        if disks:
            ev.add(sample.observed_at, src, "Disks: " + "; ".join(disks[:6]))
        inventory = []
        if isinstance(m.get("containers"), dict):
            inventory.append(
                "containers "
                + ", ".join(
                    f"{n} {c.get('state')}{'/' + str(c.get('health')) if c.get('health') not in (None, 'none') else ''}"
                    for n, c in list(m["containers"].items())[:12]
                    if isinstance(c, dict)
                )
            )
        if isinstance(m.get("units"), dict) and m["units"]:
            inventory.append("services " + ", ".join(f"{u} {s}" for u, s in list(m["units"].items())[:12]))
        if isinstance(m.get("serial_devices"), list):
            inventory.append(
                "serial devices "
                + (
                    ", ".join(
                        f"{d.get('tty')} {d.get('vendor_id', '?')}:{d.get('product_id', '?')}"
                        for d in m["serial_devices"][:8]
                        if isinstance(d, dict)
                    )
                    or "none"
                )
            )
        if isinstance(m.get("processes"), dict) and m["processes"]:
            inventory.append("processes " + ", ".join(f"{k} x{v}" for k, v in list(m["processes"].items())[:10]))
        if inventory:
            ev.add(sample.observed_at, src, "Inventory: " + "; ".join(inventory))
        kernel = []
        if m.get("time_synced") is not None:
            kernel.append("clock synchronised" if m["time_synced"] else "clock NOT synchronised")
        if isinstance(m.get("oom_kills_1h"), int):
            kernel.append(f"{m['oom_kills_1h']} OOM kill(s) in the last hour")
        if isinstance(m.get("fs_errors"), dict) and any(m["fs_errors"].values()):
            kernel.append("filesystem errors " + ", ".join(f"{k} {v}" for k, v in m["fs_errors"].items() if v))
        tainted = m.get("kernel_tainted")
        if isinstance(tainted, dict) and (tainted.get("oops") or tainted.get("warning")):
            kernel.append("kernel " + ("oops" if tainted.get("oops") else "warning") + " since boot")
        power = m.get("throttling")
        if isinstance(power, dict) and power:
            flags = [k for k, v in power.items() if v is True]
            kernel.append("power flags: " + (", ".join(flags) if flags else "none set"))
        if kernel:
            ev.add(sample.observed_at, src, "Kernel and clock: " + "; ".join(kernel))
        platform = m.get("platform")
        if isinstance(platform, dict) and platform:
            ev.add(sample.observed_at, src, "Platform: " + ", ".join(f"{k} {v}" for k, v in platform.items()))
        io = []
        if isinstance(m.get("net"), dict):
            io.append(f"network in {_mb(m['net'].get('rx_bps'))}/s, out {_mb(m['net'].get('tx_bps'))}/s")
        if isinstance(m.get("disk_io"), dict):
            d = m["disk_io"]
            io.append(f"disk read {_mb(d.get('read_bps'))}/s, write {_mb(d.get('write_bps'))}/s")
        if io:
            ev.add(sample.observed_at, src, "Throughput: " + "; ".join(io))
        top = m.get("top_processes")
        if isinstance(top, list) and top:
            ev.add(
                sample.observed_at,
                src,
                "Largest memory users: "
                + ", ".join(
                    f"{t.get('name')} x{t.get('count')} {_mb(t.get('rss_bytes'))}"
                    for t in top[:6]
                    if isinstance(t, dict)
                ),
            )
        if sample.errors:
            ev.add(
                sample.observed_at,
                src,
                "Agent collection errors: "
                + "; ".join(f"{e.get('collector', '?')}: {e.get('message', '?')}" for e in sample.errors[:5]),
            )
    window = repo.samples(host.id, isoformat_z(since), 2000)
    if len(window) >= 2:
        parts = []
        for label, key in (("CPU %", "cpu_used_pct"), ("memory %", "mem_used_pct"), ("temperature C", "temp_c")):
            values = [v for v in (_num(s.metrics.get(key)) for s in window) if v is not None]
            if values:
                parts.append(f"{label} {_stats(values)}")
        if parts:
            ev.add(
                window[-1].observed_at,
                src,
                f"{len(window)} samples from {window[0].observed_at} to {window[-1].observed_at}: " + "; ".join(parts),
            )
    for e in reversed(repo.events(host.id, 12)):
        if e.at >= isoformat_z(since):
            change = f" {e.from_state} -> {e.to_state}" if e.to_state else ""
            reasons = e.detail.get("reasons") if isinstance(e.detail, dict) else None
            why = ("; " + "; ".join(f"{r.get('check')} {r.get('observed')}" for r in reasons[:3])) if reasons else ""
            ev.add(e.at, src, f"Host event {e.event}{change}{why}")


def trend_evidence(ev: Evidence, conn: sqlite3.Connection, clock: Clock, host: HostRecord, risky_only: bool) -> None:
    """What is usual for the host (7 days of hourly averages) and its forecasts (S8)."""
    now = clock.now()
    src = f"host {host.name}"
    repo = TrendRepository(conn, clock)
    if not risky_only:
        week = repo.host_rollups(host.id, isoformat_z(now - dt.timedelta(days=7)))
        parts = []
        for name, key, unit in (("CPU", "cpu", "%"), ("memory", "mem", "%"), ("temperature", "temp", " C")):
            usual = usual_range([float(r.data[key][0]) for r in week if isinstance(r.data.get(key), list)])
            if usual:
                parts.append(f"{name} {usual['p10']:.0f}-{usual['p90']:.0f}{unit} (median {usual['p50']:.0f})")
        if parts:
            ev.add(now, src, "Usual over the last 7 days (hourly averages, 10th-90th percentile): " + "; ".join(parts))
    for r in repo.risks(host.id):
        if r.computable and (r.level != "ok" or not risky_only):
            ev.add(
                r.computed_at,
                src,
                f"Forecast ({r.level}, fit r2 {r.r2} over {r.window_days:g} days): {r.detail.get('summary')}",
            )


def check_evidence(ev: Evidence, repo: CheckRepository, check: CheckRecord, since: dt.datetime) -> None:
    src = f"service {check.name}"
    ev.add(
        check.state_since,
        src,
        f"Service check {check.name} ({check.kind} {check.target}, every {check.interval_s} s, timeout "
        f"{check.timeout_s} s) is {check.state.value} since {check.state_since}",
    )
    results = repo.results(check.id, 60)
    if results:
        # Runs of equal outcomes, oldest first: "PASS x12 (10:00-10:11), FAIL x3 (10:12-10:14)".
        runs: list[list[Any]] = []
        for r in results:
            if runs and runs[-1][0] == r.outcome.value:
                runs[-1][1] += 1
                runs[-1][3] = r.at
            else:
                runs.append([r.outcome.value, 1, r.at, r.at])
        ev.add(
            results[-1].at,
            src,
            f"Last {len(results)} results: " + ", ".join(f"{o} x{n} ({a} to {b})" for o, n, a, b in runs[-8:]),
        )
        latencies = [r.latency_ms for r in results if r.latency_ms is not None]
        if latencies:
            ev.add(results[-1].at, src, f"Latency over those results: {_stats(latencies)} ms")
        shown: set[str] = set()
        for r in reversed(results):  # the latest result of each distinct observation, newest first
            if r.observed in shown or len(shown) >= 4:
                continue
            shown.add(r.observed)
            error = f"; error {r.error}" if r.error else ""
            ev.add(r.at, src, f"Result {r.outcome.value}: {r.observed} (expected {r.expected}){error}")
        captured = (results[-1].data or {}).get("captured")
        if isinstance(captured, dict) and captured:
            ev.add(results[-1].at, src, "Captured fields: " + ", ".join(f"{k}={v}" for k, v in captured.items()))
        data = results[-1].data or {}
        if check.kind == "jenkins" and "executors_total" in data:
            ev.add(
                results[-1].at,
                src,
                f"Jenkins executors {data.get('executors_busy')}/{data.get('executors_total')} busy, nodes online "
                f"{data.get('nodes_online')}/{data.get('nodes')}, queue {data.get('queue')} "
                f"({data.get('queue_stuck')} stuck)",
            )
    for e in reversed(repo.events(check.id, 12)):
        if e.at >= isoformat_z(since):
            change = f" {e.from_state} -> {e.to_state}" if e.to_state else ""
            ev.add(e.at, src, f"Service event {e.event}{change}")


def lab_evidence(ev: Evidence, conn: sqlite3.Connection, clock: Clock, exclude: str | None = None) -> None:
    """Everything else that is not healthy right now, and the other open incidents: for correlation."""
    hosts = HostRepository(conn, clock)
    for h in hosts.list_hosts(enabled_only=True):
        if h.state is not HealthState.HEALTHY and h.id != exclude:
            why = "; ".join(f"{r.get('check')} {r.get('observed')}" for r in h.state_reasons[:3])
            ev.add(
                h.state_since,
                f"host {h.name}",
                f"Also: host {h.name} is {h.state.value}" + (f" ({why})" if why else ""),
            )
    checks = CheckRepository(conn, clock)
    for c in checks.list_checks(enabled_only=True):
        if c.state is not HealthState.HEALTHY and c.id != exclude:
            latest = checks.latest(c.id)
            ev.add(
                latest.at if latest else c.state_since,
                f"service {c.name}",
                f"Also: service {c.name} ({c.kind} {c.target}) is {c.state.value}"
                + (f": {latest.observed}" if latest else ""),
            )
    for i in IncidentRepository(conn, clock).active():
        if i.id != exclude:
            ev.add(
                i.started_at,
                f"incident {i.id}",
                f"Also open: {i.severity.value} incident '{i.title}' since {i.started_at}: {i.summary}",
            )


# --- Subjects -------------------------------------------------------------------------------------------------------


def incident_context(conn: sqlite3.Connection, clock: Clock, incident: IncidentRecord) -> Evidence:
    now = clock.now()
    ev = Evidence(now)
    repo = IncidentRepository(conn, clock)
    state = incident.status.lower()
    ack = (
        f"; acknowledged by {incident.acknowledged_by} at {incident.acknowledged_at}"
        if incident.acknowledged_at
        else ""
    )
    ev.add(
        incident.started_at,
        f"incident {incident.id}",
        f"{incident.severity.value} incident '{incident.title}' on {incident.resource_kind} {incident.resource_name}: "
        f"{incident.summary}. Problem began {incident.started_at}, incident opened {incident.opened_at}, {state}, "
        f"resource now {incident.current_state.value}, last observed {incident.last_observed_at}"
        f"{ack}; reopened {incident.reopen_count} time(s)"
        + (f"; resolved {incident.resolved_at}: {incident.resolution}" if incident.resolved_at else ""),
    )
    for r in (incident.evidence.get("reasons") or [])[:8]:
        if isinstance(r, dict):
            ev.add(
                incident.evidence.get("state_since"),
                f"incident {incident.id}",
                f"Evidence at opening: {r.get('check')} {r.get('observed')} (expected {r.get('expected')})",
            )
    latest = incident.evidence.get("latest")
    if isinstance(latest, dict):
        ev.add(
            latest.get("at"),
            f"incident {incident.id}",
            f"Evidence at opening: {latest.get('outcome')} {latest.get('observed')} (expected {latest.get('expected')})"
            + (f"; error {latest.get('error')}" if latest.get("error") else ""),
        )
    for e in reversed(repo.events(incident.id, 15)):
        detail = {
            k: v
            for k, v in e.detail.items()
            if k in ("state", "severity", "summary", "reason", "resolution", "note", "from", "to", "by")
        }
        ev.add(e.at, f"incident {incident.id}", f"Timeline: {e.event}" + (f" {json.dumps(detail)}" if detail else ""))
    sent = NotificationRepository(conn, clock).history(20, incident_id=incident.id)
    if sent:
        delivered = sum(1 for n in sent if n.status == "sent")
        ev.add(
            sent[0].created_at, "notifications", f"{len(sent)} notification(s) for this incident, {delivered} delivered"
        )
    since = dt.datetime.fromisoformat(incident.started_at) - dt.timedelta(minutes=30)
    if incident.resource_kind == "host":
        hosts = HostRepository(conn, clock)
        host = hosts.get(incident.resource_id)
        if host is not None:
            host_evidence(ev, hosts, host, since)
            trend_evidence(ev, conn, clock, host, risky_only=False)
    elif incident.resource_kind == "check":
        checks = CheckRepository(conn, clock)
        check = checks.get(incident.resource_id)
        if check is not None:
            check_evidence(ev, checks, check, since)
            runs_on = HostRepository(conn, clock).get(check.host_id) if check.host_id else None
            if runs_on is not None:
                ev.add(
                    runs_on.state_since,
                    f"host {runs_on.name}",
                    f"Service {check.name} runs on host {runs_on.name}: {runs_on.state.value} since "
                    f"{runs_on.state_since}",
                )
    elif incident.resource_kind == "sentinel":
        checks = CheckRepository(conn, clock)
        for c in checks.list_checks(enabled_only=True):
            latest = checks.latest(c.id)
            ev.add(
                latest.at if latest else c.state_since,
                f"service {c.name}",
                f"Service {c.name} ({c.kind} {c.target}) is {c.state.value}"
                + (f": {latest.observed}" if latest else ""),
            )
    insight_evidence(ev, conn, clock, incident)
    lab_evidence(ev, conn, clock, exclude=incident.resource_id if incident.resource_kind != "sentinel" else None)
    return ev


def insight_evidence(ev: Evidence, conn: sqlite3.Connection, clock: Clock, incident: IncidentRecord) -> None:
    """How Sentinel relates the incident to others, and its latest read-only investigation (S8)."""
    now = clock.now()
    if incident.active:
        for r in correlations(conn, clock).get(incident.id, [])[:5]:
            kind = {"cause": "Probable cause", "effect": "Probably caused by this"}.get(r.kind, "Related")
            ev.add(now, "correlation", f"{kind}: {r.text}")
    for inv in TrendRepository(conn, clock).investigations("incident", incident.id, 1):
        ev.add(inv.created_at, f"investigation {inv.id}", f"Read-only investigation by {inv.actor}: {inv.summary}")
        for step in inv.steps[:8]:
            ev.add(
                inv.created_at,
                f"investigation {inv.id}",
                f"Step '{step.get('title')}': {step.get('status')}: {step.get('finding')}",
            )


def readiness_context(conn: sqlite3.Connection, clock: Clock, profile: ProfileRecord) -> Evidence:
    ev = Evidence(clock.now())
    repo = ReadinessRepository(conn, clock)
    runs = repo.runs(profile.id, 2)
    src = f"readiness {profile.name}"
    if not runs:
        ev.add(profile.updated_at, src, f"Profile '{profile.title}' has never been evaluated")
        return ev
    run = runs[0]
    counts = ", ".join(f"{k} {v}" for k, v in run.counts.items())
    ev.add(
        run.finished_at,
        src,
        f"Profile '{profile.title}' verdict {run.verdict.value} at {run.finished_at} ({run.trigger}, "
        f"{'checks re-run first' if run.refreshed else 'from stored evidence'}); requirements: {counts}",
    )
    if len(runs) > 1:
        ev.add(runs[1].finished_at, src, f"Previous verdict {runs[1].verdict.value} at {runs[1].finished_at}")
    for r in repo.results(run.id):
        kind = "mandatory" if r.mandatory else "optional"
        fix = f"; suggested fix: {r.remediation}" if r.remediation and r.state.value != "PASS" else ""
        ev.add(
            r.observed_at or run.finished_at,
            src,
            f"Requirement {r.name} ({kind}) {r.state.value}: observed {r.observed}; expected {r.expected}; "
            f"{r.rationale}{fix}",
        )
    lab_evidence(ev, conn, clock)
    return ev


def status_context(conn: sqlite3.Connection, clock: Clock) -> Evidence:
    """A snapshot of the whole lab, for a free question."""
    now = clock.now()
    ev = Evidence(now)
    hosts = HostRepository(conn, clock)
    for h in hosts.list_hosts(enabled_only=True):
        host_evidence(ev, hosts, h, now - dt.timedelta(hours=1))
        trend_evidence(ev, conn, clock, h, risky_only=True)
    checks = CheckRepository(conn, clock)
    for c in checks.list_checks(enabled_only=True):
        results = checks.results(c.id, 20)
        latest = results[-1] if results else None
        passed = sum(1 for r in results if r.outcome.value in ("PASS", "WARN"))
        latency = [r.latency_ms for r in results if r.latency_ms is not None]
        ev.add(
            latest.at if latest else c.state_since,
            f"service {c.name}",
            f"Service {c.name} ({c.kind} {c.target}) is {c.state.value} since {c.state_since}"
            + (f"; latest: {latest.observed}" if latest else "; not run yet")
            + (f"; {passed} of the last {len(results)} runs answered" if results else "")
            + (f"; latency {_stats(latency)} ms" if latency else ""),
        )
    incidents = IncidentRepository(conn, clock)
    active = incidents.active()
    ev.add(now, "incidents", f"{len(active)} open incident(s)")
    for i in active[:10]:
        ack = "acknowledged" if i.acknowledged_at else "not acknowledged"
        ev.add(
            i.started_at,
            f"incident {i.id}",
            f"Open {i.severity.value} incident '{i.title}' since {i.started_at}, {ack}: {i.summary}",
        )
    day = isoformat_z(now - dt.timedelta(hours=24))
    for i in incidents.list_incidents("resolved", 10):
        if i.resolved_at and i.resolved_at >= day:
            ev.add(
                i.resolved_at,
                f"incident {i.id}",
                f"Resolved {i.severity.value} incident '{i.title}' ({i.started_at} to {i.resolved_at}): "
                f"{i.resolution or i.summary}",
            )
    readiness = ReadinessRepository(conn, clock)
    for p in readiness.profiles():
        verdict = p.last_verdict.value if p.last_verdict else "never evaluated"
        ev.add(p.last_evaluated_at, f"readiness {p.name}", f"Readiness profile '{p.title}': {verdict}")
    for ch in NotificationRepository(conn, clock).channels():
        if ch.enabled and ch.failing:
            ev.add(ch.last_failure_at, "notifications", f"Notification channel {ch.name} ({ch.kind}) is failing")
    return ev
