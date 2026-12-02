"""Incidents and notifications (admin scope): read and acknowledge incidents; read delivery history; add, test,
disable / enable and remove notification channels."""

from __future__ import annotations

import datetime as dt
import pathlib
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from infra_sentinel.api.deps import Principal, api_error, require_scope, runtime
from infra_sentinel.db.repositories.incidents import ACK_NOTE_MAX, IncidentError, IncidentRecord, IncidentRepository
from infra_sentinel.db.repositories.notifications import (
    ChannelError,
    ChannelRecord,
    NotificationRecord,
    NotificationRepository,
)
from infra_sentinel.domain.states import Severity
from infra_sentinel.insights import insight, views
from infra_sentinel.notifier import Notifier, notify_policy
from infra_sentinel.notify import PULL_KINDS, TELEGRAM_TOKEN_RE, ChannelConfigError, normalize_channel
from infra_sentinel.notify.board import BoardVoice
from infra_sentinel.security.secret_store import credential_file_problem, delete_secret, store_secret
from infra_sentinel.security.tokens import Scope

router = APIRouter(prefix="/api/v1")
Admin = Annotated[Principal, Depends(require_scope(Scope.ADMIN))]


class AckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str | None = Field(default=None, max_length=ACK_NOTE_MAX)


def incident_summary(i: IncidentRecord, now: dt.datetime) -> dict[str, Any]:
    end = dt.datetime.fromisoformat(i.resolved_at) if i.resolved_at else now
    return {
        "id": i.id, "status": i.status, "severity": i.severity.value, "title": i.title, "summary": i.summary,
        "resource": {"kind": i.resource_kind, "id": i.resource_id, "name": i.resource_name},
        "current_state": i.current_state.value, "started_at": i.started_at, "opened_at": i.opened_at,
        "last_observed_at": i.last_observed_at, "resolved_at": i.resolved_at, "resolution": i.resolution,
        "duration_s": max(0, int((end - dt.datetime.fromisoformat(i.started_at)).total_seconds())),
        "acknowledged": i.acknowledged_at is not None, "acknowledged_at": i.acknowledged_at,
        "acknowledged_by": i.acknowledged_by, "ack_note": i.ack_note, "reopen_count": i.reopen_count,
    }  # fmt: skip


def notification_view(n: NotificationRecord, channels: dict[str, str]) -> dict[str, Any]:
    return {
        "id": n.id, "channel": channels.get(n.channel_id, n.channel_id), "incident_id": n.incident_id,
        "event": n.event, "severity": n.severity, "status": n.status, "created_at": n.created_at,
        "not_before": n.not_before, "attempts": n.attempts, "last_attempt_at": n.last_attempt_at,
        "sent_at": n.sent_at, "error": n.error, "reason": n.reason, "message": n.message,
    }  # fmt: skip


def channel_view(c: ChannelRecord, voice: BoardVoice | None = None) -> dict[str, Any]:
    target = c.params.get("url") or c.params.get("chat_id")  # never the credential file location
    out = {
        "id": c.id, "name": c.name, "kind": c.kind, "target": target, "min_severity": c.min_severity.value,
        "enabled": c.enabled, "failing": c.failing, "last_success_at": c.last_success_at,
        "last_failure_at": c.last_failure_at, "last_error": c.last_error,
    }  # fmt: skip
    if c.kind == "board":
        out["target"] = "the Mosaico board's speaker"
        out["speech"] = c.params.get("speech", True)
        if voice is not None:
            out["board"] = voice.status(c)
    return out


