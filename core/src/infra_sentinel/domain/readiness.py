"""Readiness evaluation: is an environment ready to run a test or workflow? (S4, ADR-0012)

Pure and deterministic: requirements plus the evidence Sentinel holds, and the time, give the same results every
time. No I/O, never an LLM. The verdict is `domain.evidence.readiness_verdict` (ADR-0006); this module turns each
requirement into PASS / WARN / FAIL / UNKNOWN with what was observed, what was expected, when it was observed, why,
and what to do about it.

Requirement sources:
- a service check (`check`): its latest result, which must be fresher than `max_age`; optionally a field the HTTP
  check captured (`field` with `equals` or `one_of`, e.g. an application's version or its runner state);
- an enrolled host (`host`): online, with metrics fresher than `max_age`, within the requirement's thresholds (CPU,
  memory, disk use and free space on a mount, temperature, required processes). A host the monitoring rules call
  DEGRADED or CRITICAL for other reasons gives WARN.

Missing, stale or unreported evidence is UNKNOWN, never PASS. A requirement whose dependency (`depends_on`, always an
earlier requirement) is not passing is not evaluated: UNKNOWN, naming the dependency.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from infra_sentinel.domain.evidence import CheckOutcome as VerdictInput
from infra_sentinel.domain.evidence import FreshnessPolicy, classify_freshness, readiness_verdict
from infra_sentinel.domain.states import CheckState, Freshness, HealthState, ReadinessVerdict

OK_STATES = (CheckState.PASS, CheckState.WARN)


@dataclass(frozen=True)
class Requirement:
    name: str
    mandatory: bool
    max_age: dt.timedelta
    depends_on: tuple[str, ...] = ()
    remediation: str | None = None
    check: str | None = None
    field: str | None = None
    equals: str | None = None
    one_of: tuple[str, ...] | None = None
    host: str | None = None
    mount: str = "/"
    max_cpu_pct: float | None = None
    max_mem_pct: float | None = None
    max_disk_pct: float | None = None
    min_disk_free_gb: float | None = None
    max_temp_c: float | None = None
    processes: tuple[str, ...] = ()
    containers: tuple[str, ...] = ()  # Docker containers that must be running and not unhealthy
    devices: tuple[str, ...] = ()  # serial devices that must be attached: ttyACM0, 303a:1001, serial:<USB serial>
    units: tuple[str, ...] = ()  # systemd services that must be running (listed in the agent's "units")
    require_time_sync: bool = False
    max_clock_skew_s: float | None = None

    def source(self) -> dict[str, Any]:
        if self.check is not None:
            return {"check": self.check} | ({"field": self.field} if self.field else {})
        return {"host": self.host}


@dataclass(frozen=True)
class CheckEvidence:
    exists: bool
    enabled: bool = True
    outcome: CheckState | None = None  # latest result
    at: dt.datetime | None = None
    observed: str = ""
    captured: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class HostEvidence:
    exists: bool
    enabled: bool = True
    state: HealthState = HealthState.UNKNOWN
    last_seen_at: dt.datetime | None = None
    observed_at: dt.datetime | None = None  # latest metrics sample
    metrics: Mapping[str, Any] | None = None
    reasons: Sequence[Mapping[str, str]] = ()
    clock_skew_s: float | None = None


@dataclass(frozen=True)
class RequirementResult:
    name: str
    mandatory: bool
    state: CheckState
    observed: str
    expected: str
    observed_at: dt.datetime | None
    rationale: str
    remediation: str | None
    source: dict[str, Any]


@dataclass(frozen=True)
class Evaluation:
    verdict: ReadinessVerdict
    results: tuple[RequirementResult, ...]

    def counts(self) -> dict[str, int]:
        out = {s.value: 0 for s in CheckState}
        for r in self.results:
            out[r.state.value] += 1
        return out


def age_text(delta: dt.timedelta) -> str:
    s = max(0, int(delta.total_seconds()))
    return f"{s} s" if s < 120 else f"{s // 60} min" if s < 7200 else f"{s // 3600} h"


def evaluate(
    requirements: Sequence[Requirement],
    check_evidence: Callable[[str], CheckEvidence],
    host_evidence: Callable[[str], HostEvidence],
    now: dt.datetime,
) -> Evaluation:
    results: list[RequirementResult] = []
    by_name: dict[str, RequirementResult] = {}
    for req in requirements:
        blocking = [by_name[d] for d in req.depends_on if d in by_name and by_name[d].state not in OK_STATES]
        if blocking:
            dep = blocking[0]
            result = _result(
                req,
                CheckState.UNKNOWN,
                "not evaluated",
                _expected(req),
                None,
                f"depends on {dep.name}, which is {dep.state.value}",
                req.remediation or f"resolve {dep.name} first",
            )
        elif req.check is not None:
            result = _evaluate_check(req, check_evidence(req.check), now)
        else:
            assert req.host is not None  # noqa: S101 (guaranteed by profile validation)
            result = _evaluate_host(req, host_evidence(req.host), now)
        results.append(result)
        by_name[req.name] = result
    verdict = readiness_verdict([VerdictInput(r.name, r.mandatory, r.state) for r in results])
    return Evaluation(verdict, tuple(results))


def changes(previous: Sequence[tuple[str, str]], current: Sequence[tuple[str, str]]) -> list[dict[str, str | None]]:
    """What differs between two runs, as (name, state) pairs: changed states, added and removed requirements."""
    before, after = dict(previous), dict(current)
    out: list[dict[str, str | None]] = []
    for name, state in current:
        if before.get(name) != state:
            out.append({"name": name, "from": before.get(name), "to": state})
    out += [{"name": n, "from": s, "to": None} for n, s in previous if n not in after]
    return out


# --- Service checks -------------------------------------------------------------------------------------------------


def _expected(req: Requirement) -> str:
    if req.check is not None:
        text = f"check {req.check} passing, result under {age_text(req.max_age)} old"
        if req.field and req.equals is not None:
            text += f", {req.field} = {req.equals}"
        elif req.field and req.one_of:
            text += f", {req.field} one of {', '.join(req.one_of)}"
        return text
    parts = [f"host {req.host} online, metrics under {age_text(req.max_age)} old"]
    if req.max_cpu_pct is not None:
        parts.append(f"CPU <= {req.max_cpu_pct:g}%")
    if req.max_mem_pct is not None:
        parts.append(f"memory <= {req.max_mem_pct:g}%")
    if req.max_disk_pct is not None:
        parts.append(f"disk {req.mount} <= {req.max_disk_pct:g}% used")
    if req.min_disk_free_gb is not None:
        parts.append(f"disk {req.mount} >= {req.min_disk_free_gb:g} GB free")
    if req.max_temp_c is not None:
        parts.append(f"temperature <= {req.max_temp_c:g} C")
    if req.processes:
        parts.append(f"running: {', '.join(req.processes)}")
    if req.containers:
        parts.append(f"containers up: {', '.join(req.containers)}")
    if req.devices:
        parts.append(f"attached: {', '.join(req.devices)}")
    if req.units:
        parts.append(f"services running: {', '.join(req.units)}")
    if req.require_time_sync:
        parts.append("clock synchronised")
    if req.max_clock_skew_s is not None:
        parts.append(f"clock within {req.max_clock_skew_s:g} s of Sentinel")
    return ", ".join(parts)


def device_matches(spec: str, device: Mapping[str, Any]) -> bool:
    """The agent's device spec rules: a tty name, USB vendor:product, or serial:<USB serial>."""
    if spec.startswith("serial:"):
        return device.get("serial") == spec[7:]
    if ":" in spec:
        return f"{device.get('vendor_id', '')}:{device.get('product_id', '')}".lower() == spec.lower()
    return device.get("tty") == spec


