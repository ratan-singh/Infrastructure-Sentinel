"""Host inventory, state, metrics and events, and host management: add (with the agent token), rotate the token,
disable / enable, remove (admin scope)."""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from infra_sentinel.api.deps import Principal, api_error, require_scope, runtime
from infra_sentinel.clock import isoformat_z
from infra_sentinel.config import Settings
from infra_sentinel.db.repositories.hosts import HostError, HostRecord, HostRepository, Sample
from infra_sentinel.domain.hosts import HostPolicy, temperature_threshold
from infra_sentinel.monitor import host_policy
from infra_sentinel.readiness import rename_host_in_profiles
from infra_sentinel.security.tokens import Scope

router = APIRouter(prefix="/api/v1/hosts")
Admin = Annotated[Principal, Depends(require_scope(Scope.ADMIN))]


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def headline_disk(disks: dict[str, dict[str, Any]], reasons: list[dict[str, str]]) -> str | None:
    """The filesystem a card shows: the one a rule is complaining about (critical first), else "/", else the fullest."""
    for level in ("CRITICAL", "DEGRADED"):
        for r in reasons:
            mount = r.get("check", "").partition(":")[2]
            if r.get("level") == level and r.get("check", "").startswith(("disk:", "inodes:")) and mount in disks:
                return mount
    if "/" in disks:
        return "/"
    return max(disks, key=lambda k: disks[k]["used_pct"], default=None)


