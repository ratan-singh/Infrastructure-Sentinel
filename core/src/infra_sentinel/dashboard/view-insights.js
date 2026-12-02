// S8 (ADR-0018), shared by the incident, host, service and overview pages: forecasts, the probable cause and related
// incidents, suggested fixes, and read-only investigations. Suggested fixes are text to copy: Sentinel never runs them.
import { icon } from "./icons.js";
import { action, ago, api, card, el, empty, num } from "./ui.js";

// --- Forecasts -------------------------------------------------------------------------------------------------------

function days(d) {
  if (!num(d)) return null;
  return d < 1 ? `${Math.max(1, Math.round(d * 24))} h` : `${d < 10 ? d.toFixed(1) : Math.round(d)} d`;
}

function riskIcon(metric) {
  return metric.startsWith("disk") || metric.startsWith("inodes") ? "disk" : metric === "memory" ? "memory" : metric === "swap" ? "swap" : "load";
}

// Sentinel's own level for a forecast (warn: critical within the warning horizon; watch: within the watch horizon).
export function riskTone(r) { return !r.computable ? "none" : r.level === "warn" ? "warn" : r.level === "watch" ? "watch" : "ok"; }

function riskRight(r) {
  if (!r.computable) return "learning";
  if (num(r.value) && num(r.crit) && r.value >= r.crit) return "critical now";
  if (r.level !== "ok" && num(r.eta_crit_days)) return `${Math.round(r.crit)}% in ~${days(r.eta_crit_days)}`;
  return r.steady ? "rising slowly" : "steady";
}

export function riskRows(risks, { withHost = false } = {}) {
  return el("div", { class: "status-list" }, ...risks.map((r) => {
    const tone = riskTone(r);
    const name = withHost && r.host ? `${r.host}: ${r.label || r.metric}` : r.label || r.metric;
    const row = el(withHost ? "a" : "div", { class: `status-row lvl-${tone === "watch" ? "warn" : tone}`, href: withHost ? `#/hosts/${r.host_id}` : null },
      el("span", { class: "row-icon" }, icon(riskIcon(r.metric))),
      el("div", { class: "row-main" }, el("div", { class: "row-name" }, name,
        tone === "warn" ? el("span", { class: "badge s-WARNING", text: "soon" }) : tone === "watch" ? el("span", { class: "badge s-PENDING", text: "watch" }) : null),
      el("div", { class: "row-detail", text: r.summary || "", title: r.summary || "" })),
      el("div", { class: "row-right", text: riskRight(r) }));
    return row;
  }));
}

export function forecastCard(risks, policyNote) {
  const shown = [...risks].sort((a, b) => ["warn", "watch", "ok"].indexOf(a.level) - ["warn", "watch", "ok"].indexOf(b.level));
  const learning = risks.length && risks.every((r) => !r.computable);
  return card("Forecasts", "trend", { note: policyNote || "from hourly data, refreshed every 10 min" },
    !risks.length ? empty("No forecast yet: they start once the agent has reported for a while.")
      : el("div", {}, riskRows(shown),
        learning ? el("p", { class: "sub", text: "Learning: a forecast needs 2 days of steady hourly data before it says anything." }) : null));
}

// The overview's card: what is heading for a critical level, and how many forecasts are steady.
export function risksCard(result) {
  if (!result.ok) return card("Forecasts", "trend", {}, empty("Forecasts could not be loaded."));
  const all = result.value.risks || [];
  const ahead = all.filter((r) => r.computable && r.level !== "ok");
  const steady = all.filter((r) => r.computable && r.level === "ok").length;
  const learning = all.filter((r) => !r.computable).length;
  const note = [steady ? `${steady} steady` : null, learning ? `${learning} learning` : null].filter(Boolean).join(" · ");
  // Only forecasts with enough data may say that nothing is heading for trouble (no evidence is not good news).
  return card("Forecasts", "trend", { note },
    ahead.length ? riskRows(ahead, { withHost: true })
      : empty(!all.length ? "No forecast yet: they need 2 days of hourly data."
        : steady ? `No disk, memory or swap is heading for a critical level${learning ? ` (${learning} still learning)` : ""}.`
          : "Learning: forecasts need 2 days of hourly data before they say anything."));
}

// --- Probable cause and related incidents -----------------------------------------------------------------------------

