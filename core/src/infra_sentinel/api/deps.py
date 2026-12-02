"""Shared request dependencies: runtime state, errors and scoped bearer-token authentication.

Authentication fails closed: a missing, malformed, unknown or revoked token is 401 with one generic message (the
reason is logged server-side, never the token); a valid token of the wrong scope is 403; if the token store cannot
be read, the request is 503, never let through. A client that keeps failing authentication is answered 429 for a
while, before any database lookup.
"""

from __future__ import annotations

import collections
import datetime as dt
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated

from fastapi import Header, HTTPException, Request

from infra_sentinel.clock import Clock
from infra_sentinel.config import Settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.migrate import Migration
from infra_sentinel.db.repositories.tokens import TokenRepository
from infra_sentinel.security.tokens import Scope, scope_allows

if TYPE_CHECKING:
    from infra_sentinel.monitor import Scheduler
    from infra_sentinel.notify.board import BoardVoice

log = logging.getLogger("infra_sentinel.auth")


class RateLimiter:
    """At most `limit` events per key within `window_s` seconds (in memory, per process)."""

    def __init__(self, limit: int, window_s: float, now: Callable[[], float] = time.monotonic) -> None:
        self.limit, self.window_s, self._now = limit, window_s, now
        self._events: dict[str, collections.deque[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str) -> collections.deque[float]:
        events = self._events.setdefault(key, collections.deque())
        cutoff = self._now() - self.window_s
        while events and events[0] < cutoff:
            events.popleft()
        if not events:
            self._events.pop(key, None)
        return events

    def exceeded(self, key: str) -> bool:
        with self._lock:
            return len(self._recent(key)) >= self.limit

    def hit(self, key: str) -> bool:
        """Record an event; False if the key was already over its limit (the event is then not recorded)."""
        with self._lock:
            events = self._recent(key)
            if len(events) >= self.limit:
                return False
            events.append(self._now())
            self._events[key] = events
            return True


@dataclass(frozen=True)
class Runtime:
    settings: Settings
    db: Database
    clock: Clock
    started_at: dt.datetime
    migrations: tuple[Migration, ...]
    scheduler: Scheduler | None = None
    # 20 failed authentications per client address per minute, then 429 until the window clears.
    auth_failures: RateLimiter = field(default_factory=lambda: RateLimiter(20, 60.0))
    # Agents report every 30 s by default; 30 reports per minute per token leaves room for backlog flushes.
    agent_reports: RateLimiter = field(default_factory=lambda: RateLimiter(30, 60.0))
    device_actions: RateLimiter = field(default_factory=lambda: RateLimiter(6, 60.0))  # board ack / re-check
    ai_requests: RateLimiter = field(default_factory=lambda: RateLimiter(10, 60.0))  # AI diagnostics (S7)
    investigations: RateLimiter = field(default_factory=lambda: RateLimiter(6, 60.0))  # read-only probes (S8)
    voice_reports: RateLimiter = field(default_factory=lambda: RateLimiter(30, 60.0))  # board: played / failed
    # Pairing a board (ADR-0023, no token): 5 attempts per client address per minute; failures also feed auth_failures.
    pair_attempts: RateLimiter = field(default_factory=lambda: RateLimiter(5, 60.0))
    voice: BoardVoice | None = None  # the board's spoken alerts (ADR-0021); always set by create_app


@dataclass(frozen=True)
class Principal:
    token_id: str
    name: str
    scope: Scope
    host_id: str | None = None

    @property
    def actor(self) -> str:
        return f"token:{self.token_id}"


def runtime(request: Request) -> Runtime:
    rt: Runtime = request.app.state.runtime
    return rt


def api_error(status: int, code: str, message: str, headers: dict[str, str] | None = None) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message}, headers=headers)


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _unauthorized(reason: str, request: Request, token_id: str | None = None) -> HTTPException:
    log.warning("auth rejected", extra={"reason": reason, "token_id": token_id, "path": request.url.path})
    runtime(request).auth_failures.hit(_client(request))
    return api_error(401, "unauthorized", "missing or invalid bearer token", {"WWW-Authenticate": "Bearer"})


def require_scope(required: Scope) -> Callable[..., Principal]:
    def dependency(request: Request, authorization: Annotated[str | None, Header()] = None) -> Principal:
        if runtime(request).auth_failures.exceeded(_client(request)):
            log.warning("auth throttled", extra={"client": _client(request), "path": request.url.path})
            raise api_error(
                429,
                "too_many_requests",
                "too many failed authentication attempts; try again later",
                {"Retry-After": "60"},
            )
        if not authorization:
            raise _unauthorized("missing", request)
        scheme, _, credential = authorization.partition(" ")
        credential = credential.strip()
        if scheme.lower() != "bearer" or not credential:
            raise _unauthorized("not a bearer credential", request)
        rt = runtime(request)
        try:
            with rt.db.connect() as conn:
                repo = TokenRepository(conn, rt.clock)
                record = repo.lookup(credential)
                if record is None:
                    raise _unauthorized("unknown or malformed token", request)
                if not record.active:
                    raise _unauthorized("revoked token", request, record.id)
                if not scope_allows(record.scope, required):
                    log.warning(
                        "auth forbidden",
                        extra={
                            "token_id": record.id,
                            "scope": record.scope.value,
                            "required": required.value,
                            "path": request.url.path,
                        },
                    )
                    raise api_error(
                        403, "forbidden", f"token scope '{record.scope.value}' does not allow this endpoint"
                    )
                repo.touch(record)
        except sqlite3.Error as e:
            log.error("auth unavailable: token store unreadable", extra={"error": type(e).__name__})
            raise api_error(503, "auth_unavailable", "authentication is temporarily unavailable") from None
        return Principal(record.id, record.name, record.scope, record.host_id)

    return dependency
