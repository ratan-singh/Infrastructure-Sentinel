"""Trends and forecasts of resource pressure (S8, ADR-0018).

Hourly rollups keep long history (raw samples are kept only `metrics_retention_days`): averages and maxima per host,
runs, answers and latency per check. Usual ranges are percentiles of the past week. Forecasts fit a straight line
(least squares) to a resource's hourly use over the forecast window and say when it reaches its warning, critical and
full levels, only when the trend is steady (R^2 >= 0.5), rising meaningfully, and built on at least two days of data.

A forecast that reaches the critical level within `forecast_warn_days` becomes a WARNING incident through the normal
incident path (one per resource, notified, acknowledged, resolved when the forecast clears). A resource already at
its critical level is left to the host rules, which are already alerting about it. Nothing here acts on any host.
"""

from __future__ import annotations

import datetime as dt
import math
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from infra_sentinel.clock import Clock, isoformat_z
from infra_sentinel.config import Settings
from infra_sentinel.db.repositories.checks import CheckRepository
from infra_sentinel.db.repositories.hosts import HostRepository
from infra_sentinel.db.repositories.incidents import IncidentRepository, Observation
from infra_sentinel.db.repositories.trends import CheckRollup, HostRollup, RiskRecord, TrendRepository
from infra_sentinel.domain.hosts import HostPolicy
from infra_sentinel.domain.states import HealthState

HOUR = dt.timedelta(hours=1)
REDO_HOURS = 3  # recent hours are rolled up again: an agent's queue flushed after an outage brings late samples
MAX_HOURS = 24 * 8  # per resource per run, so a first run over a week of raw data is still bounded
MIN_POINTS, MIN_SPAN_DAYS = 36, 2.0
MIN_R2, MIN_SLOPE = 0.5, 0.05  # a steady trend, rising by at least 0.05 percentage points a day


@dataclass(frozen=True)
class ForecastPolicy:
    warn_days: float = 7.0  # the critical level within this: a WARNING incident
    watch_days: float = 30.0  # a level within this: shown as "watch"
    window_days: float = 14.0  # the history a forecast is fitted on


def forecast_policy(settings: Settings) -> ForecastPolicy:
    return ForecastPolicy(settings.forecast_warn_days, settings.forecast_watch_days, settings.forecast_window_days)


def hour_floor(t: dt.datetime) -> dt.datetime:
    return t.replace(minute=0, second=0, microsecond=0)


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def percentile(values: Sequence[float], p: float) -> float | None:
    """Linear interpolation between closest ranks (p in 0..100)."""
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * p / 100
    lo, hi = math.floor(k), math.ceil(k)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


# --- Rollups ----------------------------------------------------------------------------------------------------------


