# ADR-0008: AI boundary

- Status: Accepted (S0, 2026-11-24). No AI existed in S0; this fixed where it may go. Implemented in S7: ADR-0015.

## Context

The requirements plan optional AI diagnostics (status questions, incident summaries, explanations) but requires that
monitoring, alerting and readiness work with the LLM disabled, that AI never invents telemetry or changes a verdict,
and that diagnostic data sent to an LLM is restricted.

## Decision

- AI lives only in a future `infra_sentinel.ai` package behind a provider-independent adapter and a feature flag that
  is **off by default**.
- AI is **outside the critical path**: collection, health states, incidents, notifications and readiness verdicts
  never call it, never wait for it and never take its output as input. The domain rules (ADR-0006) have no override
  parameter.
- AI input is structured, minimal evidence with ids and timestamps; output separates observed facts from hypotheses,
  and cited evidence that does not exist in the input is dropped.
- Secrets and credentials are excluded from AI context; the same redaction as logs applies.
- AI failure (disabled, unreachable, malformed output) degrades to "no explanation available" and changes nothing else.
- No AI-initiated actions. Any future mutating action needs allowlisting, explicit approval, audit and verification.

## Enforcement

`core/tests/test_boundaries.py` fails if core code imports an LLM client (`openai`, `anthropic`, ...). Since S7 it
also fails if anything but the AI endpoints (`api/ai.py`) imports `infra_sentinel.ai`, so `domain`, `db`, monitoring,
incidents, notifications, readiness and the board console stay AI-free, and if the AI package opens a connection of
its own.
