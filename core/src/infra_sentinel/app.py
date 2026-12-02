"""FastAPI application setup: runtime state, monitoring scheduler, request ids, size limits, access logging, a
uniform error envelope, the API routers and the dashboard."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from infra_sentinel import __version__, dashboard
from infra_sentinel.api import (
    admin,
    agent,
    ai,
    checks,
    console,
    device,
    health,
    hosts,
    incidents,
    pairing,
    readiness,
    trends,
    voice,
)
from infra_sentinel.api.deps import Runtime
from infra_sentinel.clock import Clock, SystemClock
from infra_sentinel.config import Settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.migrate import Migration, load_migrations, validate_migrations
from infra_sentinel.log import current_request_id, reset_request_id, set_request_id
from infra_sentinel.monitor import Scheduler
from infra_sentinel.notify.board import BoardVoice

access_log = logging.getLogger("infra_sentinel.access")
log = logging.getLogger(__name__)

_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9-]{1,64}")
_CLIP_PATH_RE = re.compile(r"^(/api/v1/device/voice/clips/)[^/]*$")


def _logged_path(path: str) -> str:
    """The request path for the access log. A voice clip's name is its credential (ADR-0021): it is not logged."""
    return _CLIP_PATH_RE.sub(r"\1***", path)


_DEFAULT_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    411: "length_required",
    413: "too_large",
    422: "invalid_request",
    429: "too_many_requests",
    503: "unavailable",
}
MAX_BODY_BYTES = 1024 * 1024  # no endpoint needs more; checked before the body is read


def _internal_error(request_id: str | None) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "internal_error", "message": "internal error", "request_id": request_id}}, status_code=500
    )


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def create_app(
    settings: Settings,
    clock: Clock | None = None,
    migrations: Sequence[Migration] | None = None,
    run_scheduler: bool = True,
) -> FastAPI:
    """`run_scheduler=False` (tests) leaves monitoring to explicit `Scheduler.tick()` calls."""
    clock = clock or SystemClock()
    migs = validate_migrations(migrations) if migrations is not None else load_migrations()
    db = Database(settings.db_path)
    scheduler = Scheduler(db, clock, settings) if run_scheduler else None

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(scheduler.run()) if scheduler else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    # No interactive docs or unauthenticated OpenAPI document: the contract is docs/api-v1.md.
    app = FastAPI(
        title="Infrastructure Sentinel",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.runtime = Runtime(settings, db, clock, clock.now(), migs, scheduler, voice=BoardVoice(settings, clock))

    @app.middleware("http")
    async def request_context(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if _REQUEST_ID_RE.fullmatch(incoming) else secrets.token_hex(8)
        token = set_request_id(request_id)
        started = time.perf_counter()
        status = 500
        try:
            try:
                response = _size_guard(request) or await call_next(request)
            except Exception:
                # Handled here rather than by an app-level handler, which would run outside this middleware after the
                # request id is gone: the 500 then carries the same id in its body, its header and the log.
                log.exception("unhandled error")
                response = _internal_error(request_id)
            status = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            # Path only: never headers or query strings, which could carry credentials.
            access_log.info(
                "request",
                extra={
                    "method": request.method,
                    "path": _logged_path(request.url.path),
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    "client": request.client.host if request.client else None,
                },
            )
            reset_request_id(token)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if isinstance(exc.detail, dict) and {"code", "message"} <= exc.detail.keys():
            error = {"code": str(exc.detail["code"]), "message": str(exc.detail["message"])}
        else:
            error = {"code": _DEFAULT_CODES.get(exc.status_code, "error"), "message": str(exc.detail)}
        return JSONResponse({"error": error}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Don't echo request input back.
        return JSONResponse(
            {"error": {"code": "invalid_request", "message": "request validation failed"}}, status_code=422
        )

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception) -> JSONResponse:
        # Last resort for errors outside the request middleware (endpoint errors are handled inside it).
        log.error("unhandled error", exc_info=exc)
        return _internal_error(current_request_id())

    app.include_router(health.router)
    app.include_router(device.router)
    app.include_router(console.router)
    app.include_router(voice.router)
    app.include_router(pairing.router)
    app.include_router(agent.router)
    app.include_router(hosts.router)
    app.include_router(checks.router)
    app.include_router(incidents.router)
    app.include_router(readiness.router)
    app.include_router(admin.router)
    app.include_router(ai.router)
    app.include_router(trends.router)
    app.include_router(dashboard.router)
    return app


def _size_guard(request: Request) -> JSONResponse | None:
    """Refuse bodies over MAX_BODY_BYTES, and bodies of unknown length, before anything reads them."""
    if request.method not in ("POST", "PUT", "PATCH"):
        return None
    length = request.headers.get("content-length")
    if length is None:
        return _error(411, "length_required", "a Content-Length header is required")
    if not length.isdigit() or int(length) > MAX_BODY_BYTES:
        return _error(413, "too_large", f"request body larger than {MAX_BODY_BYTES} bytes")
    return None
