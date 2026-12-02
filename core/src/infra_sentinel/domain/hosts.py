"""Host state from Node Agent evidence: deterministic, explained, pessimistic about missing data (ADR-0006).

Order of judgement:
1. never reported                        -> UNKNOWN
2. no report for longer than offline_after -> OFFLINE
3. latest metrics not FRESH              -> UNKNOWN (stale, missing or untrustworthy timestamp)
4. otherwise the worst threshold breach (DEGRADED / CRITICAL), collector errors (DEGRADED) and missing configured
   processes (CRITICAL); no breach means HEALTHY.

Every non-healthy state comes with reasons that name the check, the observed value and the expectation.

Inventory and kernel (S6+): required Docker containers, serial devices and systemd services that are missing or not
running are CRITICAL, as is a filesystem the kernel remounted read-only; an unhealthy or restarting container, an
unsynchronised clock (or one more than `clock_skew_warn` away from Sentinel's), filesystem errors, a kernel oops and
out-of-memory kills in the last hour are DEGRADED. A clock `clock_skew_crit` away is CRITICAL.

Value hysteresis (S3): once a threshold is crossed, the level holds until the value falls below the threshold minus
`clear_margin` (for example CPU warns at 85 % and clears below 80 %), so a value hovering at a limit does not flap.
The caller passes the previous levels per check. Sustained-duration windows belong to the incident rules
(domain/incidents.py).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from infra_sentinel.clock import require_aware
from infra_sentinel.domain.evidence import FreshnessPolicy, classify_freshness, combine_health
from infra_sentinel.domain.states import Freshness, HealthState


@dataclass(frozen=True)
class Threshold:
    warn: float
    crit: float
    clear_margin: float = 5.0  # a crossed level clears only below (threshold - clear_margin)


@dataclass(frozen=True)
class HostPolicy:
    stale_after: dt.timedelta = dt.timedelta(seconds=75)
    offline_after: dt.timedelta = dt.timedelta(seconds=120)
    cpu: Threshold = field(default_factory=lambda: Threshold(85, 95))
    memory: Threshold = field(default_factory=lambda: Threshold(85, 95))
    # Swap: a desktop's small swap file often sits full for weeks without harm (memory use and OOM kills are the
    # signals of real pressure): a warning from 80 %, critical only when it is exhausted (HOST-2, 2026-11-26).
    swap: Threshold = field(default_factory=lambda: Threshold(80, 100))
    disk: Threshold = field(default_factory=lambda: Threshold(85, 95))
    inodes: Threshold = field(default_factory=lambda: Threshold(85, 95))
    # Temperature by platform (HOST-2): ARM boards (a Raspberry Pi throttles at 80-85 C) and PCs (x86 CPUs run at
    # 85-95 C under load; Intel's limit is about 100 C).
    temperature: Threshold = field(default_factory=lambda: Threshold(75, 82, clear_margin=3.0))
    temperature_x86: Threshold = field(default_factory=lambda: Threshold(90, 98, clear_margin=3.0))
    clock_skew_warn: dt.timedelta = dt.timedelta(seconds=5)
    clock_skew_crit: dt.timedelta = dt.timedelta(minutes=5)

    def __post_init__(self) -> None:
        if self.offline_after < self.stale_after:
            raise ValueError("offline_after must not be shorter than stale_after")


@dataclass(frozen=True)
class Reason:
    check: str
    level: HealthState
    observed: str
    expected: str

    def as_dict(self) -> dict[str, str]:
        return {"check": self.check, "level": self.level.value, "observed": self.observed, "expected": self.expected}


@dataclass(frozen=True)
class HostAssessment:
    state: HealthState
    reasons: tuple[Reason, ...]


def assess_host(
    now: dt.datetime,
    last_seen_at: dt.datetime | None,
    observed_at: dt.datetime | None,
    metrics: Mapping[str, Any] | None,
    errors: Sequence[Mapping[str, Any]],
    policy: HostPolicy,
    previous: Mapping[str, HealthState] | None = None,
    clock_skew_s: float | None = None,
) -> HostAssessment:
    """`previous`: the level each threshold check had in the last assessment (for hysteresis)."""
    require_aware(now, "now")
    if last_seen_at is None:
        return _only(HealthState.UNKNOWN, "report", "none received yet", "a report from the Node Agent")
    silent = now - last_seen_at
    if silent > policy.offline_after:
        return _only(
            HealthState.OFFLINE,
            "heartbeat",
            f"no report for {_secs(silent)}",
            f"a report at least every {_secs(policy.offline_after)}",
        )
    freshness = classify_freshness(observed_at, now, FreshnessPolicy(max_age=policy.stale_after))
    if freshness is not Freshness.FRESH or metrics is None:
        return _only(
            HealthState.UNKNOWN,
            "metrics",
            f"latest metrics {freshness.value.lower()}",
            f"metrics observed within {_secs(policy.stale_after)}",
        )
    reasons = list(_threshold_reasons(metrics, policy, previous or {}))
    reasons += _inventory_reasons(metrics)
    reasons += _kernel_reasons(metrics)
    reasons += _clock_reasons(metrics, clock_skew_s, policy)
    for err in errors:
        reasons.append(
            Reason(
                f"collector:{err.get('collector', '?')}",
                HealthState.DEGRADED,
                str(err.get("message", "failed"))[:120],
                "collector succeeds",
            )
        )
    for name, count in (metrics.get("processes") or {}).items():
        if not isinstance(count, int) or count < 1:
            reasons.append(Reason(f"process:{name}", HealthState.CRITICAL, "not running", "at least 1 process"))
    throttling = metrics.get("throttling") or {}
    if throttling.get("under_voltage_now") or throttling.get("throttled_now"):
        observed = "under-voltage" if throttling.get("under_voltage_now") else "throttled"
        reasons.append(Reason("throttling", HealthState.DEGRADED, observed, "no throttling"))
    state = combine_health([HealthState.HEALTHY, *(r.level for r in reasons)])
    return HostAssessment(state, tuple(reasons))


X86_ARCHES = frozenset({"x86_64", "amd64", "i686", "i386"})


def temperature_threshold(policy: HostPolicy, metrics: Mapping[str, Any]) -> Threshold:
    """The temperature limits for this host's platform, from the architecture its agent reports."""
    platform = metrics.get("platform")
    arch = platform.get("arch") if isinstance(platform, Mapping) else None
    return policy.temperature_x86 if isinstance(arch, str) and arch.lower() in X86_ARCHES else policy.temperature


