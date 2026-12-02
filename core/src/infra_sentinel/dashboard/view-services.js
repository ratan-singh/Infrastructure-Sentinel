// Services: checks with state and last result, add a check (kind-specific fields; the target must be on the
// allowlist), detail with latency history and events, run now, disable / enable, remove. S8: the host it runs on,
// 7 and 30 days of hourly latency and availability, and a read-only investigation.
import { icon } from "./icons.js";
import { action, ago, api, areaChart, badge, card, csv, el, empty, errorBox, form, isAuthError, kv, ms, navigate, num, pageHead, row,
  settle, stateClass, table, td } from "./ui.js";
import { investigationCard } from "./view-insights.js";

let latencyDays = 0; // the latency chart: 0 = the recent results, otherwise days of hourly rollups

const KINDS = [["http", "HTTP(S)"], ["tcp", "TCP port"], ["dns", "DNS name"], ["ping", "Ping"], ["jenkins", "Jenkins"]];
const TARGET_HINT = {
  http: "a URL, e.g. http://192.0.2.35/api/v1/version", tcp: "host:port, e.g. 192.0.2.35:80",
  dns: "a name, e.g. jenkins.lab", ping: "an IP address or name", jenkins: "the Jenkins URL, e.g. http://jenkins.lab:8080/",
};

function addForm(allowlist, hosts) {
  const is = (...kinds) => (v) => kinds.includes(v.kind || "http");
  return form([
    { name: "kind", label: "Kind", type: "select", options: KINDS, value: "http" },
    { name: "name", label: "Name", required: true, placeholder: "th-api", hint: "letters, digits, . _ -" },
    { name: "target", label: "Target", required: true, hint: `Must be on the allowlist: ${allowlist}` },
    { name: "interval_s", label: "Every (seconds)", type: "number", value: 60, min: 10 },
    { name: "timeout_s", label: "Timeout (seconds)", type: "number", value: 10, min: 1, max: 60 },
    { name: "host", label: "Show under host", type: "select", options: [["", "(none)"], ...hosts.map((h) => [h.name, h.name])] },
    { name: "expect_status", label: "Accepted status codes", placeholder: "200", hint: "comma separated", show: is("http") },
    { name: "contains", label: "Body must contain", show: is("http") },
    { name: "capture", label: "Capture JSON fields", placeholder: "version, state", hint: "for readiness assertions", show: is("http") },
    { name: "latency_warn_ms", label: "Warn above (ms)", type: "number", show: is("http", "tcp", "ping") },
    { name: "expect_addresses", label: "Must resolve to", placeholder: "192.0.2.20", hint: "comma separated", show: is("dns") },
    { name: "count", label: "Echo requests", type: "number", placeholder: "3", show: is("ping") },
    { name: "jobs", label: "Critical jobs", placeholder: "firmware, release/nightly", hint: "comma separated; folders as a/b", show: is("jenkins") },
    { name: "secret", label: "Credentials", type: "password", placeholder: "user:api-token", hint: "stored in a private file on the Sentinel host, never shown again", show: is("jenkins") },
    { name: "queue_warn", label: "Warn when the queue is longer than", type: "number", show: is("jenkins") },
    { name: "max_success_age_h", label: "Warn when a job has not succeeded for (h)", type: "number", show: is("jenkins") },
  ], async (v) => {
    const params = {};
    const kind = v.kind || "http";
    if (kind === "http") {
      if (v.expect_status) params.expect_status = csv(v.expect_status).map(Number);
      if (v.contains) params.contains = v.contains;
      if (v.capture) params.capture = csv(v.capture);
    }
    if (["http", "tcp", "ping"].includes(kind) && v.latency_warn_ms !== undefined) params.latency_warn_ms = v.latency_warn_ms;
    if (kind === "dns" && v.expect_addresses) params.expect_addresses = csv(v.expect_addresses);
    if (kind === "ping" && v.count !== undefined) params.count = v.count;
    if (kind === "jenkins") {
      if (v.jobs) params.jobs = csv(v.jobs);
      if (v.queue_warn !== undefined) params.queue_warn = v.queue_warn;
      if (v.max_success_age_h !== undefined) params.max_success_age_h = v.max_success_age_h;
    }
    const body = { name: v.name, kind, target: v.target, interval_s: v.interval_s ?? 60, timeout_s: v.timeout_s ?? 10, params };
    if (v.host) body.host = v.host;
    if (kind === "jenkins" && v.secret) body.secret = v.secret;
    const created = await api("/api/v1/checks", { body });
    navigate(`#/services/${created.id}`);
  }, { submitLabel: "Add check", onChange: (v) => {
    const input = document.getElementById("f-target");
    if (input) input.placeholder = TARGET_HINT[v.kind || "http"];
  } });
}

