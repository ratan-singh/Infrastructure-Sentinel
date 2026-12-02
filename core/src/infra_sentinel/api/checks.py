"""Service checks: definitions, state, recent results and events, and their management: add (allowlist enforced),
run now, disable / enable, remove (admin scope)."""

from __future__ import annotations

import pathlib
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from infra_sentinel.api.deps import Principal, api_error, require_scope, runtime
from infra_sentinel.checks import CheckConfigError, ensure_allowed, normalize_params
from infra_sentinel.db.repositories.checks import CheckError, CheckRecord, CheckRepository, CheckResultRecord
from infra_sentinel.db.repositories.hosts import HostRepository
from infra_sentinel.monitor import execute_check
from infra_sentinel.security.secret_store import credential_file_problem, delete_secret, store_secret
from infra_sentinel.security.tokens import Scope

router = APIRouter(prefix="/api/v1/checks")
Admin = Annotated[Principal, Depends(require_scope(Scope.ADMIN))]


def _result(r: CheckResultRecord | None) -> dict[str, Any] | None:
    if r is None:
        return None
    return {
        "at": r.at,
        "outcome": r.outcome.value,
        "latency_ms": r.latency_ms,
        "observed": r.observed,
        "expected": r.expected,
        "error": r.error,
        "data": r.data,
    }


def check_summary(check: CheckRecord, latest: CheckResultRecord | None) -> dict[str, Any]:
    params = {k: v for k, v in check.params.items() if k != "credential_file"}  # never show where secrets live
    return {
        "id": check.id,
        "name": check.name,
        "kind": check.kind,
        "target": check.target,
        "params": params,
        "interval_s": check.interval_s,
        "timeout_s": check.timeout_s,
        "enabled": check.enabled,
        "host_id": check.host_id,
        "state": check.state.value,
        "state_since": check.state_since,
        "last_run_at": check.last_run_at,
        "latest": _result(latest),
    }


@router.get("")
def list_checks(request: Request, _: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = CheckRepository(conn, rt.clock)
        return {"checks": [check_summary(c, repo.latest(c.id)) for c in repo.list_checks()]}


@router.get("/{check_id}")
def check_detail(
    request: Request, check_id: str, _: Admin, limit: Annotated[int, Query(ge=1, le=1000)] = 120
) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = CheckRepository(conn, rt.clock)
        check = repo.get(check_id)
        if check is None:
            raise api_error(404, "not_found", "unknown check")
        results = repo.results(check.id, limit)
        events = repo.events(check.id, 30)
    return check_summary(check, results[-1] if results else None) | {
        "results": [_result(r) for r in results],
        "events": [
            {"at": e.at, "event": e.event, "from": e.from_state, "to": e.to_state, "detail": e.detail} for e in events
        ],
    }


# --- Management (S5) ------------------------------------------------------------------------------------------------


class CheckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    kind: Literal["http", "tcp", "dns", "ping", "jenkins"]
    target: str = Field(min_length=1, max_length=512)
    interval_s: int = 60
    timeout_s: int = 10
    host: str | None = Field(default=None, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)
    secret: str | None = Field(default=None, min_length=3, max_length=512, description="jenkins: user:api-token")


class CheckPatch(BaseModel):
    """Enable / disable, and / or link to the host the service runs on (`"host": null` unlinks)."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    host: str | None = Field(default=None, max_length=64)


def _by_id(repo: CheckRepository, check_id: str) -> CheckRecord:
    check = repo.get(check_id)
    if check is None:
        raise api_error(404, "not_found", "unknown check")
    return check


@router.post("")
def add_check(request: Request, body: CheckIn, principal: Admin) -> dict[str, Any]:
    """Add a check. The target must be on SENTINEL_CHECK_ALLOWLIST (checked here and before every run)."""
    rt = runtime(request)
    params = dict(body.params)
    if body.secret is not None and (body.kind != "jenkins" or "credential_file" in params or ":" not in body.secret):
        raise api_error(422, "invalid", "secret is a Jenkins user:api-token (instead of credential_file)")
    try:
        params = normalize_params(body.kind, params)
        ensure_allowed(body.kind, body.target, rt.settings.allowlist)
    except CheckConfigError as e:
        raise api_error(422, "invalid", str(e)) from None
    if "credential_file" in params:
        problem = credential_file_problem(pathlib.Path(params["credential_file"]))
        if problem:
            raise api_error(422, "invalid", problem)
    stored = None
    if body.secret is not None:
        stored = store_secret(rt.settings.data_path, "check", body.secret)
        params["credential_file"] = str(stored)
    try:
        with rt.db.connect() as conn:
            host_id = None
            if body.host:
                host = HostRepository(conn, rt.clock).get_by_name(body.host)
                if host is None:
                    raise api_error(422, "invalid", f"unknown host {body.host!r}")
                host_id = host.id
            check = CheckRepository(conn, rt.clock).create(
                name=body.name, kind=body.kind, target=body.target, params=params, interval_s=body.interval_s,
                timeout_s=body.timeout_s, host_id=host_id, actor=f"token:{principal.name}",
            )  # fmt: skip
    except CheckError as e:
        delete_secret(rt.settings.data_path, str(stored) if stored else None)
        raise api_error(409 if "already exists" in str(e) else 422, "invalid", str(e)) from None
    except Exception:
        delete_secret(rt.settings.data_path, str(stored) if stored else None)
        raise
    return check_summary(check, None)


@router.patch("/{check_id}")
def update_check(request: Request, check_id: str, body: CheckPatch, principal: Admin) -> dict[str, Any]:
    rt = runtime(request)
    if not body.model_fields_set & {"enabled", "host"} or ("enabled" in body.model_fields_set and body.enabled is None):
        raise api_error(422, "invalid", "give enabled (true / false) and / or host (a host name, or null)")
    actor = f"token:{principal.name}"
    with rt.db.connect() as conn:
        repo = CheckRepository(conn, rt.clock)
        check = _by_id(repo, check_id)
        if "host" in body.model_fields_set:
            host = HostRepository(conn, rt.clock).get_by_name(body.host) if body.host else None
            if body.host and host is None:
                raise api_error(422, "invalid", f"no host named {body.host!r}")
            check = repo.set_host(check.name, host.id if host else None, actor)
        if body.enabled is not None:
            check = repo.set_enabled(check.name, body.enabled, actor)
        return check_summary(check, repo.latest(check.id))


@router.post("/{check_id}/run")
def run_check(request: Request, check_id: str, _: Admin) -> dict[str, Any]:
    """Run a check now and record the result (the target is re-checked against the allowlist)."""
    rt = runtime(request)
    with rt.db.connect() as conn:
        check = _by_id(CheckRepository(conn, rt.clock), check_id)
    outcome = execute_check(check, rt.settings.allowlist)
    with rt.db.connect() as conn:
        repo = CheckRepository(conn, rt.clock)
        repo.record(check, outcome, rt.clock.now())
        return check_summary(_by_id(repo, check_id), repo.latest(check.id))


@router.delete("/{check_id}")
def remove_check(request: Request, check_id: str, principal: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = CheckRepository(conn, rt.clock)
        check = repo.remove(_by_id(repo, check_id).name, f"token:{principal.name}")
    delete_secret(rt.settings.data_path, check.params.get("credential_file"))
    return {"removed": check.name}
