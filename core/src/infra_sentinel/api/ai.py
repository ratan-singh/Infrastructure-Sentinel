"""AI diagnostics endpoints (S7, ADR-0015; admin scope). Advisory only: these explain, they never change anything
but the stored explanations. Off unless SENTINEL_AI_ENABLED; at most 10 requests per minute per token."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from infra_sentinel.ai import AIDisabled, AIError, AILimit, explain
from infra_sentinel.api.deps import Principal, api_error, require_scope, runtime
from infra_sentinel.db.repositories.ai import AIRepository, incident_basis, readiness_basis
from infra_sentinel.db.repositories.incidents import IncidentRepository
from infra_sentinel.db.repositories.readiness import ReadinessRepository
from infra_sentinel.security.tokens import Scope

router = APIRouter(prefix="/api/v1/ai")
Admin = Annotated[Principal, Depends(require_scope(Scope.ADMIN))]


class ExplainIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    refresh: bool = False


class AskIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=3, max_length=explain.QUESTION_MAX)


def _guard(request: Request, principal: Principal) -> None:
    rt = runtime(request)
    if not rt.settings.ai_enabled:
        raise api_error(409, "ai_disabled", "AI diagnostics are off (SENTINEL_AI_ENABLED)")
    if not rt.ai_requests.hit(principal.token_id):
        raise api_error(429, "too_many_requests", "too many AI requests; wait a minute", {"Retry-After": "60"})


def _failure(e: Exception) -> Exception:
    if isinstance(e, explain.NotFound):
        return api_error(404, "not_found", str(e))
    if isinstance(e, AIDisabled):
        return api_error(409, "ai_disabled", str(e))
    if isinstance(e, AILimit):
        return api_error(429, "ai_limit", str(e))
    return api_error(503, "ai_unavailable", f"AI unavailable: {e}")


@router.get("/status")
def ai_status(request: Request, _: Admin) -> dict[str, Any]:
    rt = runtime(request)
    return explain.status(rt.settings, rt.db, rt.clock)


@router.post("/incidents/{incident_id}/explain")
def explain_incident(request: Request, incident_id: str, body: ExplainIn, principal: Admin) -> dict[str, Any]:
    _guard(request, principal)
    rt = runtime(request)
    try:
        record, reused = explain.explain_incident(
            rt.settings, rt.db, rt.clock, incident_id, f"token:{principal.name}", body.refresh
        )
    except (explain.NotFound, AIError) as e:
        raise _failure(e) from None
    return explain.view(record, record.basis) | {"reused": reused}


@router.get("/incidents/{incident_id}")
def incident_explanation(request: Request, incident_id: str, _: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = IncidentRepository(conn, rt.clock)
        incident = repo.get(incident_id)
        if incident is None:
            raise api_error(404, "not_found", "unknown incident")
        record = AIRepository(conn, rt.clock).latest("incident", incident.id)
        current = incident_basis(repo, incident)
    return {"enabled": rt.settings.ai_enabled, "explanation": explain.view(record, current) if record else None}


@router.post("/readiness/{name}/explain")
def explain_readiness(request: Request, name: str, body: ExplainIn, principal: Admin) -> dict[str, Any]:
    _guard(request, principal)
    rt = runtime(request)
    try:
        record, reused = explain.explain_readiness(
            rt.settings, rt.db, rt.clock, name, f"token:{principal.name}", body.refresh
        )
    except (explain.NotFound, AIError) as e:
        raise _failure(e) from None
    return explain.view(record, record.basis) | {"reused": reused}


@router.get("/readiness/{name}")
def readiness_explanation(request: Request, name: str, _: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = ReadinessRepository(conn, rt.clock)
        profile = repo.profile_by_name(name)
        if profile is None:
            raise api_error(404, "not_found", "unknown readiness profile")
        record = AIRepository(conn, rt.clock).latest("readiness", profile.name)
        current = readiness_basis(repo, profile)
    return {"enabled": rt.settings.ai_enabled, "explanation": explain.view(record, current) if record else None}


@router.post("/ask")
def ask(request: Request, body: AskIn, principal: Admin) -> dict[str, Any]:
    _guard(request, principal)
    rt = runtime(request)
    try:
        record = explain.ask(rt.settings, rt.db, rt.clock, body.question, f"token:{principal.name}")
    except AIError as e:
        raise _failure(e) from None
    return explain.view(record)


@router.get("/history")
def history(request: Request, _: Admin, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        records = AIRepository(conn, rt.clock).history(limit)
    return {
        "items": [
            {
                "id": r.id,
                "kind": r.kind,
                "subject": r.subject,
                "created_at": r.created_at,
                "actor": r.actor,
                "model": r.model,
                "status": r.status,
                "error": r.error,
                "duration_ms": r.duration_ms,
                "tokens": r.tokens,
                "summary": r.output.get("summary"),
            }
            for r in records
        ]
    }


@router.get("/explanations/{explanation_id}")
def explanation(request: Request, explanation_id: int, _: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        record = AIRepository(conn, rt.clock).get(explanation_id)
    if record is None:
        raise api_error(404, "not_found", "unknown explanation")
    return explain.view(record)