def _result(
    req: Requirement,
    state: CheckState,
    observed: str,
    expected: str,
    at: dt.datetime | None,
    rationale: str,
    remediation: str | None,
) -> RequirementResult:
    return RequirementResult(
        req.name,
        req.mandatory,
        state,
        observed[:300],
        expected[:300],
        at,
        rationale[:300],
        None if state is CheckState.PASS else (remediation or "")[:300] or None,
        req.source(),
    )


def _evaluate_check(req: Requirement, ev: CheckEvidence, now: dt.datetime) -> RequirementResult:
    expected = _expected(req)
    name = req.check
    if not ev.exists:
        return _result(
            req,
            CheckState.UNKNOWN,
            "no such check",
            expected,
            None,
            f"the profile refers to check {name}, which is not configured",
            f"add it with `sentinel check add --name {name} ...` or fix the profile",
        )
    if not ev.enabled:
        return _result(
            req,
            CheckState.UNKNOWN,
            "check disabled",
            expected,
            None,
            f"check {name} is disabled, so there is no current evidence",
            req.remediation or f"enable it: `sentinel check enable {name}`",
        )
    if ev.outcome is None or ev.at is None:
        return _result(
            req,
            CheckState.UNKNOWN,
            "no result yet",
            expected,
            None,
            f"check {name} has not run yet",
            req.remediation or "wait for its first run, or run with refresh",
        )
    freshness = classify_freshness(ev.at, now, FreshnessPolicy(req.max_age))
    age = age_text(now - ev.at)
    if freshness is not Freshness.FRESH:
        return _result(
            req,
            CheckState.UNKNOWN,
            f"{ev.observed} ({age} ago)",
            expected,
            ev.at,
            f"the latest result of {name} is {freshness.value.lower()} ({age} old): it says nothing about now",
            "run with refresh, and check that Sentinel's scheduler is running",
        )
    state, observed = ev.outcome, ev.observed
    if state in OK_STATES and req.field:
        value = ev.captured.get(req.field)
        if value is None:
            return _result(
                req,
                CheckState.UNKNOWN,
                f"{ev.observed} (no {req.field})",
                expected,
                ev.at,
                f"check {name} did not report {req.field}",
                f"make the check capture it (`--capture {req.field}`)",
            )
        wanted = (req.equals,) if req.equals is not None else req.one_of or ()
        if value not in wanted:
            return _result(
                req,
                CheckState.FAIL,
                f"{req.field} = {value}",
                expected,
                ev.at,
                f"{name} reports {req.field} = {value}, not {' or '.join(wanted)}",
                req.remediation,
            )
        observed = f"{req.field} = {value}"
    rationale = {
        CheckState.PASS: f"check {name} passed {age} ago",
        CheckState.WARN: f"check {name} passed with a warning {age} ago: {ev.observed}",
        CheckState.FAIL: f"check {name} failed {age} ago: {ev.observed}",
        CheckState.UNKNOWN: f"check {name} could not judge {age} ago: {ev.observed}",
    }[state]
    return _result(req, state, observed, expected, ev.at, rationale, req.remediation)


