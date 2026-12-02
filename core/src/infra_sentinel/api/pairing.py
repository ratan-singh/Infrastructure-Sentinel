"""Pairing a board with a one-time code (ADR-0023).

POST /api/v1/device/pair-codes              admin: a code for a named board, shown once as XXXX-XXXX
GET  /api/v1/device/pair-codes              admin: the unused codes (never the codes themselves)
POST /api/v1/device/pair-codes/{id}/cancel  admin: cancel an unused code
POST /api/v1/device/pair                    the board, WITHOUT a token: exchange a code for a device token

Pairing is the only unauthenticated endpoint that creates a credential. It is safe because codes are short-lived,
single-use, stored hashed and created only by an admin, and because attempts are limited: 5 per client address per
minute, and every failure counts towards the 20-failures-per-minute authentication lockout. Every failure is the
same 401, so a caller cannot tell an unknown code from an expired, used or cancelled one; the reason is logged by code
id, never by code. Neither the code nor the token is ever logged or audited.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from infra_sentinel.api.admin import actor
from infra_sentinel.api.deps import Principal, _client, api_error, require_scope, runtime
from infra_sentinel.api.device import AsciiJSONResponse
from infra_sentinel.db.repositories.pairing import (
    DEFAULT_TTL_MIN,
    MAX_TTL_MIN,
    MAX_UNUSED,
    MIN_TTL_MIN,
    PairCodeNotFound,
    PairCodeRecord,
    PairingConflict,
    PairingError,
    PairingRepository,
    Rejected,
)
from infra_sentinel.security.pairing import board_server_url, format_code
from infra_sentinel.security.tokens import Scope

log = logging.getLogger("infra_sentinel.auth")

router = APIRouter(prefix="/api/v1/device")
Admin = Annotated[Principal, Depends(require_scope(Scope.ADMIN))]

PAIR_REFUSED = "unknown, expired or already used pairing code"


class PairCodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    ttl_min: int = Field(default=DEFAULT_TTL_MIN, ge=MIN_TTL_MIN, le=MAX_TTL_MIN)


class PairIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(max_length=64)


def code_view(request: Request, record: PairCodeRecord) -> dict[str, Any]:
    now = runtime(request).clock.now()
    return {
        "id": record.id, "name": record.name, "created_at": record.created_at, "created_by": record.created_by,
        "expires_at": record.expires_at, "expires_in_s": record.expires_in_s(now), "state": record.state(now),
        "used_at": record.used_at, "token_id": record.token_id, "cancelled_at": record.cancelled_at,
        "cancelled_by": record.cancelled_by,
    }  # fmt: skip


# --- Admin: create, list, cancel ------------------------------------------------------------------------------------


@router.post("/pair-codes")
def create_pair_code(request: Request, body: PairCodeIn, principal: Admin) -> dict[str, Any]:
    """A pairing code for a named board. The code is in this response only; Sentinel stores its hash."""
    rt = runtime(request)
    with rt.db.connect() as conn:
        try:
            record, code = PairingRepository(conn, rt.clock).create(body.name, actor(principal), body.ttl_min)
        except PairingConflict as e:
            raise api_error(409, "conflict", str(e)) from None
        except PairingError as e:
            raise api_error(422, "invalid", str(e)) from None
    server = board_server_url([request.url.hostname, rt.settings.host], rt.settings.port)
    return {"code": format_code(code), "record": code_view(request, record), "server": server}


@router.get("/pair-codes")
def list_pair_codes(request: Request, _: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        codes = PairingRepository(conn, rt.clock).list_unused()
    return {"codes": [code_view(request, c) for c in codes], "max_unused": MAX_UNUSED}


@router.post("/pair-codes/{code_id}/cancel")
def cancel_pair_code(request: Request, code_id: str, principal: Admin) -> dict[str, Any]:
    rt = runtime(request)
    with rt.db.connect() as conn:
        try:
            record = PairingRepository(conn, rt.clock).cancel(code_id, actor(principal))
        except PairCodeNotFound:
            raise api_error(404, "not_found", "unknown pairing code") from None
        except PairingError as e:
            raise api_error(409, "conflict", str(e)) from None
    return code_view(request, record)


# --- The board: exchange a code for a device token (no token) ------------------------------------------------------


@router.post("/pair", response_class=AsciiJSONResponse)
def pair(request: Request, body: PairIn) -> AsciiJSONResponse:
    rt = runtime(request)
    client = _client(request)
    if rt.auth_failures.exceeded(client):
        log.warning("pairing throttled", extra={"client": client, "reason": "auth lockout"})
        raise api_error(
            429, "too_many_requests", "too many failed authentication attempts; try again later", {"Retry-After": "60"}
        )
    if not rt.pair_attempts.hit(client):
        log.warning("pairing throttled", extra={"client": client, "reason": "attempt limit"})
        raise api_error(429, "too_many_requests", "too many pairing attempts; wait a minute", {"Retry-After": "60"})
    try:
        with rt.db.connect() as conn:
            outcome = PairingRepository(conn, rt.clock).redeem(body.code, client)
    except sqlite3.Error as e:
        log.error("pairing unavailable: database unreadable", extra={"error": type(e).__name__})
        raise api_error(503, "auth_unavailable", "pairing is temporarily unavailable") from None
    if isinstance(outcome, Rejected):
        log.warning("pairing rejected", extra={"reason": outcome.reason, "code_id": outcome.code_id, "client": client})
        rt.auth_failures.hit(client)
        raise api_error(401, "unauthorized", PAIR_REFUSED)
    log.info(
        "board paired",
        extra={"code_id": outcome.code.id, "token_id": outcome.token.id, "board": outcome.token.name, "client": client},
    )
    return AsciiJSONResponse(
        {"token": outcome.secret, "token_id": outcome.token.id, "name": outcome.token.name},
        headers={"Cache-Control": "no-store"},
    )