export function causeBlock(i) {
  const related = (i.related || []).filter((r) => r.kind !== "cause");
  const cause = (i.related || []).find((r) => r.kind === "cause");
  if (!i.cause && !related.length) return null;
  return el("div", { class: "insight" },
    i.cause ? el("div", { class: "callout lvl-warn" }, el("span", { class: "callout-icon" }, icon("link")),
      el("div", {}, el("div", { class: "callout-title", text: "Probable cause" }), el("div", { text: i.cause }),
        cause && cause.incident_id ? el("a", { href: `#/incidents/${cause.incident_id}`, text: "Open that incident →" }) : null)) : null,
    related.length ? el("div", { class: "related" }, el("h3", { text: "Related incidents" }),
      el("ul", { class: "reasons" }, ...related.map((r) => el("li", {},
        el("span", { class: "badge s-UNKNOWN", text: { effect: "caused by this", together: "same time", related: "same host" }[r.kind] || r.kind }), " ",
        r.incident_id ? el("a", { href: `#/incidents/${r.incident_id}`, text: r.text }) : r.text)))) : null,
    el("p", { class: "sub", text: "Correlation is a hint from Sentinel's rules (network, host dependency, same host, same time); it never hides an incident or a notification." }));
}

// --- Suggested fixes ---------------------------------------------------------------------------------------------------

async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return; }
  const area = el("textarea", { readonly: true, class: "copy-buffer" });
  area.value = text;
  document.body.append(area);
  area.select();
  try { document.execCommand("copy"); } finally { area.remove(); }
}

export function copyButton(text) {
  const button = el("button", { type: "button", class: "small ghost copy", text: "Copy", title: "Copy the command" });
  button.addEventListener("click", async (e) => {
    e.stopPropagation();
    try { await copyText(text); button.textContent = "Copied"; }
    catch { button.textContent = "Select and copy"; }
    setTimeout(() => { button.textContent = "Copy"; }, 1600);
  });
  return button;
}

export function proposalsBlock(proposals) {
  if (!proposals || !proposals.length) return null;
  return el("div", { class: "fixes" },
    el("h3", { text: "Suggested fixes" }),
    ...proposals.map((p) => el("div", { class: "fix" },
      el("div", { class: "fix-head" }, el("span", { class: "fix-icon" }, icon("wrench")),
        el("div", {}, el("div", { class: "fix-title", text: p.title }), el("div", { class: "sub", text: p.why }))),
      el("ol", { class: "fix-steps" }, ...p.steps.map((s) => el("li", {},
        el("div", { class: "fix-meta" }, el("span", { class: "fix-where", text: s.where }),
          s.command ? el("span", { class: `badge ${s.changes ? "s-WARNING" : "s-HEALTHY"}`, text: s.changes ? "changes the host" : "read-only" }) : null),
        el("div", { class: "fix-text", text: s.text }),
        s.command ? el("div", { class: "cmd" }, el("code", { text: s.command }), copyButton(s.command)) : null))))),
    el("p", { class: "sub", text: "Sentinel never runs these. Read each step, then run it yourself where it says; steps marked \"changes the host\" restart or delete something." }));
}

// --- Investigations ------------------------------------------------------------------------------------------------

const STEP_BADGE = { ok: ["s-HEALTHY", "ok"], fail: ["s-FAIL", "failed"], warn: ["s-WARNING", "warn"], info: ["s-UNKNOWN", "info"] };

function investigationView(inv) {
  return el("div", { class: "investigation" },
    el("div", { class: "inv-summary" }, el("strong", { text: inv.summary })),
    el("div", { class: "sub", text: `ran ${ago(inv.created_at)} by ${inv.actor}${num(inv.duration_ms) ? ` in ${(inv.duration_ms / 1000).toFixed(1)} s` : ""}` }),
    el("ol", { class: "inv-steps" }, ...(inv.steps || []).map((s) => {
      const [cls, word] = STEP_BADGE[s.status] || STEP_BADGE.info;
      return el("li", {}, el("span", { class: `badge ${cls}`, text: word }),
        el("div", {}, el("div", { class: "inv-title", text: s.title }), el("div", { class: "sub", text: s.finding })));
    })));
}

// subject: {incident_id} | {check_id} | {host_id}. Runs on request only; read-only, and probes only allowlisted targets.
export function investigationCard(latest, subject, rerender, { cls = "" } = {}) {
  const run = action("Investigate", async () => { await api("/api/v1/investigations", { body: subject }); rerender(); },
    { cls: "small", title: "Re-run the check, ping and connect to its target, look at its host, latency and recent changes" });
  return card("Investigation", "search", { cls, actions: run },
    latest ? investigationView(latest)
      : empty("Not investigated yet. \"Investigate\" re-runs the check, pings and connects to its target (allowlisted addresses only), and reads Sentinel's own data. Nothing on any host is changed."));
}