def aggregate_host(samples: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """One hour of agent samples: averages and maxima; for filesystems, the last value of the hour."""
    out: dict[str, Any] = {}

    def series(key: str, only_with: str | None = None) -> list[float]:
        found = (_num(m.get(key)) for m in samples if only_with is None or _num(m.get(only_with)))
        return [v for v in found if v is not None]

    for key, name in (("cpu_used_pct", "cpu"), ("mem_used_pct", "mem"), ("temp_c", "temp")):
        values = series(key)
        if values:
            out[name] = [round(_mean(values), 2), round(max(values), 2)]
    load = series("load_1m")
    if load:
        out["load"] = round(_mean(load), 3)
    swap = series("swap_used_pct", only_with="swap_total_bytes")  # no swap configured: no swap series
    if swap:
        out["swap"] = round(_mean(swap), 3)
    for family, field in (("disks", "used_pct"), ("inodes", "inodes_used_pct")):
        last: dict[str, float] = {}
        for m in samples:
            for mount, d in (m.get("disks") or {}).items():
                value = _num(d.get(field)) if isinstance(d, dict) else None
                if value is not None:
                    last[str(mount)] = value
        if last:
            out[family] = last
    for family, a, b, name in (("net", "rx_bps", "tx_bps", "net"), ("disk_io", "read_bps", "write_bps", "io")):
        pairs = [(m[family].get(a), m[family].get(b)) for m in samples if isinstance(m.get(family), dict)]
        xs = [v for v in (_num(x) for x, _ in pairs) if v is not None]
        ys = [v for v in (_num(y) for _, y in pairs) if v is not None]
        if xs and ys:
            out[name] = [round(_mean(xs), 1), round(_mean(ys), 1)]
    return out


def aggregate_check(
    rows: Sequence[tuple[str, str, float | None]],
) -> tuple[int, int, float | None, float | None, float | None]:
    latencies = [lat for _, _, lat in rows if lat is not None]
    answered = sum(1 for _, outcome, _ in rows if outcome in ("PASS", "WARN"))
    if not latencies:
        return len(rows), answered, None, None, None
    p95 = percentile(latencies, 95)
    return (
        len(rows),
        answered,
        round(_mean(latencies), 2),
        round(p95, 2) if p95 is not None else None,
        round(max(latencies), 2),
    )


def _start(last: str | None, oldest: str | None, end: dt.datetime) -> dt.datetime | None:
    if last is not None:
        start = dt.datetime.fromisoformat(last) - (REDO_HOURS - 1) * HOUR
    elif oldest is not None:
        start = hour_floor(dt.datetime.fromisoformat(oldest))
    else:
        return None
    return max(start, end - MAX_HOURS * HOUR)


def _by_hour(stamps: Iterable[tuple[str, Any]]) -> dict[dt.datetime, list[Any]]:
    groups: dict[dt.datetime, list[Any]] = {}
    for at, value in stamps:
        groups.setdefault(hour_floor(dt.datetime.fromisoformat(at)), []).append(value)
    return groups


def rollup(conn: sqlite3.Connection, clock: Clock, now: dt.datetime) -> int:
    """Roll up completed hours (and redo the most recent few). Returns the number of hourly rows written."""
    repo = TrendRepository(conn, clock)
    end = hour_floor(now)
    written = 0
    for host in HostRepository(conn, clock).list_hosts():
        start = _start(repo.last_host_hour(host.id), repo.oldest_sample(host.id), end)
        if start is None or start >= end:
            continue
        samples = repo.host_samples(host.id, isoformat_z(start), isoformat_z(end))
        rows = [
            HostRollup(isoformat_z(hour), len(group), aggregate_host(group))
            for hour, group in sorted(_by_hour(samples).items())
        ]
        if rows:
            repo.save_host_rollups(host.id, rows)
            written += len(rows)
    for check in CheckRepository(conn, clock).list_checks():
        start = _start(repo.last_check_hour(check.id), repo.oldest_result(check.id), end)
        if start is None or start >= end:
            continue
        results = repo.check_results(check.id, isoformat_z(start), isoformat_z(end))
        groups = _by_hour((at, (at, outcome, lat)) for at, outcome, lat in results)
        crows = [CheckRollup(isoformat_z(hour), *aggregate_check(group)) for hour, group in sorted(groups.items())]
        if crows:
            repo.save_check_rollups(check.id, crows)
            written += len(crows)
    return written


# --- Forecasts --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Fit:
    slope: float
    intercept: float
    r2: float


def linear_fit(points: Sequence[tuple[float, float]]) -> Fit | None:
    """Least squares y = slope * x + intercept, with R^2 (1.0 for a perfectly flat series that is constant)."""
    n = len(points)
    if n < 2:
        return None
    mx = sum(x for x, _ in points) / n
    my = sum(y for _, y in points) / n
    sxx = sum((x - mx) ** 2 for x, _ in points)
    if sxx == 0:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in points)
    slope = sxy / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for _, y in points)
    ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in points)
    r2 = 1.0 if ss_tot == 0 else max(0.0, 1 - ss_res / ss_tot)
    return Fit(slope, intercept, r2)


@dataclass(frozen=True)
class Forecast:
    computable: bool  # enough data to say anything
    value: float | None  # now
    slope_per_day: float | None
    r2: float | None
    steady: bool  # a steady, meaningful rise
    eta_warn: float | None  # days from now; None when not rising steadily (or already past)
    eta_crit: float | None
    eta_full: float | None
    points: int
    span_days: float