def headline_metrics(sample: Sample | None, reasons: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """What a host card shows: CPU, memory, swap, fullest disk, load, temperature, uptime, throughput, platform and
    an inventory count. Values the agent did not report are null (never zero)."""
    if sample is None:
        return {}
    m = sample.metrics
    disks = {
        k: d
        for k, d in (m.get("disks") or {}).items()
        if isinstance(d, dict) and _number(d.get("used_pct")) is not None
    }
    fullest = max(disks.items(), key=lambda kv: kv[1]["used_pct"], default=None)
    shown = headline_disk(disks, reasons or [])
    containers = m.get("containers") if isinstance(m.get("containers"), dict) else None
    running = sum(1 for c in (containers or {}).values() if isinstance(c, dict) and c.get("state") == "running")
    units = m.get("units") if isinstance(m.get("units"), dict) else None
    raw_net = m.get("net")
    net: dict[str, Any] = raw_net if isinstance(raw_net, dict) else {}
    return {
        "observed_at": sample.observed_at,
        "cpu_used_pct": m.get("cpu_used_pct"),
        "cpu_count": m.get("cpu_count"),
        "mem_used_pct": m.get("mem_used_pct"),
        "mem_total_bytes": m.get("mem_total_bytes"),
        "mem_available_bytes": m.get("mem_available_bytes"),
        "swap_used_pct": m.get("swap_used_pct"),
        "swap_total_bytes": m.get("swap_total_bytes"),
        "swap_used_bytes": m.get("swap_used_bytes"),
        "swap_dynamic": m.get("swap_dynamic") is True,  # macOS: swap grows as needed, no size to judge against
        "disk_used_pct_max": fullest[1]["used_pct"] if fullest else None,
        "disk": {"mount": shown, "used_pct": disks[shown]["used_pct"], "total_bytes": disks[shown].get("total_bytes"),
                 "free_bytes": disks[shown].get("free_bytes")} if shown else None,
        "temp_c": m.get("temp_c"),
        "uptime_s": m.get("uptime_s"),
        "load_1m": m.get("load_1m"),
        "load_5m": m.get("load_5m"),
        "load_15m": m.get("load_15m"),
        "net_rx_bps": _number(net.get("rx_bps")),
        "net_tx_bps": _number(net.get("tx_bps")),
        "platform": m.get("platform") if isinstance(m.get("platform"), dict) else None,
        "containers": {"running": running, "total": len(containers)} if containers is not None else None,
        "units": {"running": sum(1 for v in units.values() if v == "running"), "total": len(units)} if units else None,
        "serial_devices": len(m["serial_devices"]) if isinstance(m.get("serial_devices"), list) else None,
        "usb_devices": len(m["usb_devices"]) if isinstance(m.get("usb_devices"), list) else None,
        "time_synced": m.get("time_synced"),
    }  # fmt: skip


def host_limits(settings: Settings) -> dict[str, list[float]]:
    """The warning and critical levels of the host rules (ADR-0006), for drawing; states still come from the rules."""
    policy = host_policy(settings)
    return {name: [t.warn, t.crit] for name, t in (
        ("cpu", policy.cpu), ("memory", policy.memory), ("swap", policy.swap), ("disk", policy.disk),
        ("inodes", policy.inodes), ("temperature", policy.temperature))}  # fmt: skip


def host_summary(host: HostRecord, latest: Sample | None) -> dict[str, Any]:
    temp = temperature_threshold(HostPolicy(), latest.metrics if latest else {})  # the limits drawn for this host
    return {
        "temp_limits": [temp.warn, temp.crit],
        "id": host.id,
        "name": host.name,
        "role": host.role,
        "enabled": host.enabled,
        "state": host.state.value,
        "state_since": host.state_since,
        "reasons": host.state_reasons,
        "last_seen_at": host.last_seen_at,
        "hostname": host.hostname,
        "agent_version": host.agent_version,
        "metrics": headline_metrics(latest, host.state_reasons),
    }


@router.get("")
def list_hosts(request: Request, _: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = HostRepository(conn, rt.clock)
        hosts = [host_summary(h, repo.latest_sample(h.id)) for h in repo.list_hosts()]
    return {"hosts": hosts, "limits": host_limits(rt.settings)}


def _host_or_404(repo: HostRepository, host_id: str) -> HostRecord:
    host = repo.get(host_id)
    if host is None:
        raise api_error(404, "not_found", "unknown host")
    return host


@router.get("/{host_id}")
def host_detail(request: Request, host_id: str, _: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = HostRepository(conn, rt.clock)
        host = _host_or_404(repo, host_id)
        latest = repo.latest_sample(host.id)
        events = repo.events(host.id, 20)
    return host_summary(host, latest) | {
        "created_at": host.created_at,
        "hostname": host.hostname,
        "agent_version": host.agent_version,
        "boot_id": host.boot_id,
        "clock_skew_s": host.clock_skew_s,
        "limits": host_limits(rt.settings),
        "latest": {
            "observed_at": latest.observed_at,
            "received_at": latest.received_at,
            "metrics": latest.metrics,
            "errors": latest.errors,
        }
        if latest
        else None,
        "events": [
            {"at": e.at, "event": e.event, "from": e.from_state, "to": e.to_state, "detail": e.detail} for e in events
        ],
    }


@router.get("/{host_id}/metrics")
def host_metrics(
    request: Request,
    host_id: str,
    _: Admin,
    since: Annotated[str | None, Query(max_length=40)] = None,
    limit: Annotated[int, Query(ge=1, le=2000)] = 360,
    fields: Annotated[str | None, Query(max_length=300, pattern=r"^[a-z0-9_,]+$")] = None,
) -> dict[str, Any]:
    """Samples, oldest first. `fields` keeps only those metrics (charts need a few numbers, not every inventory)."""
    rt = runtime(request)
    if since is not None:
        try:
            when = dt.datetime.fromisoformat(since.replace("Z", "+00:00"))
        except ValueError:
            raise api_error(422, "invalid", "since must be an ISO 8601 time") from None
        if when.tzinfo is None:
            raise api_error(422, "invalid", "since needs a time zone (for example Z)")
        since = isoformat_z(when)  # stored times compare as text: normalise to the stored form
    keep = {f for f in fields.split(",") if f} if fields else None
    with rt.db.connect() as conn:
        repo = HostRepository(conn, rt.clock)
        host = _host_or_404(repo, host_id)
        samples = repo.samples(host.id, since, limit)

    def pick(metrics: dict[str, Any]) -> dict[str, Any]:
        return metrics if keep is None else {k: v for k, v in metrics.items() if k in keep}

    return {
        "host_id": host.id,
        "samples": [
            {"observed_at": s.observed_at, "metrics": pick(s.metrics), "errors": s.errors if keep is None else []}
            for s in samples
        ],
    }


@router.get("/{host_id}/events")
def host_events(
    request: Request, host_id: str, _: Admin, limit: Annotated[int, Query(ge=1, le=500)] = 100
) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = HostRepository(conn, rt.clock)
        host = _host_or_404(repo, host_id)
        events = repo.events(host.id, limit)
    return {
        "host_id": host.id,
        "events": [
            {"seq": e.seq, "at": e.at, "event": e.event, "from": e.from_state, "to": e.to_state, "detail": e.detail}
            for e in events
        ],
    }


# --- Management (S5) ------------------------------------------------------------------------------------------------


class HostIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    role: str = Field(default="", max_length=64)


class HostPatch(BaseModel):
    """Any of: enable / disable, rename (the id, token and history stay), a new role."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    name: str | None = Field(default=None, min_length=1, max_length=64)
    role: str | None = Field(default=None, max_length=64)


def _host_error(e: HostError) -> HTTPException:
    return api_error(409 if "already exists" in str(e) else 422, "invalid", str(e))


def _install_hint(request: Request, name: str) -> str:
    seen = request.url.hostname or ""
    address = seen if seen and seen not in ("127.0.0.1", "localhost", "::1") else "<Sentinel address>"
    port = runtime(request).settings.port
    return (
        f"sudo ./install.sh --core-url http://{address}:{port} --token-file ./{name}.token"
        "  # on the host, from agent/; then delete the token file\n"
        f"sudo ./install_macos.sh --core-url http://{address}:{port} --token-file ./{name}.token"
        "  # instead, on a Mac (ADR-0020)"
    )


def _by_id(repo: HostRepository, host_id: str) -> HostRecord:
    host = repo.get(host_id)
    if host is None:
        raise api_error(404, "not_found", "unknown host")
    return host


@router.post("")
def add_host(request: Request, body: HostIn, principal: Admin) -> dict[str, Any]:
    """Add a host and issue its agent token: shown in this response only (Sentinel stores its hash)."""
    rt = runtime(request)
    with rt.db.connect() as conn:
        try:
            host, token = HostRepository(conn, rt.clock).create(body.name, body.role, f"token:{principal.name}")
        except HostError as e:
            raise _host_error(e) from None
    return {"host": host_summary(host, None), "token": token, "install": _install_hint(request, host.name)}


@router.post("/{host_id}/rotate-token")
def rotate_token(request: Request, host_id: str, principal: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = HostRepository(conn, rt.clock)
        host, token, revoked = repo.rotate_token(_by_id(repo, host_id).name, f"token:{principal.name}")
    return {"host": host.name, "token": token, "revoked": revoked, "install": _install_hint(request, host.name)}


@router.patch("/{host_id}")
def update_host(request: Request, host_id: str, body: HostPatch, principal: Admin) -> dict[str, Any]:
    """Rename a host (readiness profiles that name it follow), change its role, enable or disable it."""
    given = {k for k in body.model_fields_set if getattr(body, k) is not None}
    if not given:
        raise api_error(422, "invalid", "give name, role and / or enabled")
    rt = runtime(request)
    actor = f"token:{principal.name}"
    profiles: list[str] = []
    with rt.db.connect() as conn:
        repo = HostRepository(conn, rt.clock)
        host = _by_id(repo, host_id)
        try:
            if body.name is not None and body.name != host.name:
                old = host.name
                host = repo.rename(old, body.name, actor)
                profiles = rename_host_in_profiles(conn, rt.clock, old, host.name, actor)
            if body.role is not None:
                host = repo.set_role(host.name, body.role, actor)
            if body.enabled is not None:
                host = repo.set_enabled(host.name, body.enabled, actor)
        except HostError as e:
            raise _host_error(e) from None
        return host_summary(host, repo.latest_sample(host.id)) | {"profiles_updated": profiles}


@router.delete("/{host_id}")
def remove_host(request: Request, host_id: str, principal: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = HostRepository(conn, rt.clock)
        host = repo.remove(_by_id(repo, host_id).name, f"token:{principal.name}")
    return {"removed": host.name}