# --- Hosts ----------------------------------------------------------------------------------------------------------


def _inventory(
    req: Requirement, m: Mapping[str, Any], ev: HostEvidence, violations: list[str], seen: list[str], missing: list[str]
) -> None:
    """Containers, devices, services and the clock, for a host requirement."""
    containers = m.get("containers")
    for name in req.containers:
        if not isinstance(containers, Mapping):
            missing.append("containers (enable docker in the agent)")
            break
        c = containers.get(name)
        if not isinstance(c, Mapping):
            why = "down: Docker not running" if m.get("docker_stopped") is True else "not found"
            violations.append(f"container {name} {why}")
        elif c.get("state") != "running":
            violations.append(f"container {name} {c.get('state')}")
        elif c.get("health") == "unhealthy":
            violations.append(f"container {name} unhealthy")
        else:
            seen.append(f"{name} up")
    devices = m.get("serial_devices")
    usb = m.get("usb_devices")  # agent 0.5: any USB device, with or without a serial port
    for spec in req.devices:
        if not isinstance(devices, list) and not isinstance(usb, list):
            missing.append("serial devices")
            break
        hits = [d.get("tty") for d in devices or [] if isinstance(d, Mapping) and device_matches(spec, d)]
        hits = hits or [f"USB {d.get('port')}" for d in usb or [] if isinstance(d, Mapping) and device_matches(spec, d)]
        if hits:
            seen.append(f"{spec} on {hits[0]}")
        else:
            violations.append(f"{spec} not attached")
    units = m.get("units") or {}
    for unit in req.units:
        state = units.get(unit) if isinstance(units, Mapping) else None
        if state is None or state == "unknown":
            missing.append(f"service {unit}")
        elif state != "running":
            violations.append(f"service {unit} {state}")
        else:
            seen.append(f"{unit} running")
    if req.require_time_sync:
        synced = m.get("time_synced")
        if synced is None:
            missing.append("clock sync")
        elif synced is False:
            violations.append("clock not synchronised")
        else:
            seen.append("clock synchronised")
    if req.max_clock_skew_s is not None:
        if ev.clock_skew_s is None:
            missing.append("clock offset")
        elif abs(ev.clock_skew_s) > req.max_clock_skew_s:
            violations.append(f"clock {ev.clock_skew_s:+.0f} s from Sentinel (above {req.max_clock_skew_s:g} s)")
        else:
            seen.append(f"clock offset {ev.clock_skew_s:+.0f} s")