def _threshold_reasons(
    metrics: Mapping[str, Any], policy: HostPolicy, previous: Mapping[str, HealthState]
) -> list[Reason]:
    checks: list[tuple[str, Any, Threshold, str]] = [
        ("cpu", metrics.get("cpu_used_pct"), policy.cpu, "%"),
        ("memory", metrics.get("mem_used_pct"), policy.memory, "%"),
        ("temperature", metrics.get("temp_c"), temperature_threshold(policy, metrics), " C"),
    ]
    if metrics.get("swap_total_bytes"):
        checks.append(("swap", metrics.get("swap_used_pct"), policy.swap, "%"))
    for mount, disk in sorted((metrics.get("disks") or {}).items()):
        if isinstance(disk, Mapping):
            checks.append((f"disk:{mount}", disk.get("used_pct"), policy.disk, "%"))
            checks.append((f"inodes:{mount}", disk.get("inodes_used_pct"), policy.inodes, "%"))
    reasons = []
    for check, value, limit, unit in checks:
        if not isinstance(value, int | float) or isinstance(value, bool):
            continue  # not reported (e.g. no CPU delta yet, no sensor): no claim either way
        before = previous.get(check)
        crit_line = limit.crit - limit.clear_margin if before is HealthState.CRITICAL else limit.crit
        held = before in (HealthState.CRITICAL, HealthState.DEGRADED)
        warn_line = limit.warn - limit.clear_margin if held else limit.warn
        if value >= crit_line:
            expected = f"< {limit.crit:g}{unit}" if crit_line == limit.crit else f"< {crit_line:g}{unit} to clear"
            reasons.append(Reason(check, HealthState.CRITICAL, f"{value:g}{unit}", expected))
        elif value >= warn_line:
            expected = f"< {limit.warn:g}{unit}" if warn_line == limit.warn else f"< {warn_line:g}{unit} to clear"
            reasons.append(Reason(check, HealthState.DEGRADED, f"{value:g}{unit}", expected))
    return reasons