def forecast(
    points: Sequence[tuple[float, float]], value_now: float | None, warn: float, crit: float, full: float = 100.0
) -> Forecast:
    """`points` are (days relative to now, value). ETAs are counted from the value now."""
    span = (max(x for x, _ in points) - min(x for x, _ in points)) if points else 0.0
    value = value_now if value_now is not None else (points[-1][1] if points else None)
    fit = linear_fit(points) if len(points) >= MIN_POINTS and span >= MIN_SPAN_DAYS else None
    if fit is None or value is None:
        return Forecast(False, value, None, None, False, None, None, None, len(points), span)
    steady = fit.r2 >= MIN_R2 and fit.slope >= MIN_SLOPE

    def eta(limit: float) -> float | None:
        if not steady or value >= limit:
            return None
        return (limit - value) / fit.slope

    return Forecast(True, value, fit.slope, fit.r2, steady, eta(warn), eta(crit), eta(full), len(points), span)


def risk_level(fc: Forecast, warn: float, crit: float, previous: str | None, policy: ForecastPolicy) -> str:
    """ok, watch or warn. A warning is kept until the critical level is half as far again (no flapping)."""
    if not fc.computable or fc.value is None:
        return "ok"
    if fc.value >= crit:
        return "watch"  # already critical: the host rules alert about it
    if fc.eta_crit is not None and fc.eta_crit <= policy.warn_days * (1.5 if previous == "warn" else 1.0):
        return "warn"
    soonest = min((e for e in (fc.eta_warn, fc.eta_crit) if e is not None), default=None)
    if (soonest is not None and soonest <= policy.watch_days) or fc.value >= warn:
        return "watch"
    return "ok"


def days_text(days: float | None) -> str:
    if days is None:
        return "-"
    if days < 1:
        return f"{max(1, round(days * 24))} h"
    return f"{days:.1f} d" if days < 10 else f"{days:.0f} d"


LABELS = {"memory": "memory", "swap": "swap"}


def label(metric: str) -> str:
    kind, _, mount = metric.partition(":")
    return LABELS.get(metric, f"{kind} {mount}" if mount else kind)


def describe(metric: str, fc: Forecast, warn: float, crit: float) -> str:
    name = label(metric)
    if not fc.computable or fc.value is None:
        return f"{name}: learning (a forecast needs {MIN_SPAN_DAYS:.0f} days of hourly data)"
    now = f"{name} {fc.value:.0f}% used"
    if fc.value >= crit:
        return f"{now}: above the critical level ({crit:.0f}%)"
    if not fc.steady:
        slope = f"{fc.slope_per_day:+.2f}%/day" if fc.slope_per_day is not None else "flat"
        return f"{now}, no steady rise ({slope})"
    parts = [f"{now}, +{fc.slope_per_day:.2f}%/day"]
    if fc.eta_warn is not None:
        parts.append(f"{warn:.0f}% in ~{days_text(fc.eta_warn)}")
    if fc.eta_crit is not None:
        parts.append(f"{crit:.0f}% in ~{days_text(fc.eta_crit)}")
    if fc.eta_full is not None:
        parts.append(f"full in ~{days_text(fc.eta_full)}")
    return ", ".join(parts)


