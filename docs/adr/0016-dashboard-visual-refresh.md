# ADR-0016: Dashboard visual refresh

- Status: Accepted (2026-11-25; a look like common fleet-monitoring dashboards). Keeps ADR-0009 (no build step) and
  ADR-0013 (views as ES modules).

## Context

The S5 dashboard was complete but plain: tables and text facts. The target look, from examples of fleet dashboards:
a fleet of host cards with metric tiles (CPU, RAM, disk, load, uptime, swap) and progress bars, a host page with
platform / CPU / memory / disk cards, ring gauges, history charts, top processes and storage, and large UP / DOWN
service tiles. Some of that needs data the agent did not collect (OS and kernel, network and disk throughput,
processes), and the page must keep its rules: no framework or build, a strict Content-Security-Policy, values only
as text, stale data never shown as live, and states only from Sentinel's rules.

## Decision

- **Layout:** a sidebar (icons, open-incident count, live status, sign-out) that becomes a top bar on phones; every
  page starts with a header (eyebrow, title, one line of context) tinted by the page's overall state.
- **Overview:** headline verdict ("All systems operational", "2 systems need attention"), summary tiles, what needs
  attention, a card per host with six live tiles and inventory chips, a tile per service (UP / WARN / DOWN /
  NO DATA), readiness, Sentinel's own health, Ask Sentinel.
- **Host page:** platform, CPU, memory and disk cards; inventory (containers, services, serial devices) as a status
  list; ring gauges with min / average / max for the chosen range; charts for CPU, memory, temperature, load,
  network and disk I/O over 1, 6 or 12 hours (gaps where no data arrived); top processes; storage per filesystem;
  clock and kernel; agent; events.
- **Service page:** status, latency, answered share with a strip of recent results, definition, latency chart.
- **Colour comes only from the rules.** A tile, bar or gauge is amber or red only when Sentinel's rule for that metric
  fired (`reasons`); the rule levels are drawn as ticks and dashed lines (`limits` from the API), so the picture and
  the verdict can never disagree. Values the agent does not report show "-" and say which agent version adds them.
- **No new mechanisms:** icons are inline SVG built as DOM nodes; charts and gauges are SVG built from numbers; bar
  widths are set through the CSS object model (allowed by `style-src 'self'`); system fonts only. No library, image,
  font or inline style attribute.
- **Agent 0.3** adds display-only `platform`, `net`, `disk_io`, `process_count` and `top_processes` (ADR-0005), read
  from `/proc` and `/sys` without privileges. No rule judges them.
- **API:** host summaries carry what the cards show plus `limits`; the history endpoint takes `fields` (a 12-hour chart
  fetches a few numbers per sample, not each full sample) and accepts any ISO time with a zone for `since`.

## Consequences

- The dashboard looks and reads like an operations console; the behaviour (refresh, stale handling, forms, one-time
  secrets, confirmations) is unchanged and covered by the same browser smoke test.
- Network, disk I/O, OS and process panels fill in once a host runs agent 0.3 (re-run `install.sh`).
- Memory per process name over-counts pages shared between processes (documented in the agent README).