def _inventory_reasons(metrics: Mapping[str, Any]) -> list[Reason]:
    """Required containers, devices and services; container health."""
    reasons: list[Reason] = []
    containers = metrics.get("containers")
    docker_stopped = metrics.get("docker_stopped") is True  # agent 0.5.1: the socket is not asked then
    if docker_stopped:
        reasons.append(Reason("docker", HealthState.DEGRADED, "Docker not running", "running"))
    if isinstance(containers, Mapping):
        required = set(metrics.get("containers_required") or [])
        for name in sorted(required):
            c = containers.get(name)
            if not isinstance(c, Mapping):
                missing = "Docker not running" if docker_stopped else "not found"
                reasons.append(Reason(f"container:{name}", HealthState.CRITICAL, missing, "running"))
            elif c.get("state") != "running":
                reasons.append(
                    Reason(
                        f"container:{name}",
                        HealthState.CRITICAL,
                        str(c.get("status") or c.get("state"))[:60],
                        "running",
                    )
                )
            elif c.get("health") == "unhealthy":
                reasons.append(Reason(f"container:{name}", HealthState.CRITICAL, "unhealthy", "healthy"))
        for name, c in sorted(containers.items()):
            if name in required or not isinstance(c, Mapping):
                continue
            if c.get("health") == "unhealthy":
                reasons.append(Reason(f"container:{name}", HealthState.DEGRADED, "unhealthy", "healthy"))
            elif c.get("state") == "restarting":
                reasons.append(Reason(f"container:{name}", HealthState.DEGRADED, "restarting", "running"))
    for spec, matches in sorted((metrics.get("devices_required") or {}).items()):
        if not matches:
            reasons.append(Reason(f"device:{spec}", HealthState.CRITICAL, "not attached", "attached"))
    for unit, state in sorted((metrics.get("units") or {}).items()):
        if state == "stopped":
            reasons.append(Reason(f"unit:{unit}", HealthState.CRITICAL, "not running", "running"))
        elif state != "running":
            reasons.append(Reason(f"unit:{unit}", HealthState.DEGRADED, f"state {state}", "running"))
    return reasons


def _kernel_reasons(metrics: Mapping[str, Any]) -> list[Reason]:
    reasons: list[Reason] = []
    for mount, disk in sorted((metrics.get("disks") or {}).items()):
        if isinstance(disk, Mapping) and disk.get("read_only") is True:
            reasons.append(Reason(f"disk:{mount}", HealthState.CRITICAL, "read-only", "writable"))
    for dev, count in sorted((metrics.get("fs_errors") or {}).items()):
        if isinstance(count, int) and count > 0:
            reasons.append(Reason(f"fs:{dev}", HealthState.DEGRADED, f"{count} error(s) since mount", "none"))
    oom = metrics.get("oom_kills_1h")
    if isinstance(oom, int) and oom > 0:
        reasons.append(
            Reason(
                "kernel:oom",
                HealthState.DEGRADED,
                f"{oom} process(es) killed for lack of memory in the last hour",
                "none",
            )
        )
    tainted = metrics.get("kernel_tainted")
    if isinstance(tainted, Mapping) and tainted.get("oops") is True:
        reasons.append(Reason("kernel:oops", HealthState.DEGRADED, "kernel oops since boot", "none (until reboot)"))
    return reasons


def _clock_reasons(metrics: Mapping[str, Any], skew_s: float | None, policy: HostPolicy) -> list[Reason]:
    reasons: list[Reason] = []
    if metrics.get("time_synced") is False:
        reasons.append(Reason("time:sync", HealthState.DEGRADED, "clock not synchronised (NTP)", "synchronised"))
    if isinstance(skew_s, int | float):
        off = abs(float(skew_s))
        level = (
            HealthState.CRITICAL
            if off >= policy.clock_skew_crit.total_seconds()
            else HealthState.DEGRADED
            if off >= policy.clock_skew_warn.total_seconds()
            else None
        )
        if level is not None:
            limit = int(policy.clock_skew_warn.total_seconds())
            reasons.append(Reason("time:offset", level, f"{skew_s:+.0f} s from Sentinel", f"within {limit} s"))
    return reasons


def _only(state: HealthState, check: str, observed: str, expected: str) -> HostAssessment:
    return HostAssessment(state, (Reason(check, state, observed, expected),))


def _secs(delta: dt.timedelta) -> str:
    return f"{int(delta.total_seconds())} s"
