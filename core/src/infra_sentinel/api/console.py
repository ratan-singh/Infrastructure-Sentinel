"""ESP-Mosaico console endpoints (S6, ADR-0014; `device` scope).

Small, ASCII-only answers shaped for the 480x480 board: the text is written here, so the board only lays it out.
Every list is bounded, and a reply is trimmed further if it would exceed the board's 16 KB read buffer. Two quick
actions are allowed to a device token, both non-destructive and audited: acknowledging an incident, and re-checking
a readiness profile (which runs the profile's allowlisted checks). Destructive operations stay on the dashboard.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request

from infra_sentinel.api.deps import Principal, api_error, require_scope, runtime
from infra_sentinel.api.device import DEVICE_SCHEMA_VERSION, MAX_DEVICE_RESPONSE_BYTES, AsciiJSONResponse
from infra_sentinel.api.hosts import headline_disk
from infra_sentinel.clock import isoformat_z
from infra_sentinel.db.repositories.ai import AIRepository, incident_basis
from infra_sentinel.db.repositories.checks import CheckRecord, CheckRepository
from infra_sentinel.db.repositories.hosts import HostRecord, HostRepository
from infra_sentinel.db.repositories.incidents import IncidentError, IncidentRecord, IncidentRepository
from infra_sentinel.db.repositories.readiness import ReadinessError, ReadinessRepository, profiles_worst_first
from infra_sentinel.domain.evidence import HEALTH_PRECEDENCE
from infra_sentinel.domain.hosts import HostPolicy, temperature_threshold
from infra_sentinel.domain.states import HealthState
from infra_sentinel.insights import first_fix, insight
from infra_sentinel.monitor import host_policy
from infra_sentinel.readiness import run_profile
from infra_sentinel.security.tokens import Scope

router = APIRouter(prefix="/api/v1/device")
Device = Annotated[Principal, Depends(require_scope(Scope.DEVICE))]
LIST_MAX = 30
PROFILES_MAX = 8  # readiness profiles on the board's Ready tab, worst first
LINES_MAX = 18


# --- Text helpers ---------------------------------------------------------------------------------------------------


def text(value: Any, limit: int = 80) -> str:
    """Printable ASCII only (the board font), cut to `limit` characters."""
    out = "".join(c if 32 <= ord(c) < 127 else "?" for c in str(value if value is not None else "-"))
    return out if len(out) <= limit else out[: limit - 3] + "..."


def ago(value: str | None, now: dt.datetime) -> str:
    if not value:
        return "never"
    return span((now - dt.datetime.fromisoformat(value)).total_seconds()) + " ago"


def span(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s // 3600} h {(s % 3600) // 60} min"
    return f"{s // 86400} d {(s % 86400) // 3600} h"


def pct(value: Any) -> str:
    return f"{value:.0f}%" if isinstance(value, int | float) and not isinstance(value, bool) else "-"


def reply(body: dict[str, Any], trim: Callable[[dict[str, Any]], bool] | None = None) -> AsciiJSONResponse:
    """The reply, trimmed with `trim` (which drops one item and returns False when nothing is left) until it fits."""
    body = {"v": DEVICE_SCHEMA_VERSION} | body
    while (
        trim is not None
        and len(json.dumps(body, ensure_ascii=True, separators=(",", ":"))) > MAX_DEVICE_RESPONSE_BYTES - 256
    ):
        if not trim(body):
            break
    return AsciiJSONResponse(body)


def worst_first(state: HealthState) -> int:
    return HEALTH_PRECEDENCE.index(state)


# --- Structured fields (console v2, ADR-0017) ------------------------------------------------------------------------
# Numbers and rule levels the board lays out as tiles, bars, status rows and strips. A level is the level of the rule
# that fired for that metric (ok / warn / crit), or "none" when the data is not current: the board never judges.

_LEVEL = {"DEGRADED": "warn", "CRITICAL": "crit", "OFFLINE": "crit"}
SERIES_POINTS = 30


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _gib(n: Any) -> str:
    v = _num(n)
    return "?" if v is None else f"{v / 2**30:.0f}" if v >= 10 * 2**30 else f"{v / 2**30:.1f}"


def rate_text(bps: Any) -> str:
    v = _num(bps)
    if v is None:
        return "-"
    return f"{v / 1e6:.1f} MB/s" if v >= 1e6 else f"{v / 1e3:.1f} KB/s" if v >= 1e3 else f"{v:.0f} B/s"


def uptime_text(seconds: Any) -> str:
    v = _num(seconds)
    if v is None:
        return "-"
    s = int(v)
    d, h, m = s // 86400, (s % 86400) // 3600, (s % 3600) // 60
    return f"{d}d {h}h" if d else f"{h}h {m}m" if h else f"{m}m"


def host_live(host: HostRecord) -> bool:
    return host.last_seen_at is not None and host.state not in (HealthState.OFFLINE, HealthState.UNKNOWN)


def level_of(reasons: list[dict[str, str]], prefix: str, live: bool, exact: bool = True) -> str:
    """The level of the worst rule that fired for `prefix` (exact check name, or every check starting with it)."""
    if not live:
        return "none"
    hits = [r for r in reasons if (r.get("check") == prefix if exact else str(r.get("check", "")).startswith(prefix))]
    if not hits:
        return "ok"
    return "crit" if any(_LEVEL.get(r.get("level", "")) == "crit" for r in hits) else "warn"


def tile(key: str, value: float | None, shown: str, sub: str, level: str) -> dict[str, Any]:
    return {
        "k": key,
        "v": None if value is None else round(value),
        "t": text(shown, 12),
        "s": text(sub, 24),
        "l": level,
    }


def host_tiles(host: HostRecord, m: dict[str, Any], policy: HostPolicy) -> list[dict[str, Any]]:
    """CPU, RAM, the disk a rule complains about (else /), and temperature (else swap): value, text, detail, level."""
    live, reasons = host_live(host), host.state_reasons
    cpu, mem, temp = _num(m.get("cpu_used_pct")), _num(m.get("mem_used_pct")), _num(m.get("temp_c"))
    cores = _num(m.get("cpu_count"))
    total, avail = _num(m.get("mem_total_bytes")), _num(m.get("mem_available_bytes"))
    disks = {
        k: d for k, d in (m.get("disks") or {}).items() if isinstance(d, dict) and _num(d.get("used_pct")) is not None
    }
    mount = headline_disk(disks, reasons)
    disk = disks.get(mount) if mount else None
    disk_sub = ""
    if disk and _num(disk.get("total_bytes")) is not None and _num(disk.get("free_bytes")) is not None:
        used_total = f"{_gib(disk['total_bytes'] - disk['free_bytes'])}/{_gib(disk['total_bytes'])}"
        disk_sub = f"{used_total} GiB" if mount == "/" else f"{mount} {used_total}"
    out = [
        tile(
            "CPU",
            cpu,
            "-" if cpu is None else f"{cpu:.0f}%",
            f"{cores:.0f} cores" if cores else "",
            level_of(reasons, "cpu", live),
        ),
        tile(
            "RAM",
            mem,
            "-" if mem is None else f"{mem:.0f}%",
            f"{_gib(total - avail)}/{_gib(total)} GiB" if total is not None and avail is not None else "",
            level_of(reasons, "memory", live),
        ),
        tile(
            "DISK",
            _num(disk.get("used_pct")) if disk else None,
            "-" if not disk else f"{disk['used_pct']:.0f}%",
            disk_sub,
            level_of(reasons, f"disk:{mount}", live) if mount else "none",
        ),
    ]
    if temp is not None:
        out.append(
            tile(
                "TEMP",
                temp,
                f"{temp:.0f} C",
                f"warns at {temperature_threshold(policy, m).warn:.0f} C",
                level_of(reasons, "temperature", live),
            )
        )
    elif m.get("swap_dynamic") is True:  # macOS: swap grows as needed; memory pressure is the signal
        used = _num(m.get("swap_used_bytes"))
        out.append(tile("SWAP", None, "-" if used is None else f"{used / 2**30:.1f}G", "grows as needed", "none"))
    else:
        swap_total, swap = _num(m.get("swap_total_bytes")), _num(m.get("swap_used_pct"))
        off = swap_total == 0
        out.append(
            tile(
                "SWAP",
                None if off else swap,
                "off" if off else ("-" if swap is None else f"{swap:.0f}%"),
                "swap disabled" if off else "",
                "none" if off else level_of(reasons, "swap", live),
            )
        )
    if not live:
        for t in out:
            t["l"] = "none"
    return out


def host_rows(host: HostRecord, m: dict[str, Any]) -> list[dict[str, str]]:
    """Inventory and kernel facts as status rows: name, value and the level of the rules about them."""
    live, reasons = host_live(host), host.state_reasons
    rows: list[dict[str, str]] = []

    def row(name: str, value: str, level: str) -> None:
        rows.append({"t": name, "v": text(value, 28), "l": level})

    containers = m.get("containers")
    if isinstance(containers, dict):
        running = sum(1 for c in containers.values() if isinstance(c, dict) and c.get("state") == "running")
        row("Containers", f"{running}/{len(containers)} running", level_of(reasons, "container:", live, exact=False))
    units = m.get("units")
    if isinstance(units, dict) and units:
        running = sum(1 for v in units.values() if v == "running")
        row("Services", f"{running}/{len(units)} running", level_of(reasons, "unit:", live, exact=False))
    devices = m.get("serial_devices")
    if isinstance(devices, list):
        row("Serial devices", f"{len(devices)} attached", level_of(reasons, "device:", live, exact=False))
    usb = m.get("usb_devices")
    if isinstance(usb, list):
        row("USB devices", f"{len(usb)} attached", "ok" if live else "none")
    if m.get("time_synced") is not None or host.clock_skew_s is not None:
        synced = {True: "synced", False: "NOT synced", None: "sync unknown"}[m.get("time_synced")]
        offset = f", {host.clock_skew_s:+.0f} s" if host.clock_skew_s is not None else ""
        row("Clock", synced + offset, level_of(reasons, "time:", live, exact=False))
    tainted = m.get("kernel_tainted")
    if isinstance(tainted, dict) or isinstance(m.get("oom_kills_1h"), int):
        problems = []
        if isinstance(m.get("oom_kills_1h"), int) and m["oom_kills_1h"]:
            problems.append(f"{m['oom_kills_1h']} OOM kill(s)")
        if isinstance(tainted, dict) and tainted.get("oops"):
            problems.append("oops")
        elif isinstance(tainted, dict) and tainted.get("warning"):
            problems.append("warning since boot")
        level = (
            "warn"
            if level_of(reasons, "kernel:", live, exact=False) == "warn"
            else level_of(reasons, "fs:", live, exact=False)
        )
        row("Kernel", ", ".join(problems) or "no problems", level if level != "ok" else ("none" if not live else "ok"))
    if isinstance(m.get("throttling"), dict):
        t = m["throttling"]
        row(
            "Power",
            "UNDER-VOLTAGE" if t.get("under_voltage_now") else "throttled" if t.get("throttled_now") else "ok",
            level_of(reasons, "throttling", live),
        )
    net = m.get("net")
    if isinstance(net, dict):
        row(
            "Network",
            f"in {rate_text(net.get('rx_bps'))}, out {rate_text(net.get('tx_bps'))}",
            "none" if not live else "ok",
        )
    return rows


def downsample(values: list[float], points: int = SERIES_POINTS) -> list[int]:
    """Averages over equal slices, so a long hour fits the board's small chart."""
    if len(values) <= points:
        return [round(v) for v in values]
    out = []
    for i in range(points):
        chunk = values[i * len(values) // points : (i + 1) * len(values) // points]
        out.append(round(sum(chunk) / len(chunk)))
    return out


def host_series(samples: list[Any]) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for key, name in (("cpu_used_pct", "cpu"), ("mem_used_pct", "mem"), ("temp_c", "temp")):
        values = [v for v in (_num(s.metrics.get(key)) for s in samples) if v is not None]
        if len(values) >= 2:
            out[name] = downsample(values)
    return out


# --- Systems --------------------------------------------------------------------------------------------------------


def host_line(host: HostRecord, metrics: dict[str, Any] | None) -> str:
    if host.state is not HealthState.HEALTHY and host.state_reasons:
        r = host.state_reasons[0]
        return text(f"{r.get('check')} {r.get('observed')}", 60)
    if host.last_seen_at is None:
        return "never reported"
    m = metrics or {}
    disks = [d.get("used_pct") for d in (m.get("disks") or {}).values() if isinstance(d, dict)]
    disk = max((d for d in disks if isinstance(d, int | float)), default=None)
    return f"CPU {pct(m.get('cpu_used_pct'))} mem {pct(m.get('mem_used_pct'))} disk {pct(disk)}"


@router.get("/systems", response_class=AsciiJSONResponse)
def systems(request: Request, _: Device) -> AsciiJSONResponse:
    rt = runtime(request)
    now, policy = rt.clock.now(), host_policy(rt.settings)
    items: list[tuple[HealthState, str, dict[str, Any]]] = []
    with rt.db.connect() as conn:
        hosts = HostRepository(conn, rt.clock)
        for h in hosts.list_hosts(enabled_only=True):
            sample = hosts.latest_sample(h.id)
            items.append(
                (
                    h.state,
                    h.name,
                    {
                        "kind": "host",
                        "id": h.id,
                        "name": text(h.name, 40),
                        "state": h.state.value,
                        "line": host_line(h, sample.metrics if sample else None),
                        "sub": text(h.role or h.hostname or "", 40),
                        "seen": ago(h.last_seen_at, now),
                        "tiles": host_tiles(h, sample.metrics if sample else {}, policy),
                    },
                )
            )
        checks = CheckRepository(conn, rt.clock)
        for c in checks.list_checks(enabled_only=True):
            latest = checks.latest(c.id)
            items.append(
                (
                    c.state,
                    c.name,
                    {
                        "kind": "service",
                        "id": c.id,
                        "name": text(c.name, 40),
                        "state": c.state.value,
                        "line": text(latest.observed if latest else "not run yet", 60),
                        "type": text(c.kind, 10),
                        "lat": round(latest.latency_ms) if latest and latest.latency_ms is not None else None,
                        "seen": ago(latest.at if latest else None, now),
                    },
                )
            )
    items.sort(key=lambda t: (worst_first(t[0]), t[1]))
    body = {"items": [i[2] for i in items[:LIST_MAX]], "total": len(items)}
    return reply(body, lambda b: bool(b["items"]) and b["items"].pop() is not None)


def _series(samples: list[Any], key: str) -> list[float]:
    values = [s.metrics.get(key) for s in samples]
    return [float(v) for v in values if isinstance(v, int | float) and not isinstance(v, bool)]


def host_lines(host: HostRecord, repo: HostRepository, now: dt.datetime) -> list[str]:
    latest = repo.latest_sample(host.id)
    hour = repo.samples(host.id, (now - dt.timedelta(hours=1)).isoformat(), 400)
    m = latest.metrics if latest else {}
    lines = [
        f"State: {host.state.value} since {ago(host.state_since, now)}",
        f"Last report: {ago(host.last_seen_at, now)}",
    ]
    if host.role:
        lines.append(text(f"Role: {host.role}"))
    for reason in host.state_reasons[:3]:
        lines.append(text(f"! {reason.get('check')} {reason.get('observed')} (expected {reason.get('expected')})"))
    for label, key, unit in (
        ("CPU", "cpu_used_pct", "%"),
        ("Memory", "mem_used_pct", "%"),
        ("Temperature", "temp_c", " C"),
    ):
        series = _series(hour, key)
        if isinstance(m.get(key), int | float):
            trend = f" (1 h avg {sum(series) / len(series):.0f}{unit}, max {max(series):.0f}{unit})" if series else ""
            lines.append(f"{label}: {m[key]:.0f}{unit}{trend}")
    for mount, d in sorted((m.get("disks") or {}).items())[:3]:
        if isinstance(d, dict) and isinstance(d.get("used_pct"), int | float):
            free = d.get("free_bytes")
            free_text = f", {free / 1e9:.1f} GB free" if isinstance(free, int | float) else ""
            lines.append(text(f"Disk {mount}: {d['used_pct']:.0f}% used{free_text}"))
    if isinstance(m.get("load_1m"), int | float):
        lines.append(f"Load: {m.get('load_1m')} / {m.get('load_5m')} / {m.get('load_15m')}")
    if isinstance(m.get("uptime_s"), int | float):
        lines.append(f"Uptime: {span(m['uptime_s'])}")
    procs = m.get("processes") or {}
    if procs:
        lines.append(text("Processes: " + ", ".join(f"{k} x{v}" for k, v in procs.items())))
    containers = m.get("containers")
    if isinstance(containers, dict):
        running = sum(1 for c in containers.values() if isinstance(c, dict) and c.get("state") == "running")
        unhealthy = sum(1 for c in containers.values() if isinstance(c, dict) and c.get("health") == "unhealthy")
        lines.append(f"Containers: {running} of {len(containers)} running, {unhealthy} unhealthy")
    devices = m.get("serial_devices")
    if isinstance(devices, list):
        shown = ", ".join(f"{d.get('tty')} {d.get('vendor_id', '?')}:{d.get('product_id', '?')}" for d in devices[:3])
        lines.append(text(f"Serial: {shown or 'none attached'}"))
    usb = m.get("usb_devices")
    if isinstance(usb, list):
        other = [d for d in usb if isinstance(d, dict) and not d.get("ttys")]
        shown = ", ".join(
            str(d.get("product") or f"{d.get('vendor_id', '?')}:{d.get('product_id', '?')}") for d in other[:3]
        )
        lines.append(text(f"USB: {len(usb)} attached" + (f"; also {shown}" if shown else "")))
    units = m.get("units")
    if isinstance(units, dict) and units:
        lines.append(text("Services: " + ", ".join(f"{u} {s}" for u, s in units.items())))
    if m.get("time_synced") is not None or host.clock_skew_s is not None:
        synced = {True: "synchronised", False: "NOT synchronised", None: "sync unknown"}[m.get("time_synced")]
        offset = f", offset {host.clock_skew_s:+.0f} s" if host.clock_skew_s is not None else ""
        lines.append(f"Clock: {synced}{offset}")
    if isinstance(m.get("oom_kills_1h"), int):
        lines.append(f"Kernel: {m['oom_kills_1h']} OOM kill(s) in the last hour")
    lines.append(text(f"Agent {host.agent_version or '-'} on {host.hostname or '-'}"))
    return lines


def check_lines(check: CheckRecord, repo: CheckRepository, now: dt.datetime) -> list[str]:
    results = repo.results(check.id, 20)
    latest = results[-1] if results else None
    lines = [f"State: {check.state.value} since {ago(check.state_since, now)}", text(f"{check.kind} {check.target}")]
    if latest is None:
        return [*lines, "Not run yet"]
    lines += [
        text(f"Result {ago(latest.at, now)}: {latest.outcome.value}"),
        text(latest.observed, 120),
        text(f"Expected: {latest.expected}", 120),
    ]
    latencies = [r.latency_ms for r in results if r.latency_ms is not None]
    if latencies:
        average = sum(latencies) / len(latencies)
        lines.append(f"Latency: avg {average:.0f} ms, max {max(latencies):.0f} ms (last {len(latencies)})")
    passed = sum(1 for r in results if r.outcome.value == "PASS")
    lines.append(f"Passed {passed} of the last {len(results)} runs")
    data = latest.data or {}
    for key, value in (data.get("captured") or {}).items():
        lines.append(text(f"{key}: {value}"))
    if check.kind == "jenkins" and "executors_total" in data:
        lines += [
            f"Executors: {data.get('executors_busy')}/{data.get('executors_total')} busy",
            f"Nodes online: {data.get('nodes_online')}/{data.get('nodes')}",
            f"Queue: {data.get('queue')} ({data.get('queue_stuck')} stuck)",
        ]
        for name, job in list((data.get("jobs") or {}).items())[:5]:
            lines.append(text(f"Job {name}: {job.get('last_result') or 'none'} #{job.get('last_completed') or '-'}"))
    lines.append(f"Every {check.interval_s} s, timeout {check.timeout_s} s")
    return lines


WORD = {"HEALTHY": "UP", "DEGRADED": "WARN", "CRITICAL": "DOWN", "OFFLINE": "DOWN", "UNKNOWN": "NO DATA"}


def host_detail_fields(host: HostRecord, repo: HostRepository, now: dt.datetime, policy: HostPolicy) -> dict[str, Any]:
    latest = repo.latest_sample(host.id)
    m = latest.metrics if latest else {}
    hour = repo.samples(host.id, isoformat_z(now - dt.timedelta(hours=1)), 400)
    raw_platform = m.get("platform")
    platform: dict[str, Any] = raw_platform if isinstance(raw_platform, dict) else {}
    sub = " - ".join(x for x in (host.role, host.hostname, platform.get("os")) if x)
    facts = [
        ["Last report", ago(host.last_seen_at, now)],
        [
            "Load",
            " ".join(f"{m[k]:.2f}" for k in ("load_1m", "load_5m", "load_15m") if _num(m.get(k)) is not None) or "-",
        ],
        ["Uptime", uptime_text(m.get("uptime_s"))],
        ["Agent", f"{host.agent_version or '-'} on {host.hostname or '-'}"],
    ]
    if platform.get("kernel"):
        facts.append(["Kernel", str(platform["kernel"])])
    if isinstance(m.get("process_count"), int):
        facts.append(["Processes", str(m["process_count"])])
    return {
        "sub": text(sub, 60),
        "tiles": host_tiles(host, m, policy),
        "rows": host_rows(host, m),
        "facts": [[text(k, 16), text(v, 40)] for k, v in facts],
        "reasons": [{"t": text(f"{r.get('check')} {r.get('observed')} (expected {r.get('expected')})", 100),
                     "l": _LEVEL.get(r.get("level", ""), "warn")} for r in host.state_reasons[:4]],
        "series": host_series(hour),
    }  # fmt: skip


def service_detail_fields(check: CheckRecord, repo: CheckRepository, now: dt.datetime) -> dict[str, Any]:
    results = repo.results(check.id, 30)
    latest = results[-1] if results else None
    latencies = [r.latency_ms for r in results if r.latency_ms is not None]
    answered = sum(1 for r in results if r.outcome.value in ("PASS", "WARN"))
    facts = [["Target", check.target], ["Every", f"{check.interval_s} s, timeout {check.timeout_s} s"]]
    for key, value in ((latest.data or {}).get("captured") or {}).items() if latest else []:
        facts.append([key, str(value)])
    return {
        "word": WORD.get(check.state.value, check.state.value),
        "type": text(check.kind, 10),
        "lat": round(latest.latency_ms) if latest and latest.latency_ms is not None else None,
        "avg": round(sum(latencies) / len(latencies)) if latencies else None,
        "max": round(max(latencies)) if latencies else None,
        "pct": round(100 * answered / len(results)) if results else None,
        "runs": len(results),
        "strip": "".join({"PASS": "P", "WARN": "W", "FAIL": "F"}.get(r.outcome.value, "U") for r in results[-24:]),
        "obs": text(latest.observed if latest else "not run yet", 140),
        "exp": text(latest.expected if latest else "", 100),
        "seen": ago(latest.at if latest else None, now),
        "facts": [[text(k, 16), text(v, 60)] for k, v in facts][:8],
        "series": {"lat": downsample(latencies)} if len(latencies) >= 2 else {},
    }


@router.get("/systems/{kind}/{item_id}", response_class=AsciiJSONResponse)
def system_detail(request: Request, kind: str, item_id: str, _: Device) -> AsciiJSONResponse:
    rt = runtime(request)
    now = rt.clock.now()
    with rt.db.connect() as conn:
        if kind == "host":
            hosts = HostRepository(conn, rt.clock)
            host = hosts.get(item_id)
            if host is None:
                raise api_error(404, "not_found", "unknown host")
            body = {
                "kind": kind,
                "id": host.id,
                "name": text(host.name, 40),
                "state": host.state.value,
                "lines": host_lines(host, hosts, now)[:LINES_MAX],
            } | host_detail_fields(host, hosts, now, host_policy(rt.settings))
        elif kind == "service":
            checks = CheckRepository(conn, rt.clock)
            check = checks.get(item_id)
            if check is None:
                raise api_error(404, "not_found", "unknown service")
            body = {
                "kind": kind,
                "id": check.id,
                "name": text(check.name, 40),
                "state": check.state.value,
                "lines": check_lines(check, checks, now)[:LINES_MAX],
            } | service_detail_fields(check, checks, now)
        else:
            raise api_error(404, "not_found", "kind is host or service")
    return reply(body, lambda b: bool(b["lines"]) and b["lines"].pop() is not None)


# --- Incidents ------------------------------------------------------------------------------------------------------


def incident_item(i: IncidentRecord, now: dt.datetime) -> dict[str, Any]:
    if i.status == "ACTIVE":
        when = "for " + span((now - dt.datetime.fromisoformat(i.started_at)).total_seconds())
    else:
        when = "resolved " + ago(i.resolved_at, now)
    return {
        "id": i.id,
        "title": text(i.title, 60),
        "severity": i.severity.value,
        "status": i.status,
        "ack": i.acknowledged_at is not None,
        "when": when,
        "summary": text(i.summary, 100),
    }


@router.get("/incidents", response_class=AsciiJSONResponse)
def incidents(request: Request, _: Device) -> AsciiJSONResponse:
    rt = runtime(request)
    now = rt.clock.now()
    with rt.db.connect() as conn:
        repo = IncidentRepository(conn, rt.clock)
        active = repo.active()[:15]
        recent = repo.list_incidents("resolved", 5)
    body = {"active": len(active), "items": [incident_item(i, now) for i in [*active, *recent]]}
    return reply(body, lambda b: bool(b["items"]) and b["items"].pop() is not None)


def ai_note(repo: IncidentRepository, incident: IncidentRecord, now: dt.datetime) -> dict[str, Any] | None:
    """The stored AI summary, if any (S7): advisory, and `older` once the incident has changed since. The board shows
    it in its own card; it never asks the model itself."""
    stored = AIRepository(repo.conn, repo.clock).latest("incident", incident.id)
    if stored is None or not stored.output.get("summary"):
        return None
    older = stored.basis != incident_basis(repo, incident)
    return {"t": text(stored.output["summary"], 240), "older": older, "when": ago(stored.created_at, now)}


def incident_detail_body(repo: IncidentRepository, incident: IncidentRecord, now: dt.datetime) -> dict[str, Any]:
    lines = [
        f"Severity: {incident.severity.value}",
        f"Status: {incident.status} ({incident_item(incident, now)['when']})",
        f"Began: {ago(incident.started_at, now)}",
        f"Now: {incident.current_state.value}",
        text(f"Resource: {incident.resource_name} ({incident.resource_kind})"),
    ]
    if incident.acknowledged_at:
        note = f": {incident.ack_note}" if incident.ack_note else ""
        lines.append(
            text(f"Acknowledged {ago(incident.acknowledged_at, now)} by {incident.acknowledged_by}{note}", 120)
        )
    elif incident.status == "ACTIVE":
        lines.append("Not acknowledged")
    if incident.resolution:
        lines.append(text(f"Resolution: {incident.resolution}", 120))
    for e in incident.evidence.get("reasons", [])[:3]:
        lines.append(text(f"! {e.get('check')} {e.get('observed')} (expected {e.get('expected')})", 120))
    latest = incident.evidence.get("latest")
    if isinstance(latest, dict):
        lines.append(text(f"! {latest.get('observed')} (expected {latest.get('expected')})", 120))
    extra = insight(repo.conn, repo.clock, incident, investigations=1)  # S8
    if extra.cause:
        lines.insert(0, text(f"Likely cause: {extra.cause}", 160))
    fix = first_fix(extra.proposals)
    if fix:
        lines.append(text(f"Fix: {fix}", 120))
    if extra.investigations:
        lines.append(text(f"Investigated {ago(extra.investigations[0].created_at, now)}: "
                          f"{extra.investigations[0].summary}", 140))  # fmt: skip
    lines.append("Timeline:")
    for e in repo.events(incident.id, 6):
        lines.append(text(f"  {ago(e.at, now)}: {e.event}"))
    return {
        "id": incident.id,
        "title": text(incident.title, 60),
        "severity": incident.severity.value,
        "status": incident.status,
        "summary": text(incident.summary, 160),
        "can_ack": incident.status == "ACTIVE" and incident.acknowledged_at is None,
        "when": incident_item(incident, now)["when"],
        "ack_by": text(incident.acknowledged_by, 40) if incident.acknowledged_at else None,
        "ai": ai_note(repo, incident, now),
        "lines": lines[:LINES_MAX],
    }


@router.get("/incidents/{incident_id}", response_class=AsciiJSONResponse)
def incident_detail(request: Request, incident_id: str, _: Device) -> AsciiJSONResponse:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = IncidentRepository(conn, rt.clock)
        incident = repo.get(incident_id)
        if incident is None:
            raise api_error(404, "not_found", "unknown incident")
        body = incident_detail_body(repo, incident, rt.clock.now())
    return reply(body, lambda b: bool(b["lines"]) and b["lines"].pop() is not None)


@router.post("/incidents/{incident_id}/ack", response_class=AsciiJSONResponse)
def acknowledge(request: Request, incident_id: str, principal: Device) -> AsciiJSONResponse:
    """Acknowledge from the board (stops reminders; audited as `device:<token name>`)."""
    rt = runtime(request)
    if not rt.device_actions.hit(principal.token_id):
        raise api_error(429, "too_many_requests", "too many actions from this device; wait a minute")
    with rt.db.connect() as conn:
        repo = IncidentRepository(conn, rt.clock)
        if repo.get(incident_id) is None:
            raise api_error(404, "not_found", "unknown incident")
        try:
            incident, changed = repo.acknowledge(incident_id, f"device:{principal.name}", "acknowledged on the board")
        except IncidentError as e:
            raise api_error(409, "conflict", str(e)) from None
        body = {"changed": changed} | incident_detail_body(repo, incident, rt.clock.now())
    return reply(body, lambda b: bool(b["lines"]) and b["lines"].pop() is not None)


# --- Readiness ------------------------------------------------------------------------------------------------------


def profile_item(repo: ReadinessRepository, name: str, now: dt.datetime) -> dict[str, Any] | None:
    profile = repo.profile_by_name(name)
    if profile is None:
        return None
    runs = repo.runs(profile.id, 1)
    item: dict[str, Any] = {
        "name": text(profile.name, 40),
        "title": text(profile.title, 60),
        "verdict": profile.last_verdict.value if profile.last_verdict else "UNKNOWN",
        "when": ago(profile.last_evaluated_at, now),
        "lines": [],
    }
    if runs:
        item["counts"] = {k.lower(): int(v) for k, v in runs[0].counts.items()}
        for r in repo.results(runs[0].id)[:14]:
            line = {
                "state": r.state.value,
                "text": text(f"{r.name}{'' if r.mandatory else ' (optional)'}: {r.observed}", 90),
            }
            if r.state.value != "PASS" and r.remediation:
                line["fix"] = text(r.remediation, 110)
            item["lines"].append(line)
    return item


def _trim_profiles(body: dict[str, Any]) -> bool:
    for item in reversed(body["items"]):
        if item["lines"]:
            item["lines"].pop()
            return True
    return bool(body["items"]) and body["items"].pop() is not None


@router.get("/readiness", response_class=AsciiJSONResponse)
def readiness(request: Request, _: Device) -> AsciiJSONResponse:
    rt = runtime(request)
    now = rt.clock.now()
    with rt.db.connect() as conn:
        repo = ReadinessRepository(conn, rt.clock)
        items = [profile_item(repo, p.name, now) for p in profiles_worst_first(repo.profiles())[:PROFILES_MAX]]
    return reply({"items": [i for i in items if i is not None]}, _trim_profiles)


@router.post("/readiness/{name}/run", response_class=AsciiJSONResponse)
def recheck(
    request: Request, name: str, principal: Device, _body: Annotated[dict[str, Any] | None, Body()] = None
) -> AsciiJSONResponse:
    """Re-run the profile's checks now and evaluate (read-only probes toward allowlisted targets; audited)."""
    rt = runtime(request)
    if not rt.device_actions.hit(principal.token_id):
        raise api_error(429, "too_many_requests", "too many actions from this device; wait a minute")
    try:
        run_profile(rt.db, rt.clock, rt.settings, name, "api", f"device:{principal.name}", refresh=True)
    except ReadinessError:
        raise api_error(404, "not_found", "unknown readiness profile") from None
    with rt.db.connect() as conn:
        item = profile_item(ReadinessRepository(conn, rt.clock), name, rt.clock.now())
    return reply({"items": [item]}, _trim_profiles)
