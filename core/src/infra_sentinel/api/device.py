"""Endpoints for the ESP-Mosaico console (see docs/adr/0007-mosaico-console.md).

Board constraints: responses are read into a 16 KB buffer, the device font is ASCII-only, and the device polls (no
WebSocket client). The device decides LIVE vs STALE itself from `poll_after_s`/`stale_after_s` and the time of its
last successful fetch, so a dead core can never look live.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from infra_sentinel.api.deps import Principal, require_scope, runtime
from infra_sentinel.api.health import guarded_self_check
from infra_sentinel.clock import isoformat_z
from infra_sentinel.db.repositories.checks import CheckRepository
from infra_sentinel.db.repositories.hosts import HostRepository
from infra_sentinel.db.repositories.incidents import IncidentRepository
from infra_sentinel.db.repositories.readiness import ReadinessRepository, profiles_worst_first
from infra_sentinel.domain.evidence import HEALTH_PRECEDENCE
from infra_sentinel.domain.states import HealthState
from infra_sentinel.security.tokens import Scope

log = logging.getLogger(__name__)
ATTENTION_MAX = 4  # host names listed on the board, worst first

router = APIRouter(prefix="/api/v1/device")

DEVICE_SCHEMA_VERSION = 1
MAX_DEVICE_RESPONSE_BYTES = 16 * 1024


class AsciiJSONResponse(JSONResponse):
    def render(self, content: Any) -> bytes:
        body = json.dumps(content, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii")
        if len(body) > MAX_DEVICE_RESPONSE_BYTES:
            raise ValueError(
                f"device response is {len(body)} bytes; the board reads at most {MAX_DEVICE_RESPONSE_BYTES}"
            )
        return body


@router.get("/summary", response_class=AsciiJSONResponse)
def summary(request: Request, _: Annotated[Principal, Depends(require_scope(Scope.DEVICE))]) -> AsciiJSONResponse:
    rt = runtime(request)
    report = guarded_self_check(request)
    body: dict[str, Any] = {
        "v": DEVICE_SCHEMA_VERSION,
        "core_state": report.state.value,
        "generated_at": isoformat_z(rt.clock.now()),
        "poll_after_s": rt.settings.device_poll_after_s,
        "stale_after_s": rt.settings.device_stale_after_s,
    }
    body.update(_hosts_overview(request))
    body.update(_incidents_overview(request))
    body.update(_readiness_overview(request))
    return AsciiJSONResponse(body)


def _readiness_overview(request: Request) -> dict[str, Any]:
    """Optional `readiness` (S4): up to ATTENTION_MAX profiles with their latest verdict and when it was reached, and
    `readiness_counts` over every profile. A verdict older than the device's stale window is reported as UNKNOWN
    (never an old READY)."""
    rt = runtime(request)
    try:
        with rt.db.connect() as conn:
            profiles = ReadinessRepository(conn, rt.clock).profiles()
    except sqlite3.Error:
        log.exception("device summary: readiness unavailable")
        return {}
    now = rt.clock.now()
    out = []
    counts = {"total": 0, "ready": 0, "warnings": 0, "not_ready": 0, "unknown": 0}
    key = {"READY": "ready", "READY_WITH_WARNINGS": "warnings", "NOT_READY": "not_ready"}
    for i, p in enumerate(profiles_worst_first(profiles)):
        verdict = p.last_verdict.value if p.last_verdict else "UNKNOWN"
        at = p.last_evaluated_at
        too_old = (
            p.schedule_every_s
            and at
            and ((now - dt.datetime.fromisoformat(at)).total_seconds() > 3 * p.schedule_every_s)
        )
        shown = "UNKNOWN" if too_old else verdict
        counts["total"] += 1
        counts[key.get(shown, "unknown")] += 1
        if i < ATTENTION_MAX:
            out.append({"name": p.name, "title": p.title[:60], "verdict": shown, "at": at})
    # Console v3 (ADR-0022): every profile counted, so Home can say "READY 4/5" though it lists only the worst few.
    return {"readiness": out, "readiness_counts": counts}


def _incidents_overview(request: Request) -> dict[str, Any]:
    """Optional `incidents` (S3): active incident counts and up to ATTENTION_MAX of them, critical and
    unacknowledged first. Omitted if the incidents cannot be read."""
    rt = runtime(request)
    try:
        with rt.db.connect() as conn:
            active = IncidentRepository(conn, rt.clock).active()
    except sqlite3.Error:
        log.exception("device summary: incidents unavailable")
        return {}
    return {
        "incidents": {
            "active": len(active),
            "critical": sum(1 for i in active if i.severity.value == "CRITICAL"),
            "unacknowledged": sum(1 for i in active if i.acknowledged_at is None),
            "list": [
                {
                    "id": i.id,
                    "name": i.resource_name,
                    "severity": i.severity.value,
                    "ack": i.acknowledged_at is not None,
                }
                for i in active[:ATTENTION_MAX]
            ],
        }
    }


def _hosts_overview(request: Request) -> dict[str, Any]:
    """Optional fields (schema still v1): `hosts` (S1) and `services` (S2) counts by state, and `attention`: up to
    ATTENTION_MAX hosts or services that are not HEALTHY, worst first.

    Omitted entirely if the inventory cannot be read, so the board never shows invented counts."""
    rt = runtime(request)
    try:
        with rt.db.connect() as conn:
            hosts = HostRepository(conn, rt.clock).list_hosts(enabled_only=True)
            checks = CheckRepository(conn, rt.clock).list_checks(enabled_only=True)
    except sqlite3.Error:
        log.exception("device summary: inventory unavailable")
        return {}

    def counts(states: list[HealthState]) -> dict[str, int]:
        out = {"total": len(states)} | {state.value.lower(): 0 for state in HealthState}
        for state in states:
            out[state.value.lower()] += 1
        return out

    items = [(h.state, h.name) for h in hosts] + [(c.state, c.name) for c in checks]
    attention = sorted(
        (item for item in items if item[0] is not HealthState.HEALTHY),
        key=lambda item: (HEALTH_PRECEDENCE.index(item[0]), item[1]),
    )[:ATTENTION_MAX]
    return {
        "hosts": counts([h.state for h in hosts]),
        "services": counts([c.state for c in checks]),
        "attention": [{"name": name, "state": state.value} for state, name in attention],
    }
