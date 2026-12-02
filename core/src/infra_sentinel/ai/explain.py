"""The three things AI diagnostics do: explain an incident, explain a readiness verdict, answer a status question.

Each builds its evidence from the database, asks the provider once, validates the answer against that evidence and
stores the result (successful or not). An incident or readiness explanation is reused while what it was based on is
unchanged, unless a refresh is asked for. At most two provider calls run at once, and `ai_daily_limit` calls per 24
hours. Nothing here writes anything but the explanations table and the audit trail.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from collections.abc import Callable
from typing import Any

from infra_sentinel.ai import SYSTEM_PROMPT, AIDisabled, AIError, AILimit, openai, validate
from infra_sentinel.ai.context import Evidence, clean, incident_context, readiness_context, status_context
from infra_sentinel.clock import Clock
from infra_sentinel.config import Settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.ai import AIRepository, ExplanationRecord, incident_basis, readiness_basis
from infra_sentinel.db.repositories.incidents import IncidentRepository
from infra_sentinel.db.repositories.readiness import ReadinessRepository

Complete = Callable[[Settings, str, str], tuple[Any, int | None]]
QUESTION_MAX = 500
_CALLS = threading.BoundedSemaphore(2)

INCIDENT_TASK = (
    "Explain this {status} incident to the lab engineer: what is wrong, since when, what the evidence shows, the most "
    "likely causes, and what to check first. Say whether other problems in the lab look related."
)
READINESS_TASK = (
    "Explain this readiness verdict ({verdict}) to the lab engineer: which requirements decide it and why, what to do "
    "to make the setup ready, and anything close to failing. Mandatory requirements decide the verdict."
)
QUESTION_TASK = "Answer the lab engineer's question from the evidence (a snapshot of the lab). Question: {question}"


class NotFound(LookupError):
    pass


def status(settings: Settings, db: Database, clock: Clock) -> dict[str, Any]:
    key_problem = None
    if settings.ai_enabled:
        try:
            openai.read_key(settings)
        except AIError as e:
            key_problem = str(e)
    with db.connect() as conn:
        repo = AIRepository(conn, clock)
        used = repo.calls_since(clock.now() - dt.timedelta(hours=24))
        last = repo.history(1)
    return {
        "enabled": settings.ai_enabled,
        "provider": settings.ai_provider,
        "model": settings.ai_model,
        "key_problem": key_problem,
        "calls_24h": used,
        "daily_limit": settings.ai_daily_limit,
        "last_call": {"at": last[0].created_at, "status": last[0].status, "error": last[0].error} if last else None,
    }


def _ask(
    settings: Settings,
    db: Database,
    clock: Clock,
    kind: str,
    subject: str,
    basis_sha: str,
    evidence: Evidence,
    task: str,
    actor: str,
    complete: Complete,
) -> ExplanationRecord:
    with db.connect() as conn:
        if AIRepository(conn, clock).calls_since(clock.now() - dt.timedelta(hours=24)) >= settings.ai_daily_limit:
            raise AILimit(f"the daily AI limit ({settings.ai_daily_limit} calls in 24 h) is reached")
    if not _CALLS.acquire(blocking=False):
        raise AILimit("two AI requests are already running; try again shortly")
    started = time.monotonic()
    error, tokens, output = None, None, {}
    try:
        raw, tokens = complete(settings, SYSTEM_PROMPT, evidence.message(task))
        output = validate(raw, evidence.index())
    except AIError as e:
        error = clean(str(e), 300)
    finally:
        _CALLS.release()
    duration_ms = int((time.monotonic() - started) * 1000)
    output |= {"task": task, "evidence": evidence.items}
    with db.connect() as conn:
        record = AIRepository(conn, clock).record(
            kind, subject, actor, settings.ai_model, basis_sha, output, error, duration_ms, tokens
        )
    if error:
        raise AIError(error)
    return record


def _enabled(settings: Settings) -> None:
    if not settings.ai_enabled:
        raise AIDisabled("AI diagnostics are off (set SENTINEL_AI_ENABLED and SENTINEL_AI_KEY_FILE)")


def explain_incident(
    settings: Settings,
    db: Database,
    clock: Clock,
    incident_id: str,
    actor: str,
    refresh: bool = False,
    complete: Complete = openai.complete,
) -> tuple[ExplanationRecord, bool]:
    """(the explanation, whether it was reused)."""
    _enabled(settings)
    with db.connect() as conn:
        repo = IncidentRepository(conn, clock)
        incident = repo.get(incident_id)
        if incident is None:
            raise NotFound("unknown incident")
        sha = incident_basis(repo, incident)
        cached = AIRepository(conn, clock).latest("incident", incident.id)
        if cached is not None and cached.basis == sha and not refresh:
            return cached, True
        evidence = incident_context(conn, clock, incident)
    task = INCIDENT_TASK.format(status="open" if incident.active else "resolved")
    return _ask(settings, db, clock, "incident", incident.id, sha, evidence, task, actor, complete), False


def explain_readiness(
    settings: Settings,
    db: Database,
    clock: Clock,
    name: str,
    actor: str,
    refresh: bool = False,
    complete: Complete = openai.complete,
) -> tuple[ExplanationRecord, bool]:
    _enabled(settings)
    with db.connect() as conn:
        repo = ReadinessRepository(conn, clock)
        profile = repo.profile_by_name(name)
        if profile is None:
            raise NotFound("unknown readiness profile")
        sha = readiness_basis(repo, profile)
        cached = AIRepository(conn, clock).latest("readiness", profile.name)
        if cached is not None and cached.basis == sha and not refresh:
            return cached, True
        evidence = readiness_context(conn, clock, profile)
    verdict = profile.last_verdict.value if profile.last_verdict else "never evaluated"
    task = READINESS_TASK.format(verdict=verdict)
    return _ask(settings, db, clock, "readiness", profile.name, sha, evidence, task, actor, complete), False


def ask(
    settings: Settings, db: Database, clock: Clock, question: str, actor: str, complete: Complete = openai.complete
) -> ExplanationRecord:
    _enabled(settings)
    question = " ".join(question.split())[:QUESTION_MAX]
    with db.connect() as conn:
        evidence = status_context(conn, clock)
    task = QUESTION_TASK.format(question=question)
    sha = evidence.digest()
    return _ask(settings, db, clock, "question", question, sha, evidence, task, actor, complete)


def view(record: ExplanationRecord, current_basis: str | None = None) -> dict[str, Any]:
    out = record.output
    return {
        "id": record.id,
        "kind": record.kind,
        "subject": record.subject,
        "created_at": record.created_at,
        "actor": record.actor,
        "model": record.model,
        "status": record.status,
        "error": record.error,
        "duration_ms": record.duration_ms,
        "tokens": record.tokens,
        "current": None if current_basis is None else record.basis == current_basis,
        "summary": out.get("summary"),
        "facts": out.get("facts", []),
        "hypotheses": out.get("hypotheses", []),
        "next_steps": out.get("next_steps", []),
        "dropped_unsupported": out.get("dropped_unsupported", 0),
        "evidence": out.get("evidence", []),
    }