def _resources(
    rollups: Sequence[HostRollup], m: dict[str, Any], policy: HostPolicy, now: dt.datetime
) -> list[tuple[str, list[tuple[float, float]], float | None, float, float]]:
    """(metric, hourly points, value now, warning level, critical level) for each resource that can fill up."""

    def days(hour: str) -> float:
        return (dt.datetime.fromisoformat(hour) - now).total_seconds() / 86400

    out: list[tuple[str, list[tuple[float, float]], float | None, float, float]] = []
    raw_disks = m.get("disks")
    disks: dict[str, Any] = raw_disks if isinstance(raw_disks, dict) else {}
    for mount, d in sorted(disks.items()):
        if not isinstance(d, dict):
            continue
        for family, field, threshold, prefix in (
            ("disks", "used_pct", policy.disk, "disk"),
            ("inodes", "inodes_used_pct", policy.inodes, "inodes"),
        ):
            now_value = _num(d.get(field))
            if now_value is None:
                continue
            points = [
                (days(r.hour), float(r.data[family][mount]))
                for r in rollups
                if isinstance(r.data.get(family), dict) and _num(r.data[family].get(mount)) is not None
            ]
            out.append((f"{prefix}:{mount}", points, now_value, threshold.warn, threshold.crit))
    mem_points = [(days(r.hour), float(r.data["mem"][0])) for r in rollups if isinstance(r.data.get("mem"), list)]
    if _num(m.get("mem_used_pct")) is not None or mem_points:
        out.append(("memory", mem_points, _num(m.get("mem_used_pct")), policy.memory.warn, policy.memory.crit))
    if _num(m.get("swap_total_bytes")):
        swap_points = [(days(r.hour), float(r.data["swap"])) for r in rollups if _num(r.data.get("swap")) is not None]
        out.append(("swap", swap_points, _num(m.get("swap_used_pct")), policy.swap.warn, policy.swap.crit))
    return out


def evaluate_risks(
    conn: sqlite3.Connection, clock: Clock, now: dt.datetime, host_policy: HostPolicy, policy: ForecastPolicy
) -> list[RiskRecord]:
    repo = TrendRepository(conn, clock)
    hosts = HostRepository(conn, clock)
    since = isoformat_z(now - dt.timedelta(days=policy.window_days))
    stamp = isoformat_z(now)
    everything: list[RiskRecord] = []
    enabled = hosts.list_hosts(enabled_only=True)
    for host in enabled:
        latest = hosts.latest_sample(host.id)
        if latest is None:
            continue
        previous = {r.key: r for r in repo.risks(host.id)}
        risks = []
        for metric, points, value, warn, crit in _resources(
            repo.host_rollups(host.id, since), latest.metrics, host_policy, now
        ):
            fc = forecast(points, value, warn, crit)
            key = f"risk:{host.id}:{metric}"
            before = previous.get(key)
            level = risk_level(fc, warn, crit, before.level if before else None, policy)
            risks.append(
                RiskRecord(
                    key,
                    host.id,
                    metric,
                    level,
                    fc.computable,
                    fc.value,
                    round(fc.slope_per_day, 4) if fc.slope_per_day is not None else None,
                    round(fc.r2, 3) if fc.r2 is not None else None,
                    _round(fc.eta_warn),
                    _round(fc.eta_crit),
                    _round(fc.eta_full),
                    fc.points,
                    round(fc.span_days, 2),
                    stamp,
                    before.level_since if before and before.level == level else stamp,
                    {
                        "warn": warn,
                        "crit": crit,
                        "label": label(metric),
                        "steady": fc.steady,
                        "summary": describe(metric, fc, warn, crit),
                        "warn_days": policy.warn_days,
                    },
                )
            )
        repo.save_risks(host.id, risks)
        everything += risks
    repo.drop_risks_except({h.id for h in enabled})
    return everything


def _round(value: float | None) -> float | None:
    return round(value, 2) if value is not None else None


def risk_observations(conn: sqlite3.Connection, clock: Clock) -> list[Observation]:
    """Forecast risks as resources for the incident rules: DEGRADED while a warning, else HEALTHY. A risk that cannot be
    computed is only observed (as UNKNOWN, which resolves nothing) while its incident is open."""
    active = {i.key for i in IncidentRepository(conn, clock).active()}
    names = {h.id: h.name for h in HostRepository(conn, clock).list_hosts()}
    out = []
    for r in TrendRepository(conn, clock).risks():
        if not r.computable and r.key not in active:
            continue
        state = (
            HealthState.UNKNOWN
            if not r.computable
            else (HealthState.DEGRADED if r.level == "warn" else HealthState.HEALTHY)
        )
        crit = r.detail.get("crit", 95)
        summary = str(r.detail.get("summary", r.metric))
        name = names.get(r.host_id, r.host_id)
        out.append(
            Observation(
                key=r.key,
                resource_kind="host",
                resource_id=r.host_id,
                resource_name=name,
                state=state,
                summary=summary,
                evidence_at=dt.datetime.fromisoformat(r.computed_at),
                evidence={
                    "forecast": {
                        "metric": r.metric,
                        "value": r.value,
                        "slope_per_day": r.slope_per_day,
                        "r2": r.r2,
                        "eta_warn_days": r.eta_warn_days,
                        "eta_crit_days": r.eta_crit_days,
                        "eta_full_days": r.eta_full_days,
                        "points": r.points,
                    },
                    "reasons": [
                        {
                            "check": f"forecast:{r.metric}",
                            "level": "DEGRADED" if r.level == "warn" else "HEALTHY",
                            "observed": summary,
                            "expected": f"not {crit:.0f}% within {r.detail.get('warn_days', 7):.0f} days",
                        }
                    ],
                    "resolution": "the forecast no longer reaches the critical level soon",
                },
                title=f"{name}: {r.detail.get('label', r.metric)} heading for {crit:.0f}%"
                + (f" in ~{days_text(r.eta_crit_days)}" if r.eta_crit_days is not None else ""),
            )
        )
    return out


