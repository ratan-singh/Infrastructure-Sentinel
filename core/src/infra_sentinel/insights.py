"""What S8 adds to an incident wherever it is shown (dashboard, board, AI): its probable cause and related
incidents, suggested fixes, and its latest investigations (ADR-0018)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from infra_sentinel.clock import Clock
from infra_sentinel.correlation import Relation, correlations, probable_cause
from infra_sentinel.db.repositories.checks import CheckRepository
from infra_sentinel.db.repositories.hosts import HostRepository
from infra_sentinel.db.repositories.incidents import IncidentRecord
from infra_sentinel.db.repositories.trends import InvestigationRecord, TrendRepository
from infra_sentinel.remediation import Proposal, for_incident


@dataclass(frozen=True)
class Insight:
    relations: list[Relation]
    cause: str | None
    proposals: list[Proposal]
    investigations: list[InvestigationRecord]


def insight(conn: sqlite3.Connection, clock: Clock, incident: IncidentRecord, investigations: int = 3) -> Insight:
    relations = correlations(conn, clock).get(incident.id, []) if incident.active else []
    check = CheckRepository(conn, clock).get(incident.resource_id) if incident.resource_kind == "check" else None
    host_id = incident.resource_id if incident.resource_kind == "host" else (check.host_id if check else None)
    hosts = HostRepository(conn, clock)
    host = hosts.get(host_id) if host_id else None
    macos = is_mac(hosts, host.id) if host else False
    proposals = for_incident(
        incident.evidence, incident.resource_kind, host.name if host else None, check, incident.key, macos
    )
    runs = (
        TrendRepository(conn, clock).investigations("incident", incident.id, investigations) if investigations else []
    )
    return Insight(relations, probable_cause(relations), proposals, runs)


def is_mac(hosts: HostRepository, host_id: str) -> bool:
    """Whether the host's latest report comes from a Mac (agent 0.4 sends platform.os "macOS ...")."""
    latest = hosts.latest_sample(host_id)
    platform = latest.metrics.get("platform") if latest else None
    return isinstance(platform, dict) and str(platform.get("os", "")).startswith("macOS")


def first_fix(proposals: list[Proposal]) -> str | None:
    """The first proposal and its first command, in one line (the board, the AI)."""
    if not proposals:
        return None
    p = proposals[0]
    command = next((s.command for s in p.steps if s.command), None)
    return f"{p.title}" + (f" - try: {command}" if command else "")


def views(i: Insight) -> dict[str, Any]:
    from infra_sentinel.correlation import relation_view
    from infra_sentinel.investigate import investigation_view
    from infra_sentinel.remediation import proposal_view

    return {
        "cause": i.cause,
        "related": [relation_view(r) for r in i.relations],
        "proposals": [proposal_view(p) for p in i.proposals],
        "investigations": [investigation_view(r) for r in i.investigations],
    }
