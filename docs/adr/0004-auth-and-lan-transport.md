# ADR-0004: Authentication and LAN transport

- Status: Accepted with conditions (decision D-S4, 2026-11-24). **Temporary for isolated LAN development; not a
  production security endorsement.**

## Context

The requirements call for authentication from the start, per-agent credentials with rotation/revocation, secrets kept
out of logs, and HTTPS/WSS where the deployment permits. The board's `http_request` supports HTTPS, but whether it can
trust a private LAN certificate is unverified. The board's own file API has no authentication, so any token stored on
the board is readable by anyone on the same network.

## Decision

**Tokens**
- Random 256-bit bearer tokens, `sntl_` + 43 URL-safe characters. Stored only as SHA-256 (adequate for high-entropy
  random tokens), shown once at creation, never logged. Lookup by hash; constant-time comparison.
- Scopes: `admin` (everything), `device` (device endpoints only: read summaries; later acknowledge incidents; never
  configuration). Reserved: `agent` (S1, one per Node Agent), `read` (a future, separately approved read-only
  consumer such as another application). The CLI issues only `admin` and `device` in S0.
- Immediate revocation; last-use time recorded (at most once a minute); creation and revocation audited.
- Fail closed: missing/malformed/unknown/revoked → 401 with one generic message; wrong scope → 403; token store
  unreadable → 503.

**Transport (the D-S4 conditions)**
- The service listens on loopback by default. A non-loopback address requires the explicit `SENTINEL_ALLOW_LAN=true`
  and logs a warning at every start.
- Plain HTTP with bearer tokens is accepted only on an isolated lab LAN during development. Never port-forward
  or otherwise expose Sentinel to the internet.
- Known limitation: on the LAN, anyone able to capture traffic can read tokens and responses. Mitigations: scoped
  tokens (a device token cannot read admin data or change anything), immediate revocation, short audit trail.
- Known limitation: the board's unauthenticated file API exposes the device token stored on it. The `device` scope is
  kept read-mostly for this reason; rotate it if exposure is suspected.

**Secrets handling**
- Settings errors name the setting, never the value. Secret settings (none in S0) are `SecretStr` and masked in
  `check-config`. The settings file must be private (warning in development, refusal in production).
- Every log field and audit value passes through redaction (token pattern, `Bearer ...`, `password=`-style pairs)
  *before* it is JSON-encoded, so records stay valid JSON. Redaction is a second line of defence, not a licence to log
  secrets.
- Access logs record method, path, status, duration and client address only; never headers or query strings.

## TLS migration path

1. Terminate TLS in front of or inside uvicorn (`ssl_keyfile`/`ssl_certfile`) with a certificate from a private CA;
   agents and the dashboard pin that CA.
2. Verify whether the board's `http_request` can trust the private CA (needs an approved board test). If not, choose
   between a reverse proxy on a host the board trusts, or keeping the device scope on HTTP with read-only data.
3. Then make HTTPS the default and HTTP an explicit, warned opt-out.

No API or token format changes are needed for this migration.
