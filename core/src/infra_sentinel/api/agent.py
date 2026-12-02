"""Node Agent ingestion (protocol 1; docs/adr/0005-agent-protocol.md).

Only an `agent` token bound to a host may report, and only for that host: the host identity comes from the token,
never from the report. Reports are size-limited, schema-validated and idempotent (a retried sample is a duplicate).
"""

from __future__ import annotations

import sqlite3
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from infra_sentinel.api.deps import Principal, api_error, require_scope, runtime
from infra_sentinel.db.repositories.hosts import HostError, HostRepository, ReportData, SampleData
from infra_sentinel.security.tokens import Scope

router = APIRouter(prefix="/api/v1/agent")
MAX_REPORT_BYTES = 512 * 1024


class SampleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observed_at: AwareDatetime
    metrics: dict[str, Any]
    errors: list[dict[str, Any]] = Field(default_factory=list, max_length=20)


class ReportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protocol: Literal[1]
    agent_version: str = Field(min_length=1, max_length=32)
    hostname: str = Field(max_length=255)
    seq: int = Field(ge=0)
    sent_at: AwareDatetime
    dropped: int = Field(ge=0)
    samples: list[SampleIn] = Field(min_length=1, max_length=50)


@router.post("/report")
def report(
    request: Request, body: ReportIn, principal: Annotated[Principal, Depends(require_scope(Scope.AGENT))]
) -> dict[str, int]:
    if principal.scope is not Scope.AGENT or principal.host_id is None:
        raise api_error(403, "forbidden", "only an agent token bound to a host may report")
    length = int(request.headers.get("content-length") or 0)
    if length > MAX_REPORT_BYTES:
        raise api_error(413, "too_large", f"report larger than {MAX_REPORT_BYTES} bytes")
    rt = runtime(request)
    if not rt.agent_reports.hit(principal.token_id):
        raise api_error(429, "too_many_requests", "reporting too often; slow down", {"Retry-After": "30"})
    data = ReportData(
        hostname=body.hostname,
        agent_version=body.agent_version,
        sent_at=body.sent_at,
        dropped=body.dropped,
        samples=[SampleData(s.observed_at, s.metrics, s.errors) for s in body.samples],
    )
    try:
        with rt.db.connect() as conn:
            result = HostRepository(conn, rt.clock).ingest(principal.host_id, data)
    except HostError as e:
        raise api_error(403, "forbidden", str(e)) from None
    except sqlite3.Error:
        raise api_error(503, "unavailable", "storage temporarily unavailable") from None
    return {"accepted": result.accepted, "duplicates": result.duplicates, "rejected": result.rejected}
