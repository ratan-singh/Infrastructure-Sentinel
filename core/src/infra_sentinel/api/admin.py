"""Administration (admin scope; S5, ADR-0013): who am I, API tokens, settings, storage, audit trail, backups.

Everything an operator needs to configure and debug Sentinel from the dashboard, without a shell. Settings are read
only here (they live in the settings file and need a restart); the allowlist stays a file setting on purpose.
"""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from infra_sentinel import __version__
from infra_sentinel.api.deps import Principal, api_error, require_scope, runtime
from infra_sentinel.clock import isoformat_z
from infra_sentinel.db.backups import BackupError, list_backups, prune_backups, restore_database
from infra_sentinel.db.migrate import backup_database
from infra_sentinel.db.repositories.audit import AuditRepository
from infra_sentinel.db.repositories.tokens import TokenError, TokenRecord, TokenRepository
from infra_sentinel.security.tokens import Scope

router = APIRouter(prefix="/api/v1")
Admin = Annotated[Principal, Depends(require_scope(Scope.ADMIN))]

# Tables reported on the storage page (row counts), in a fixed order.
STORAGE_TABLES = (
    "hosts", "metric_samples", "host_events", "checks", "check_results", "check_events", "incidents",
    "incident_events", "notification_channels", "notifications", "readiness_profiles", "readiness_runs",
    "readiness_results", "api_tokens", "pair_codes", "audit_events", "ai_explanations",
)  # fmt: skip


def actor(principal: Principal) -> str:
    return f"token:{principal.name}"


class TokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    scope: Literal["admin", "device"]


class RestoreIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: str = Field(description="the backup name again, to confirm")


def token_view(t: TokenRecord, current: str) -> dict[str, Any]:
    return {
        "id": t.id, "name": t.name, "scope": t.scope.value, "host_id": t.host_id, "created_at": t.created_at,
        "created_by": t.created_by, "last_used_at": t.last_used_at, "revoked_at": t.revoked_at,
        "revoked_by": t.revoked_by, "active": t.active, "current": t.id == current,
    }  # fmt: skip


@router.get("/auth/whoami")
def whoami(principal: Admin) -> dict[str, Any]:
    return {"token_id": principal.token_id, "name": principal.name, "scope": principal.scope.value}


# --- API tokens -----------------------------------------------------------------------------------------------------


@router.get("/tokens")
def list_tokens(request: Request, principal: Admin, include_revoked: bool = False) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        tokens = TokenRepository(conn, rt.clock).list_tokens(include_revoked)
    return {"tokens": [token_view(t, principal.token_id) for t in tokens]}


@router.post("/tokens")
def create_token(request: Request, body: TokenIn, principal: Admin) -> dict[str, Any]:
    """Create an admin or device token. The token is in this response only; Sentinel stores its hash."""
    rt = runtime(request)
    with rt.db.connect() as conn:
        try:
            record, token = TokenRepository(conn, rt.clock).create(body.name, Scope(body.scope), actor(principal))
        except TokenError as e:
            raise api_error(422, "invalid", str(e)) from None
    return {"token": token, "record": token_view(record, principal.token_id)}


@router.post("/tokens/{token_id}/revoke")
def revoke_token(request: Request, token_id: str, principal: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = TokenRepository(conn, rt.clock)
        existing = repo.get(token_id)
        if existing is None:
            raise api_error(404, "not_found", "unknown token")
        if existing.scope is Scope.AGENT:
            raise api_error(409, "conflict", "agent tokens are managed with their host (rotate or remove the host)")
        try:
            record = repo.revoke(token_id, actor(principal))
        except TokenError as e:
            raise api_error(409, "conflict", str(e)) from None
    return token_view(record, principal.token_id) | {"signed_out": token_id == principal.token_id}


# --- Settings, storage, audit ---------------------------------------------------------------------------------------


@router.get("/admin/settings")
def settings_view(request: Request, _: Admin) -> dict[str, Any]:
    rt = runtime(request)
    s = rt.settings
    return {
        "version": __version__,
        "settings": s.public_view(),
        "allowlist": s.allowlist.describe(),
        "note": "Settings come from the settings file and SENTINEL_* variables; change them there and restart.",
    }


@router.get("/admin/storage")
def storage(request: Request, _: Admin) -> dict[str, Any]:
    rt = runtime(request)
    s = rt.settings
    files = {}
    for path in s.data_path.glob("sentinel.sqlite3*"):
        try:  # SQLite removes its -wal / -shm files when the last connection closes, possibly right now
            files[path.name] = path.stat().st_size
        except FileNotFoundError:
            continue
    counts: dict[str, int] = {}
    with rt.db.connect() as conn:
        for table in STORAGE_TABLES:
            try:
                counts[table] = int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])  # noqa: S608
            except sqlite3.OperationalError:
                counts[table] = -1
    status = rt.scheduler.status if rt.scheduler else None
    backups = list_backups(s.backups_dir)
    return {
        "database_bytes": sum(files.values()),
        "files": files,
        "rows": counts,
        "retention": {
            "metrics_days": s.metrics_retention_days,
            "events_days": s.events_retention_days,
            "backup_keep": s.backup_keep,
            "last_run_at": isoformat_z(status.last_retention_at) if status and status.last_retention_at else None,
        },
        "backups": {"count": len(backups), "bytes": sum(b.size_bytes for b in backups)},
    }


@router.get("/admin/audit")
def audit(request: Request, _: Admin, limit: Annotated[int, Query(ge=1, le=1000)] = 200,
          ref: str | None = None) -> dict[str, Any]:  # fmt: skip
    rt = runtime(request)
    with rt.db.connect() as conn:
        events = AuditRepository(conn, rt.clock).list_events(ref=ref, limit=limit)
    return {"events": [{"at": e.at, "actor": e.actor, "event": e.event, "ref": e.ref, "data": e.data} for e in events]}


# --- Backups --------------------------------------------------------------------------------------------------------


@router.get("/admin/backups")
def backups(request: Request, _: Admin) -> dict[str, Any]:
    s = runtime(request).settings
    return {
        "keep": s.backup_keep,
        "backups": [{"name": b.name, "created_at": b.created_at, "label": b.label, "size_bytes": b.size_bytes}
                    for b in list_backups(s.backups_dir)],
    }  # fmt: skip


@router.post("/admin/backups")
def create_backup(request: Request, principal: Admin) -> dict[str, Any]:
    rt = runtime(request)
    path = backup_database(rt.db, rt.settings.backups_dir, rt.clock, "manual")
    pruned = prune_backups(rt.settings.backups_dir, rt.settings.backup_keep)
    with rt.db.connect() as conn:
        AuditRepository(conn, rt.clock).record(actor(principal), "database.backup", path.name, {"pruned": pruned})
    return {"name": path.name, "size_bytes": path.stat().st_size, "pruned": pruned}


@router.post("/admin/backups/{name}/restore")
def restore(request: Request, name: str, body: RestoreIn, principal: Admin) -> dict[str, Any]:
    """Replace the database with a backup (the current one is backed up first). Tokens are restored too: a token
    created after the backup, possibly the caller's, stops working."""
    if body.confirm != name:
        raise api_error(422, "confirmation_required", "send the backup name again in `confirm`")
    rt = runtime(request)
    try:
        result = restore_database(rt.db, rt.settings.backups_dir, name, rt.clock, actor(principal))
    except BackupError as e:
        raise api_error(409, "restore_refused", str(e)) from None
    return {
        "restored": result.restored,
        "schema_version": result.schema_version,
        "safety_backup": result.safety_backup,
        "migrated": list(result.migration.applied),
    }
