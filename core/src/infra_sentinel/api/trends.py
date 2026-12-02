"""Trends, forecast risks and read-only investigations (S8, ADR-0018; admin scope)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from infra_sentinel.api.deps import Principal, api_error, require_scope, runtime
from infra_sentinel.db.repositories.checks import CheckRepository
from infra_sentinel.db.repositories.hosts import HostRepository
from infra_sentinel.db.repositories.trends import TrendRepository
from infra_sentinel.investigate import InvestigationError, investigate, investigation_view
from infra_sentinel.security.tokens import Scope
from infra_sentinel.trends import check_trends, forecast_policy, host_trends, risk_view

router = APIRouter(prefix="/api/v1")
Admin = Annotated[Principal, Depends(require_scope(Scope.ADMIN))]
Days = Annotated[int, Query(ge=1, le=180)]
LEVEL_ORDER = {"warn": 0, "watch": 1, "ok": 2}


@router.get("/hosts/{host_id}/trends")
def host_trend(request: Request, host_id: str, _: Admin, days: Days = 7) -> dict[str, Any]:
    """Hourly rollups, the usual ranges of the past week, and the host's forecasts."""
    rt = runtime(request)
    with rt.db.connect() as conn:
        if HostRepository(conn, rt.clock).get(host_id) is None:
            raise api_error(404, "not_found", "unknown host")
        trends = host_trends(conn, rt.clock, host_id, days)
    policy = forecast_policy(rt.settings)
    return trends | {
        "policy": {"warn_days": policy.warn_days, "watch_days": policy.watch_days, "window_days": policy.window_days}
    }


@router.get("/checks/{check_id}/trends")
def check_trend(request: Request, check_id: str, _: Admin, days: Days = 7) -> dict[str, Any]:
    """Hourly runs, answers and latency, availability over the period, and the usual latency of the past week."""
    rt = runtime(request)
    with rt.db.connect() as conn:
        if CheckRepository(conn, rt.clock).get(check_id) is None:
            raise api_error(404, "not_found", "unknown check")
        return check_trends(conn, rt.clock, check_id, days)


@router.get("/risks")
def risks(request: Request, _: Admin) -> dict[str, Any]:
    """Every current forecast, warnings first."""
    rt = runtime(request)
    with rt.db.connect() as conn:
        names = {h.id: h.name for h in HostRepository(conn, rt.clock).list_hosts()}
        rows = TrendRepository(conn, rt.clock).risks()
    rows.sort(key=lambda r: (LEVEL_ORDER.get(r.level, 3), r.eta_crit_days or 1e9, names.get(r.host_id, ""), r.metric))
    return {"risks": [risk_view(r, names.get(r.host_id)) for r in rows]}


class InvestigateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    incident_id: str | None = Field(default=None, max_length=64)
    check_id: str | None = Field(default=None, max_length=64)
    host_id: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def one_subject(self) -> InvestigateIn:
        if sum(v is not None for v in (self.incident_id, self.check_id, self.host_id)) != 1:
            raise ValueError("give exactly one of incident_id, check_id, host_id")
        return self


@router.post("/investigations")
def run_investigation(request: Request, body: InvestigateIn, principal: Admin) -> dict[str, Any]:
    """Run a read-only investigation now (probes only toward allowlisted targets; at most 6 a minute per token)."""
    rt = runtime(request)
    if not rt.investigations.hit(principal.token_id):
        raise api_error(429, "too_many_requests", "too many investigations; wait a minute", {"Retry-After": "60"})
    kind, subject = next((k, v) for k, v in (("incident", body.incident_id), ("check", body.check_id),
                                             ("host", body.host_id)) if v is not None)  # fmt: skip
    try:
        record = investigate(rt.db, rt.clock, rt.settings, kind, subject, f"token:{principal.name}")
    except InvestigationError as e:
        raise api_error(404, "not_found", str(e)) from None
    return investigation_view(record)


@router.get("/investigations")
def investigations(
    request: Request,
    _: Admin,
    subject_kind: Annotated[str | None, Query(pattern="^(incident|check|host)$")] = None,
    subject_id: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict[str, Any]:
    rt = runtime(request)
    if (subject_kind is None) != (subject_id is None):
        raise api_error(422, "invalid", "give both subject_kind and subject_id, or neither")
    with rt.db.connect() as conn:
        rows = TrendRepository(conn, rt.clock).investigations(subject_kind, subject_id, limit)
    return {"investigations": [investigation_view(r) for r in rows]}


@router.get("/investigations/{investigation_id}")
def investigation(request: Request, investigation_id: int, _: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        record = TrendRepository(conn, rt.clock).investigation(investigation_id)
    if record is None:
        raise api_error(404, "not_found", "unknown investigation")
    return investigation_view(record)