const WORD = { HEALTHY: "UP", DEGRADED: "WARN", CRITICAL: "DOWN", OFFLINE: "DOWN", UNKNOWN: "NO DATA" };

// A service tile: kind, when it last ran, the name, a large UP / WARN / DOWN, latency and what was observed.
export function serviceTile(c) {
  const l = c.latest;
  const tone = c.enabled ? stateClass(c.state) : "none";
  const meta = [l && num(l.latency_ms) ? ms(l.latency_ms) : null, l ? l.observed : "not run yet"].filter(Boolean).join(" · ");
  return el("a", { class: `svc-tile tone-${tone}${c.enabled ? "" : " disabled"}`, href: `#/services/${c.id}`, title: c.target },
    el("div", { class: "svc-top" }, el("span", { text: c.kind }), el("span", { text: l ? ago(l.at) : "" })),
    el("div", { class: "svc-name", text: c.name }),
    el("div", { class: "svc-word", text: c.enabled ? WORD[c.state] || c.state : "PAUSED" }),
    el("div", { class: "svc-meta", text: meta }));
}

function listPage(checks, allowlist, hosts) {
  const list = checks.ok ? checks.value.checks : [];
  const down = list.filter((c) => c.enabled && ["CRITICAL", "OFFLINE"].includes(c.state)).length;
  const warn = list.filter((c) => c.enabled && c.state === "DEGRADED").length;
  const up = list.filter((c) => c.enabled && c.state === "HEALTHY").length;
  const head = pageHead("Network services", "Services", checks.ok
    ? `${list.length} checks · ${up} up · ${warn} warning · ${down} down · run from this Sentinel against the allowlist`
    : "Could not load the checks.",
  el("span", { class: `badge ${down ? "s-CRITICAL" : warn ? "s-DEGRADED" : "s-HEALTHY"}`, text: down ? `${down} down` : warn ? `${warn} warning` : "all operational" }));
  head.classList.add(`tone-${down ? "crit" : warn ? "warn" : "ok"}`);
  return el("div", {}, head,
    checks.ok ? (list.length ? el("div", { class: "svc-grid" }, ...list.map(serviceTile)) : empty("No service checks yet. Add one below."))
      : errorBox(checks.error, "service checks"),
    el("div", { class: "section-title" }, el("h2", { text: "Add a check" })),
    card("New service check", "plus", {},
      el("p", { class: "sub", text: `Targets are limited to SENTINEL_CHECK_ALLOWLIST (${allowlist}), set in the settings file.` }),
      addForm(allowlist, hosts)));
}

// Which host the service runs on (S8): correlation and investigations use it.
function runsOn(c, hosts) {
  const select = el("select", { "aria-label": "Host this service runs on" },
    el("option", { value: "", text: "(not linked)" }),
    ...hosts.map((h) => el("option", { value: h.name, text: h.name, selected: h.id === c.host_id })));
  select.addEventListener("change", async () => {
    select.disabled = true;
    try {
      await api(`/api/v1/checks/${encodeURIComponent(c.id)}`, { method: "PATCH", body: { host: select.value || null } });
      navigate(location.hash);
    } catch (err) {
      if (!isAuthError(err)) window.alert(`Linking failed: ${err.message || err}`);
      select.disabled = false;
    }
  });
  const host = hosts.find((h) => h.id === c.host_id);
  return el("div", { class: "runs-on" }, el("label", {}, el("span", { text: "Runs on" }), select),
    host ? el("a", { href: `#/hosts/${host.id}`, text: `${host.name} →` }) : el("span", { class: "sub", text: "link it to tell a host problem from a service problem" }));
}

