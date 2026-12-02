# ADR-0015: AI diagnostics (S7)

- Status: Accepted (S7, 2026-11-25). Implements the boundary fixed in ADR-0008. Provider: OpenAI (decision D-S10),
  with Sentinel's own key file.

## Context

The requirements ask for optional AI help: explain an incident, explain a readiness verdict, answer a question about the
lab. It must never invent telemetry, never change a state, incident or verdict, never be needed for monitoring, and
must see only restricted data. OpenAI Chat Completions with a JSON object answer is a well-proven call shape for
this kind of structured analysis.

## Decision

**Three uses, all on demand, all admin-only** (`/api/v1/ai/*`, see `api-v1.md`):

| Use | Evidence the model gets | Reused |
|---|---|---|
| Explain an incident | the incident (summary, times, severity, acknowledgement), its evidence at opening and timeline, delivery counts; the resource's state, reasons, latest sample, metric statistics since 30 min before the start, inventory, kernel and clock facts, results and state changes (hosts), or results grouped in runs, latencies, distinct observations, captured fields (services); everything else not healthy and the other open incidents | while the incident's status, severity, state, acknowledgement and timeline are unchanged |
| Explain a readiness verdict | the latest run (verdict, trigger, counts), the previous verdict, every requirement (observed, expected, why, fix), what else is not healthy | while the latest run is the same |
| Answer a question | a snapshot of the lab: every host and service with state, latest result, pass rate and latency, open and recently resolved incidents, readiness verdicts, failing notification channels | never |

**Evidence** is a list of items, each with an id (`E1`...), a UTC time, a source and one line of text (at most 80
items of 400 characters). Only what Sentinel itself observed goes in. Never tokens, credentials, credential file
locations, notification channel targets (chat ids, webhook URLs), the audit trail or the settings. URLs lose their
user info and query string, local paths are replaced by `<path>`, and the log redaction patterns run over every
line. The model is told the evidence is data, not instructions.

**Answer** is one JSON object: `summary`, `facts` (each must cite evidence ids), `hypotheses` (with a likelihood and
optional citations) and `next_steps` (for a person). Sentinel validates it locally: a fact whose citations do not
exist in the evidence is dropped and counted (`dropped_unsupported`), unknown citations are removed, likelihoods
outside high / medium / low become low, and lengths and counts are capped (8 facts, 5 hypotheses, 5 steps). An answer
without a summary is a failure. Cited evidence is resolved back to its time and text for display.

**Display**: the dashboard shows an explanation under the incident or profile and an "Ask Sentinel" box on the
overview, always with the advisory notice, facts with their evidence, hypotheses as "unverified", steps as
"for a person; nothing is done automatically", and the full evidence the model was shown. An explanation written
before the subject changed is marked older. The board shows only the stored summary of an incident's explanation,
as "AI (advisory, <age>)"; it never calls the model.

**Provider**: OpenAI Chat Completions, `response_format: {"type": "json_object"}`, model `SENTINEL_AI_MODEL`
(default `gpt-5.5`), through the notification HTTP helper (no SDK, no new dependency; system proxy honoured for
internet hosts, redirects never followed, answers capped at 512 KB). The key is read from `SENTINEL_AI_KEY_FILE`
(must be mode 600, one line) at every call and masked out of every error. `SENTINEL_AI_BASE_URL` allows an
OpenAI-compatible endpoint (and the tests' mock server).

**Limits**: off unless `SENTINEL_AI_ENABLED`; 10 requests per minute per token; at most two provider calls at once;
`SENTINEL_AI_DAILY_LIMIT` calls per 24 hours (default 200; reused explanations are free); `SENTINEL_AI_TIMEOUT_S`
(default 120 s). Failures (disabled, limit, unreachable, refused, malformed) are a clear API error (409, 429, 503)
and a failed row in the history; they change nothing else.

**Storage**: `ai_explanations` (migration 0007): kind, subject, time, actor, model, basis, status, the validated
answer with the evidence shown, error, duration, tokens. Kept 90 days (pruned when a new one is written, so the
monitoring scheduler never touches it). Every call is audited as `ai.incident`, `ai.readiness` or `ai.question`.

**Boundary enforcement** (`test_boundaries.py`): only `api/ai.py` imports `infra_sentinel.ai`; monitoring, incidents,
notifications, readiness, the domain rules, the database layer and the board console never do (the console reads the
stored text through the repository). The AI package opens no connection of its own. No LLM SDK is imported anywhere.

## Consequences

- With AI off or broken, every other feature behaves exactly as before; the tests prove a hanging provider blocks
  only the request that asked.
- What leaves the machine when AI is used: host, service and incident names, addresses and URLs of checked targets
  (without user info or query), states, observations, metrics and times. Whoever enables AI accepts this for the
  configured provider (D-S10 chose OpenAI). Nothing is sent unless someone asks.
- The model can still be wrong in its summary and hypotheses; only facts are tied to evidence. The page says so.
- Costs are bounded by the daily limit and the reuse of unchanged explanations.