# --- Trends for the API --------------------------------------------------------------------------------------------


def usual_range(values: Sequence[float]) -> dict[str, float] | None:
    """The 10th, 50th and 90th percentiles: what is usual (needs a day of hourly values)."""
    if len(values) < 24:
        return None
    return {k: round(percentile(values, p) or 0.0, 2) for k, p in (("p10", 10), ("p50", 50), ("p90", 90))}


def host_trends(conn: sqlite3.Connection, clock: Clock, host_id: str, days: int) -> dict[str, Any]:
    now = clock.now()
    repo = TrendRepository(conn, clock)
    rows = repo.host_rollups(host_id, isoformat_z(now - dt.timedelta(days=days)))
    week = repo.host_rollups(host_id, isoformat_z(now - dt.timedelta(days=7)))

    def avgs(key: str) -> list[float]:
        return [float(r.data[key][0]) for r in week if isinstance(r.data.get(key), list)]

    return {
        "host_id": host_id,
        "days": days,
        "hours": [{"hour": r.hour, "samples": r.samples, **r.data} for r in rows],
        "usual": {k: usual_range(avgs(k)) for k in ("cpu", "mem", "temp")},
        "risks": [risk_view(r) for r in repo.risks(host_id)],
    }


def check_trends(conn: sqlite3.Connection, clock: Clock, check_id: str, days: int) -> dict[str, Any]:
    now = clock.now()
    repo = TrendRepository(conn, clock)
    rows = repo.check_rollups(check_id, isoformat_z(now - dt.timedelta(days=days)))
    week = [
        r.latency_avg
        for r in repo.check_rollups(check_id, isoformat_z(now - dt.timedelta(days=7)))
        if r.latency_avg is not None
    ]
    runs = sum(r.runs for r in rows)
    return {
        "check_id": check_id,
        "days": days,
        "hours": [
            {
                "hour": r.hour,
                "runs": r.runs,
                "answered": r.answered,
                "latency_avg": r.latency_avg,
                "latency_p95": r.latency_p95,
                "latency_max": r.latency_max,
            }
            for r in rows
        ],
        "availability_pct": round(100 * sum(r.answered for r in rows) / runs, 2) if runs else None,
        "usual_latency": usual_range(week),
    }


def risk_view(r: RiskRecord, host_name: str | None = None) -> dict[str, Any]:
    return {
        "key": r.key,
        "host_id": r.host_id,
        "host": host_name,
        "metric": r.metric,
        "label": r.detail.get("label"),
        "level": r.level,
        "computable": r.computable,
        "steady": r.detail.get("steady", False),
        "value": r.value,
        "slope_per_day": r.slope_per_day,
        "r2": r.r2,
        "eta_warn_days": r.eta_warn_days,
        "eta_crit_days": r.eta_crit_days,
        "eta_full_days": r.eta_full_days,
        "warn": r.detail.get("warn"),
        "crit": r.detail.get("crit"),
        "points": r.points,
        "window_days": r.window_days,
        "computed_at": r.computed_at,
        "level_since": r.level_since,
        "summary": r.detail.get("summary"),
    }
