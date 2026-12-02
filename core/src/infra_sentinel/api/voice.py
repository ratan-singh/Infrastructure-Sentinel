"""The board's spoken alerts (ADR-0021; `device` scope, except the clips).

GET  /api/v1/device/voice              what to say now: up to 3 announcements (chime, text, optional clip)
POST /api/v1/device/voice/played       the board played them (or could not): they are SENT (or retried)
POST /api/v1/device/voice/test         queue a test announcement (the board's "Test" button)
GET  /api/v1/device/voice/clips/<name> the MP3 itself, without a token: the board's audio player cannot send one.
                                       The 22-character random name is the credential; a clip lives 15 minutes.
"""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from infra_sentinel.api.deps import Principal, Runtime, _client, api_error, require_scope, runtime
from infra_sentinel.api.device import DEVICE_SCHEMA_VERSION, AsciiJSONResponse
from infra_sentinel.notify.board import BoardVoice
from infra_sentinel.security.tokens import Scope

router = APIRouter(prefix="/api/v1/device")
Device = Annotated[Principal, Depends(require_scope(Scope.DEVICE))]
CLIP_NAME_RE = re.compile(r"([A-Za-z0-9_-]{22})\.mp3")


class PlayedIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[Annotated[int, Field(ge=1)]] = Field(min_length=1, max_length=10)
    ok: bool
    error: str | None = Field(default=None, max_length=120, pattern=r"^[ -~]*$")


def _voice(rt: Runtime) -> BoardVoice:
    if rt.voice is None:  # create_app always sets it
        raise api_error(503, "unavailable", "voice alerts are not available")
    return rt.voice


@router.get("/voice", response_class=AsciiJSONResponse)
def voice(request: Request, _: Device) -> AsciiJSONResponse:
    """What the board should say now. Asking marks the board as listening (shown on the dashboard)."""
    rt = runtime(request)
    desk = _voice(rt)
    with rt.db.connect() as conn:
        body = desk.collect(conn)
    return AsciiJSONResponse({"v": DEVICE_SCHEMA_VERSION} | body)


@router.post("/voice/played", response_class=AsciiJSONResponse)
def voice_played(request: Request, body: PlayedIn, principal: Device) -> AsciiJSONResponse:
    rt = runtime(request)
    if not rt.voice_reports.hit(principal.token_id):
        raise api_error(429, "too_many_requests", "too many reports from this device; wait a minute")
    desk = _voice(rt)
    with rt.db.connect() as conn:
        recorded = desk.report(conn, body.ids, body.ok, body.error)
    return AsciiJSONResponse({"v": DEVICE_SCHEMA_VERSION, "recorded": recorded})


@router.post("/voice/test", response_class=AsciiJSONResponse)
def voice_test(request: Request, principal: Device) -> AsciiJSONResponse:
    """Queue a test announcement; the board says it the next time it asks (at once, from its Test button)."""
    rt = runtime(request)
    if not rt.device_actions.hit(principal.token_id):
        raise api_error(429, "too_many_requests", "too many actions from this device; wait a minute")
    desk = _voice(rt)
    with rt.db.connect() as conn:
        queued = desk.queue_test(conn)
    if not queued:
        raise api_error(409, "conflict", "no board voice channel is enabled on Sentinel")
    return AsciiJSONResponse({"v": DEVICE_SCHEMA_VERSION, "queued": queued})


@router.get("/voice/clips/{name}", include_in_schema=False)
def voice_clip(request: Request, name: str) -> FileResponse:
    rt = runtime(request)
    client = _client(request)
    if rt.auth_failures.exceeded(client):
        raise api_error(429, "too_many_requests", "too many failed attempts; try again later", {"Retry-After": "60"})
    match = CLIP_NAME_RE.fullmatch(name)
    path = _voice(rt).clip_file(match.group(1)) if match else None
    if path is None:
        rt.auth_failures.hit(client)  # guessing names counts as failed authentication
        raise api_error(404, "not_found", "no such clip")
    return FileResponse(path, media_type="audio/mpeg", headers={"Cache-Control": "no-store"})