def _evaluate_host(req: Requirement, ev: HostEvidence, now: dt.datetime) -> RequirementResult:
    expected = _expected(req)
    name = req.host
    if not ev.exists:
        return _result(
            req,
            CheckState.UNKNOWN,
            "not enrolled",
            expected,
            None,
            f"host {name} is not enrolled, so its resources cannot be verified",
            req.remediation or f"enroll it: `sentinel host add --name {name}` and install the Node Agent",
        )
    if not ev.enabled:
        return _result(
            req,
            CheckState.UNKNOWN,
            "monitoring disabled",
            expected,
            None,
            f"monitoring of {name} is disabled",
            f"`sentinel host enable {name}`",
        )
    if ev.last_seen_at is None:
        return _result(
            req,
            CheckState.UNKNOWN,
            "never reported",
            expected,
            None,
            f"the Node Agent on {name} has never reported",
            req.remediation or "start the Node Agent",
        )
    if ev.state is HealthState.OFFLINE:
        return _result(
            req,
            CheckState.FAIL,
            f"offline, last report {age_text(now - ev.last_seen_at)} ago",
            expected,
            ev.last_seen_at,
            f"{name} is not reporting: it is down or unreachable",
            req.remediation or f"power on or reconnect {name}",
        )
    freshness = classify_freshness(ev.observed_at, now, FreshnessPolicy(req.max_age))
    if freshness is not Freshness.FRESH or ev.metrics is None:
        return _result(
            req,
            CheckState.UNKNOWN,
            f"metrics {freshness.value.lower()}",
            expected,
            ev.observed_at,
            f"no metrics from {name} newer than {age_text(req.max_age)}",
            req.remediation or "check the Node Agent",
        )
    m = ev.metrics
    violations: list[str] = []
    seen: list[str] = []
    missing: list[str] = []

    def limit(label: str, value: Any, bound: float | None, upper: bool, unit: str) -> None:
        if bound is None:
            return
        if not isinstance(value, int | float) or isinstance(value, bool):
            missing.append(label)
            return
        text = f"{label} {value:g}{unit}"
        seen.append(text)
        if (value > bound) if upper else (value < bound):
            violations.append(f"{text} ({'above' if upper else 'below'} {bound:g}{unit})")

    disk = (m.get("disks") or {}).get(req.mount) or {}
    free_gb = disk["free_bytes"] / 1e9 if isinstance(disk.get("free_bytes"), int | float) else None
    limit("CPU", m.get("cpu_used_pct"), req.max_cpu_pct, True, "%")
    limit("memory", m.get("mem_used_pct"), req.max_mem_pct, True, "%")
    limit(f"disk {req.mount}", disk.get("used_pct"), req.max_disk_pct, True, "% used")
    limit(
        f"disk {req.mount}", round(free_gb, 1) if free_gb is not None else None, req.min_disk_free_gb, False, " GB free"
    )
    limit("temperature", m.get("temp_c"), req.max_temp_c, True, " C")
    running = m.get("processes") or {}
    for proc in req.processes:
        count = running.get(proc)
        if count is None:
            missing.append(f"process {proc}")
        elif not isinstance(count, int) or count < 1:
            violations.append(f"{proc} not running")
        else:
            seen.append(f"{proc} running")
    _inventory(req, m, ev, violations, seen, missing)
    if violations:
        return _result(
            req,
            CheckState.FAIL,
            "; ".join(violations),
            expected,
            ev.observed_at,
            f"{name} does not meet the profile's limits",
            req.remediation,
        )
    if missing:
        return _result(
            req,
            CheckState.UNKNOWN,
            f"not reported: {', '.join(missing)}",
            expected,
            ev.observed_at,
            f"the Node Agent on {name} does not report {', '.join(missing)}",
            req.remediation or "add it to the Node Agent's `processes` setting (agent config file)",
        )
    observed = "; ".join(seen) or "online"
    if ev.state in (HealthState.DEGRADED, HealthState.CRITICAL):
        why = "; ".join(f"{r.get('check')} {r.get('observed')}" for r in ev.reasons[:3])
        return _result(
            req,
            CheckState.WARN,
            observed,
            expected,
            ev.observed_at,
            f"within the profile's limits, but monitoring reports {name} {ev.state.value}: {why}",
            req.remediation,
        )
    return _result(
        req,
        CheckState.PASS,
        observed,
        expected,
        ev.observed_at,
        f"{name} is online and within the profile's limits",
        req.remediation,
    )
