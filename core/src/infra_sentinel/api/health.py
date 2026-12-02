"""Liveness and self-status."""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from infra_sentinel import __version__
from infra_sentinel.api.deps import Principal, require_scope, runtime
from infra_sentinel.security.tokens import Scope
from infra_sentinel.selfhealth import SelfHealth, check_self, unknown_self

router = APIRouter(prefix="/api/v1")
log = logging.getLogger(__name__)


@router.get("/health")
def health() -> dict[str, str]:
    """Liveness only: the process answers. Deliberately reveals no internal state and needs no token."""
    return {"status": "ok", "service": "infra-sentinel", "version": __version__}


@router.get("/status/self")
def status_self(request: Request, _: Annotated[Principal, Depends(require_scope(Scope.ADMIN))]) -> dict[str, Any]:
    return guarded_self_check(request).as_dict()


def guarded_self_check(request: Request) -> SelfHealth:
    rt = runtime(request)
    try:
        status = rt.scheduler.status if rt.scheduler else None
        return check_self(rt.db, rt.clock, rt.started_at, rt.migrations, status)
    except Exception as e:
        log.exception("self-check failed")
        return unknown_self(rt.clock, rt.started_at, f"self-check failed ({type(e).__name__})")