function latencyChart(c, results, trends, rerender) {
  const warnMs = c.params && c.params.latency_warn_ms;
  const buttons = el("div", { class: "range", role: "group", "aria-label": "Latency range" }, ...[[0, "Recent"], [7, "7 d"], [30, "30 d"]].map(([d, label]) =>
    el("button", { type: "button", class: d === latencyDays ? "on" : "", text: label, onclick: () => { latencyDays = d; rerender(); } })));
  const usual = trends && trends.usual_latency;
  const usualText = usual ? `usually ${ms(usual.p10)} – ${ms(usual.p90)}` : null;
  if (!latencyDays) {
    return [el("div", { class: "section-title" }, el("h2", { text: "Latency" }), usualText ? el("span", { class: "count-pill", text: usualText }) : null, buttons),
      el("div", { class: "charts" }, areaChart("Latency", [{ label: "Latency", color: "latency", points: results.map((r) => [Date.parse(r.at), r.latency_ms]) }],
        { unit: "ms", marks: num(warnMs) ? [warnMs] : [], iconName: "latency", sub: `last ${results.length} results`, format: ms }))];
  }
  const hours = (trends && trends.hours) || [];
  const at = (pick) => hours.map((h) => [Date.parse(h.hour) + 1800 * 1000, pick(h)]);
  const answered = trends && num(trends.availability_pct) ? `${trends.availability_pct}% answered` : "no runs";
  return [el("div", { class: "section-title" }, el("h2", { text: "Latency" }), el("span", { class: "count-pill", text: [answered, usualText].filter(Boolean).join(" · ") }), buttons),
    el("div", { class: "charts" },
      areaChart("Latency", [{ label: "average", color: "latency", points: at((h) => h.latency_avg) }, { label: "p95", color: "accent", points: at((h) => h.latency_p95) }],
        { unit: "ms", marks: num(warnMs) ? [warnMs] : [], iconName: "latency", sub: `last ${latencyDays} d · hourly average and 95th percentile`, format: ms }),
      areaChart("Answered", [{ label: "answered", color: "disk", points: at((h) => (h.runs ? (100 * h.answered) / h.runs : null)) }],
        { unit: "%", max: 100, iconName: "check", sub: `last ${latencyDays} d · share of runs answered each hour` }))];
}

