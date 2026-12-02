# ADR-0009: Web dashboard without a build step

- Status: Accepted (S1, 2026-11-24).

## Context

The original plan proposed React + TypeScript + Vite. That needs an npm toolchain and dependency downloads (none were
available offline here) and adds a build artifact to keep in step with the API. For the MVP the dashboard is a few
read-mostly views (overview, hosts, host detail with charts, self-health) for a single administrator on the LAN.

## Decision

- The core serves a static dashboard at `/dashboard/`: `index.html`, `app.css`, and `app.js` (a plain JavaScript
  module, no framework, no build step), shipped inside the Python package.
- Data comes only from the authenticated JSON API. The page asks for an **admin** token and keeps it in the tab's
  `sessionStorage` (gone when the tab closes); 401 and 403 sign the user out.
- Every API value is inserted with `textContent` / DOM nodes, never as HTML (a test forbids `innerHTML`, `eval` and
  similar). Charts are inline SVG built from numbers.
- Strict headers: `Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self';
  connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'`, plus `nosniff`, `DENY` framing and no referrer.
- The page refreshes every 15 s. When the API stops answering, the last data stays on screen, greyed, with a banner
  giving its age: never shown as live (same rule as the board, ADR-0006/0007).
- Visual language: dark neutral base, amber accent, green / yellow / red / grey for states.

## Consequences

- No JavaScript dependencies to download, audit or update; the dashboard ships and versions with the core.
- If the dashboard grows (configuration editing, many views), moving to a component framework stays possible: the API
  is the contract (`api-v1.md`).
