"""Readiness profiles and runs (admin scope): read, create or replace a profile, run one, read a run."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, Request
from pydantic import BaseModel, ConfigDict

from infra_sentinel.api.deps import Principal, api_error, require_scope, runtime
from infra_sentinel.db.repositories.readiness import ReadinessError, ReadinessRepository, ResultRecord, RunRecord
from infra_sentinel.domain.readiness import changes
from infra_sentinel.readiness import ProfileError, parse_profile, run_profile, unresolved_references
from infra_sentinel.security.tokens import Scope

router = APIRouter(prefix="/api/v1/readiness")
Admin = Annotated[Principal, Depends(require_scope(Scope.ADMIN))]


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    refresh: bool = False


def run_summary(run: RunRecord) -> dict[str, Any]:
    return {
        "id": run.id,
        "verdict": run.verdict.value,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "trigger": run.trigger,
        "actor": run.actor,
        "refreshed": run.refreshed,
        "counts": run.counts,
        "definition_sha": run.definition_sha,
    }


def result_view(r: ResultRecord) -> dict[str, Any]:
    return {
        "name": r.name,
        "mandatory": r.mandatory,
        "state": r.state.value,
        "observed": r.observed,
        "expected": r.expected,
        "observed_at": r.observed_at,
        "rationale": r.rationale,
        "remediation": r.remediation,
        "source": r.source,
    }


def run_detail(repo: ReadinessRepository, run: RunRecord) -> dict[str, Any]:
    results = repo.results(run.id)
    previous = repo.previous_run(run)
    before = [(r.name, r.state.value) for r in repo.results(previous.id)] if previous else []
    diff = changes(before, [(r.name, r.state.value) for r in results]) if previous else []
    return run_summary(run) | {
        "results": [result_view(r) for r in results],
        "previous": run_summary(previous) if previous else None,
        "changes": diff,
    }


@router.get("/profiles")
def list_profiles(request: Request, _: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        profiles = ReadinessRepository(conn, rt.clock).profiles()
    return {
        "profiles": [
            {
                "id": p.id,
                "name": p.name,
                "title": p.title,
                "last_verdict": p.last_verdict.value if p.last_verdict else None,
                "last_evaluated_at": p.last_evaluated_at,
                "schedule_every_s": p.schedule_every_s,
                "requirements": len(p.definition.get("requirements", [])),
            }
            for p in profiles
        ]
    }


@router.get("/profiles/{name}")
def profile_detail(
    request: Request, name: str, _: Admin, history: Annotated[int, Query(ge=1, le=200)] = 20
) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = ReadinessRepository(conn, rt.clock)
        profile = repo.profile_by_name(name)
        if profile is None:
            raise api_error(404, "not_found", "unknown readiness profile")
        runs = repo.runs(profile.id, history)
        latest = run_detail(repo, runs[0]) if runs else None
        missing = unresolved_references(conn, rt.clock, profile.definition)
    return {
        "id": profile.id,
        "name": profile.name,
        "title": profile.title,
        "definition": profile.definition,
        "definition_sha": profile.definition_sha,
        "updated_at": profile.updated_at,
        "last_verdict": profile.last_verdict.value if profile.last_verdict else None,
        "last_evaluated_at": profile.last_evaluated_at,
        "unresolved": missing,
        "latest_run": latest,
        "history": [run_summary(r) for r in runs],
    }


@router.put("/profiles/{name}")
def save_profile(
    request: Request, name: str, principal: Admin, definition: Annotated[dict[str, Any], Body()]
) -> dict[str, Any]:
    """Create or replace a profile. The definition only references checks and hosts; it adds no targets."""
    try:
        parsed = parse_profile(definition)
    except ProfileError as e:
        raise api_error(422, "invalid_profile", "; ".join(e.problems)[:1000]) from None
    if parsed["name"] != name:
        raise api_error(422, "invalid_profile", "the name in the URL and in the definition differ")
    rt = runtime(request)
    with rt.db.connect() as conn:
        profile, created = ReadinessRepository(conn, rt.clock).save_profile(parsed, f"token:{principal.name}")
        missing = unresolved_references(conn, rt.clock, parsed)
    return {"name": profile.name, "created": created, "definition_sha": profile.definition_sha, "unresolved": missing}


@router.delete("/profiles/{name}")
def remove_profile(request: Request, name: str, principal: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        try:
            profile = ReadinessRepository(conn, rt.clock).remove_profile(name, f"token:{principal.name}")
        except ReadinessError:
            raise api_error(404, "not_found", "unknown readiness profile") from None
    return {"removed": profile.name}


@router.post("/profiles/{name}/run")
def run(request: Request, name: str, principal: Admin, body: RunIn | None = None) -> dict[str, Any]:
    rt = runtime(request)
    try:
        outcome = run_profile(
            rt.db, rt.clock, rt.settings, name, "api", f"token:{principal.name}", refresh=bool(body and body.refresh)
        )
    except ReadinessError:
        raise api_error(404, "not_found", "unknown readiness profile") from None
    with rt.db.connect() as conn:
        detail = run_detail(ReadinessRepository(conn, rt.clock), outcome.run)
    return detail | {"profile": name, "refreshed_checks": outcome.refreshed}


@router.get("/runs/{run_id}")
def run_by_id(request: Request, run_id: int, _: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = ReadinessRepository(conn, rt.clock)
        found = repo.run(run_id)
        if found is None:
            raise api_error(404, "not_found", "unknown run")
        profile = repo.profile(found.profile_id)
        return run_detail(repo, found) | {"profile": profile.name if profile else None}