@router.get("/incidents")
def list_incidents(
    request: Request,
    _: Admin,
    status: Literal["active", "resolved", "all"] = "all",
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict[str, Any]:
    rt = runtime(request)
    now = rt.clock.now()
    with rt.db.connect() as conn:
        incidents = IncidentRepository(conn, rt.clock).list_incidents(status, limit)
    return {"incidents": [incident_summary(i, now) for i in incidents]}


@router.get("/incidents/{incident_id}")
def incident_detail(request: Request, incident_id: str, _: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = IncidentRepository(conn, rt.clock)
        incident = repo.get(incident_id)
        if incident is None:
            raise api_error(404, "not_found", "unknown incident")
        events = repo.events(incident.id)
        notes = NotificationRepository(conn, rt.clock)
        names = {c.id: c.name for c in notes.channels()}
        history = notes.history(100, incident_id=incident.id)
        extras = views(insight(conn, rt.clock, incident))  # S8: cause, related, fixes, investigations
    return (
        incident_summary(incident, rt.clock.now())
        | extras
        | {
            "evidence": incident.evidence,
            "events": [{"seq": e.seq, "at": e.at, "event": e.event, "detail": e.detail} for e in events],
            "notifications": [notification_view(n, names) for n in history],
        }
    )


@router.post("/incidents/{incident_id}/ack")
def acknowledge(request: Request, incident_id: str, body: AckIn, principal: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = IncidentRepository(conn, rt.clock)
        if repo.get(incident_id) is None:
            raise api_error(404, "not_found", "unknown incident")
        try:
            incident, changed = repo.acknowledge(incident_id, f"token:{principal.name}", body.note)
        except IncidentError as e:
            raise api_error(409, "conflict", str(e)) from None
    return incident_summary(incident, rt.clock.now()) | {"changed": changed}


@router.get("/notifications")
def notifications(request: Request, _: Admin, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        notes = NotificationRepository(conn, rt.clock)
        channels = notes.channels()
        history = notes.history(limit)
    names = {c.id: c.name for c in channels}
    return {
        "channels": [channel_view(c, rt.voice) for c in channels],
        "notifications": [notification_view(n, names) for n in history],
    }


# --- Channel management (S5) ----------------------------------------------------------------------------------------


class ChannelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    kind: Literal["webhook", "telegram", "board"]
    url: str | None = Field(default=None, max_length=1000)
    chat_id: str | None = Field(default=None, max_length=70)
    secret: str | None = Field(default=None, min_length=1, max_length=512, description="bot token or bearer token")
    credential_file: str | None = Field(default=None, max_length=1000)
    min_severity: Literal["WARNING", "CRITICAL"] = "WARNING"
    speech: bool | None = Field(default=None, description="board: a spoken sentence after the chime (default true)")


class EnabledIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


def _channel(repo: NotificationRepository, channel_id: str) -> ChannelRecord:
    channel = repo.channel(channel_id)
    if channel is None:
        raise api_error(404, "not_found", "unknown channel")
    return channel


@router.post("/notifications/channels")
def add_channel(request: Request, body: ChannelIn, principal: Admin) -> dict[str, Any]:
    """Add a webhook, Telegram or board channel. A `secret` (Telegram bot token, webhook bearer token) is written to a
    mode-600 file in Sentinel's data directory and never returned; or name an existing `credential_file`. A board
    channel (spoken alerts, ADR-0021) has no address or secret: the board collects its announcements."""
    rt = runtime(request)
    if body.kind == "board":
        if body.url or body.chat_id or body.secret or body.credential_file:
            raise api_error(422, "invalid", "a board channel takes no url, chat id or secret")
        board_params = {"speech": body.speech} if body.speech is not None else {}
        try:
            with rt.db.connect() as conn:
                channel = NotificationRepository(conn, rt.clock).add_channel(
                    body.name,
                    "board",
                    normalize_channel("board", board_params),
                    Severity(body.min_severity),
                    f"token:{principal.name}",
                )
        except ChannelError as e:
            raise api_error(409 if "already exists" in str(e) else 422, "invalid", str(e)) from None
        return channel_view(channel, rt.voice)
    if body.speech is not None:
        raise api_error(422, "invalid", "speech applies to board channels only")
    if body.secret and body.credential_file:
        raise api_error(422, "invalid", "give either secret or credential_file, not both")
    if body.secret and body.kind == "telegram" and not TELEGRAM_TOKEN_RE.fullmatch(body.secret.strip()):
        raise api_error(422, "invalid", "that is not a Telegram bot token (digits:secret, from @BotFather)")
    raw = {"url": body.url, "chat_id": body.chat_id, "credential_file": body.credential_file or None}
    if body.secret:
        raw["credential_file"] = "/pending"  # validated shape only; replaced by the stored file below
    try:
        params = normalize_channel(body.kind, {k: v for k, v in raw.items() if v is not None})
    except ChannelConfigError as e:
        raise api_error(422, "invalid", str(e)) from None
    if body.credential_file:
        problem = credential_file_problem(pathlib.Path(body.credential_file), need_colon=body.kind == "telegram")
        if problem:
            raise api_error(422, "invalid", problem)
    stored = store_secret(rt.settings.data_path, "channel", body.secret) if body.secret else None
    if stored:
        params["credential_file"] = str(stored)
    try:
        with rt.db.connect() as conn:
            channel = NotificationRepository(conn, rt.clock).add_channel(
                body.name, body.kind, params, Severity(body.min_severity), f"token:{principal.name}"
            )
    except ChannelError as e:
        delete_secret(rt.settings.data_path, str(stored) if stored else None)
        raise api_error(409 if "already exists" in str(e) else 422, "invalid", str(e)) from None
    except Exception:
        delete_secret(rt.settings.data_path, str(stored) if stored else None)
        raise
    return channel_view(channel, rt.voice)


@router.patch("/notifications/channels/{channel_id}")
def set_channel_enabled(request: Request, channel_id: str, body: EnabledIn, principal: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = NotificationRepository(conn, rt.clock)
        name = _channel(repo, channel_id).name
        return channel_view(repo.set_channel_enabled(name, body.enabled, f"token:{principal.name}"), rt.voice)


@router.post("/notifications/channels/{channel_id}/test")
def test_channel(request: Request, channel_id: str, _: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        notes = NotificationRepository(conn, rt.clock)
        channel = _channel(notes, channel_id)
        if channel.kind in PULL_KINDS:  # the board collects it on its next poll (ADR-0021)
            if not channel.enabled:
                raise api_error(409, "conflict", "the channel is paused; resume it first")
            notes.enqueue_test(channel.id, rt.clock.now())
            return {"delivered": False, "queued": True, "error": None}
    notifier = Notifier(rt.db, rt.clock, notify_policy(rt.settings))
    try:
        error = notifier.send_test(channel)
    finally:
        notifier.shutdown(wait_s=0)
    return {"delivered": error is None, "error": error}


@router.delete("/notifications/channels/{channel_id}")
def remove_channel(request: Request, channel_id: str, principal: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        repo = NotificationRepository(conn, rt.clock)
        channel = repo.remove_channel(_channel(repo, channel_id).name, f"token:{principal.name}")
    delete_secret(rt.settings.data_path, channel.params.get("credential_file"))
    return {"removed": channel.name}
