"""Incident correlation (S8, ADR-0018): which open incidents are probably one problem. Deterministic and explainable.

Rules, strongest first:
1. Network: while Sentinel cannot reach any remote target (the `sentinel:network` incident), every incident about
   something reached over the network is probably that.
2. Dependency: a service check linked to a host (`checks.host_id`) is probably failing because of its host when the
   host has an open incident or is OFFLINE.
3. Same host: a forecast risk and the host's own incident are about the same machine.
4. Time: incidents that began within WINDOW of each other, and are not related otherwise, may be one event.

Relations are information for people (dashboard, board, messages, AI context): they never suppress an incident or a
notification.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from infra_sentinel.clock import Clock
from infra_sentinel.db.repositories.checks import CheckRecord, CheckRepository
from infra_sentinel.db.repositories.hosts import HostRecord, HostRepository
from infra_sentinel.db.repositories.incidents import IncidentRecord, IncidentRepository
from infra_sentinel.domain.states import HealthState

WINDOW = dt.timedelta(minutes=3)


@dataclass(frozen=True)
class Relation:
    kind: str  # "cause": the other is the probable cause of this one; "effect": the converse; "related"; "together"
    incident_id: str | None  # None when the cause is a state, not an incident (a host OFFLINE before its incident)
    text: str


def _span(a: str, b: str) -> dt.timedelta:
    return abs(dt.datetime.fromisoformat(a) - dt.datetime.fromisoformat(b))


def correlate(
    incidents: Sequence[IncidentRecord],
    checks: dict[str, CheckRecord],
    hosts: dict[str, HostRecord],
    remote_checks: set[str],
) -> dict[str, list[Relation]]:
    out: dict[str, list[Relation]] = {i.id: [] for i in incidents}
    vantage = next((i for i in incidents if i.resource_kind == "sentinel"), None)
    host_incident = {i.resource_id: i for i in incidents if i.resource_kind == "host" and i.key.startswith("host:")}
    linked: set[tuple[str, str]] = set()

    def link(effect: IncidentRecord, cause: IncidentRecord, text: str, back: str) -> None:
        out[effect.id].append(Relation("cause", cause.id, text))
        out[cause.id].append(Relation("effect", effect.id, back))
        linked.update({(effect.id, cause.id), (cause.id, effect.id)})

    for i in incidents:
        if i is vantage:
            continue
        remote = i.resource_kind == "host" or (i.resource_kind == "check" and i.resource_id in remote_checks)
        if vantage is not None and remote:
            link(i, vantage, "Sentinel cannot reach the lab network, so this may not be a problem of its own",
                 f"{i.title} (probably the same network problem)")  # fmt: skip
            continue
        if i.resource_kind == "check":
            check = checks.get(i.resource_id)
            host = hosts.get(check.host_id) if check and check.host_id else None
            if host is None:
                continue
            if host.id in host_incident:
                cause = host_incident[host.id]
                link(i, cause, f"{host.name} is {cause.current_state.value.lower()}: this service runs on it",
                     f"{i.title} (runs on {host.name})")  # fmt: skip
            elif host.state is HealthState.OFFLINE:
                out[i.id].append(Relation("cause", None, f"{host.name} is offline: this service runs on it"))
        elif i.key.startswith("risk:") and i.resource_id in host_incident:
            other = host_incident[i.resource_id]
            out[i.id].append(Relation("related", other.id, f"the same host: {other.title}"))
            out[other.id].append(Relation("related", i.id, f"a forecast on the same host: {i.title}"))
            linked.update({(i.id, other.id), (other.id, i.id)})
    for a in incidents:
        for b in incidents:
            if a.id >= b.id or (a.id, b.id) in linked or _span(a.started_at, b.started_at) > WINDOW:
                continue
            minutes = max(1, round(_span(a.started_at, b.started_at).total_seconds() / 60))
            out[a.id].append(Relation("together", b.id, f"began within {minutes} min of: {b.title}"))
            out[b.id].append(Relation("together", a.id, f"began within {minutes} min of: {a.title}"))
    return out


def correlations(conn: sqlite3.Connection, clock: Clock) -> dict[str, list[Relation]]:
    """Relations between the open incidents, from the database."""
    from infra_sentinel.incidents import is_remote  # here: incidents.py imports the forecasts, which come first

    checks = {c.id: c for c in CheckRepository(conn, clock).list_checks()}
    hosts = {h.id: h for h in HostRepository(conn, clock).list_hosts()}
    remote = {c.id for c in checks.values() if is_remote(c.kind, c.target)}
    return correlate(IncidentRepository(conn, clock).active(), checks, hosts, remote)


def probable_cause(relations: Sequence[Relation]) -> str | None:
    return next((r.text for r in relations if r.kind == "cause"), None)


def relation_view(r: Relation) -> dict[str, str | None]:
    return {"kind": r.kind, "incident_id": r.incident_id, "text": r.text}