function detail(c, hosts, trends, investigation, rerender) {
  const id = encodeURIComponent(c.id);
  const label = (k) => ({ expect_status: "Expect", latency_warn_ms: "Warn above", capture: "Captures", contains: "Body has",
    expect_addresses: "Resolves to", count: "Echoes", jobs: "Jobs", queue_warn: "Queue warn", max_success_age_h: "Success age" }[k] || k.replaceAll("_", " "));
  const params = Object.entries(c.params || {}).map(([k, v]) => [label(k), Array.isArray(v) ? v.join(", ") : k.endsWith("_ms") ? `${v} ms` : String(v)]);
  const latest = c.latest;
  const results = c.results || [];
  const latencies = results.map((r) => r.latency_ms).filter(num);
  const passed = results.filter((r) => r.outcome === "PASS" || r.outcome === "WARN").length;
  const tone = c.enabled ? stateClass(c.state) : "none";
  const jenkins = latest && c.kind === "jenkins" && latest.data && latest.data.jobs
    ? Object.entries(latest.data.jobs).map(([n, j]) => [`Job ${n}`,
      `last ${j.last_result || "none"} (#${j.last_completed ?? "-"}), last success #${j.last_success ?? "-"}${j.building ? ", building" : ""}`])
    : [];
  const actions = [
    action("Run now", async () => { await api(`/api/v1/checks/${id}/run`, { body: {} }); navigate(location.hash); }),
    action(c.enabled ? "Disable" : "Enable", async () => { await api(`/api/v1/checks/${id}`, { method: "PATCH", body: { enabled: !c.enabled } }); navigate(location.hash); },
      { cls: "small ghost" }),
    action("Remove", async () => { await api(`/api/v1/checks/${id}`, { method: "DELETE" }); navigate("#/services"); },
      { cls: "small danger", confirmText: `Remove check ${c.name} with its results and events?` }),
  ];
  const head = pageHead(`${c.kind} check`, c.name, c.target, badge(c.enabled ? c.state : "PAUSED"), ...actions);
  head.classList.add(`tone-${tone}`);
  const strip = el("div", { class: "strip", "aria-label": "Recent results, oldest first" },
    ...results.slice(-40).map((r) => el("i", { class: `r-${r.outcome}`, title: `${new Date(r.at).toLocaleString()}: ${r.outcome} ${r.observed}` })));
  const warnMs = c.params && c.params.latency_warn_ms;
  return el("div", {},
    el("a", { class: "back", href: "#/services" }, icon("back"), "All services"),
    head,
    el("div", { class: "grid grid-4" },
      card("Status", "services", {},
        el("div", { class: `big lvl-${tone}`, text: c.enabled ? WORD[c.state] || c.state : "PAUSED" }),
        el("div", { class: "big-label", text: latest ? `checked ${ago(latest.at)}` : "not run yet" }),
        latest ? el("p", { class: "observed", text: latest.observed }) : null,
        latest ? el("p", { class: "sub", text: `expected: ${latest.expected}${latest.error ? ` \u00B7 error: ${latest.error}` : ""}` }) : null),
      card("Latency", "latency", {},
        el("div", { class: "big", text: latest && num(latest.latency_ms) ? ms(latest.latency_ms) : "-" }),
        el("div", { class: "big-label", text: "last result" }),
        kv([["Average", latencies.length ? ms(latencies.reduce((a, b) => a + b, 0) / latencies.length) : null],
          ["Max", latencies.length ? ms(Math.max(...latencies)) : null], ["Warns above", num(warnMs) ? ms(warnMs) : null]])),
      card("Answered", "check", {},
        el("div", { class: "big", text: results.length ? `${Math.round((100 * passed) / results.length)}%` : "-" }),
        el("div", { class: "big-label", text: `of the last ${results.length} runs` }),
        strip, el("div", { class: "strip-legend" }, el("span", { text: "older" }), el("span", { text: "now" }))),
      card("Definition", "admin", {}, kv([["Every", `${c.interval_s} s`], ["Timeout", `${c.timeout_s} s`], ["Enabled", c.enabled ? "yes" : "no"],
        ["Last run", ago(c.last_run_at)], ...params, ...jenkins]), runsOn(c, hosts))),
    ...latencyChart(c, results, trends, rerender),
    investigationCard(investigation, { check_id: c.id }, rerender, { cls: "spaced" }),
    el("div", { class: "grid" },
      card("Recent results", "processes", { note: "newest first" },
        results.length ? table(null, results.slice(-15).reverse().map((r) => row(null, td(ago(r.at)), td(badge(r.outcome)),
          td(r.observed), td(ms(r.latency_ms), "num"))), "events") : el("p", { class: "muted", text: "None." })),
      card("Events", "clock", {},
        c.events.length ? table(null, c.events.map((e) => row(null, td(ago(e.at)), td(e.event),
          td(e.from && e.to ? `${e.from} -> ${e.to}` : "", "sub"))), "events") : el("p", { class: "muted", text: "None." }))));
}

export async function render([id], rerender) {
  if (id) {
    const path = encodeURIComponent(id);
    const [one, hosts, trends, investigations] = await settle([api(`/api/v1/checks/${path}?limit=180`), api("/api/v1/hosts"),
      api(`/api/v1/checks/${path}/trends?days=${latencyDays || 7}`), api(`/api/v1/investigations?subject_kind=check&subject_id=${path}&limit=1`)]);
    return one.ok ? detail(one.value, hosts.ok ? hosts.value.hosts : [], trends.ok ? trends.value : null,
      investigations.ok ? investigations.value.investigations[0] : null, rerender)
      : el("div", {}, el("a", { class: "back", href: "#/services" }, icon("back"), "All services"), errorBox(one.error, "the check"));
  }
  const [checks, settings, hosts] = await settle([api("/api/v1/checks"), api("/api/v1/admin/settings"), api("/api/v1/hosts")]);
  const allowlist = settings.ok ? settings.value.allowlist : "(unknown)";
  return listPage(checks, allowlist, hosts.ok ? hosts.value.hosts : []);
}
