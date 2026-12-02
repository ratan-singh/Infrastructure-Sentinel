// Overview: the whole lab at a glance. A headline verdict, counts, what needs attention, every host as a live card,
// every service as a status tile, readiness, forecasts (S8), Sentinel's own health and "Ask Sentinel".
import { icon } from "./icons.js";
import { ago, api, badge, card, el, empty, errorBox, pageHead, settle, stateClass, worstFirst } from "./ui.js";
import { askPanel } from "./view-ai.js";
import { hostCard } from "./view-hosts.js";
import { risksCard } from "./view-insights.js";
import { serviceTile } from "./view-services.js";

function stat(label, value, sub, tone, href) {
  const body = [el("div", { class: "stat-label", text: label }),
    el("div", { class: `stat-value${typeof value === "string" && value.length > 3 ? " stat-word" : ""}`, text: String(value) }),
    el("div", { class: "stat-sub", text: sub })];
  return href ? el("a", { class: `stat tone-${tone}`, href }, ...body) : el("div", { class: `stat tone-${tone}` }, ...body);
}

function attentionRow(level, iconName, title, detail, right, href) {
  return el("a", { class: `status-row lvl-${level}`, href },
    el("span", { class: "row-icon" }, icon(iconName)),
    el("div", { class: "row-main" }, el("div", { class: "row-name" }, title), el("div", { class: "row-detail", text: detail })),
    el("div", { class: "row-right", text: right }));
}

const VERDICT_TONE = { READY: "ok", READY_WITH_WARNINGS: "warn", NOT_READY: "crit", UNKNOWN: "none" };
const VERDICT_WORD = { READY: "Ready", READY_WITH_WARNINGS: "Warnings", NOT_READY: "Not ready", UNKNOWN: "Unknown" };
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

export async function render(_, rerender) {
  const [self, hosts, checks, incidents, readiness, ai, risks] = await settle([
    api("/api/v1/status/self"), api("/api/v1/hosts"), api("/api/v1/checks"),
    api("/api/v1/incidents?status=active&limit=50"), api("/api/v1/readiness/profiles"), api("/api/v1/ai/status"),
    api("/api/v1/risks"),
  ]);
  const hostList = hosts.ok ? worstFirst(hosts.value.hosts.filter((h) => h.enabled)) : [];
  const limits = hosts.ok ? hosts.value.limits || {} : {};
  const checkList = checks.ok ? checks.value.checks.filter((c) => c.enabled) : [];
  const open = incidents.ok ? incidents.value.incidents : [];
  const items = [...hostList, ...checkList];
  const count = (...states) => items.filter((i) => states.includes(i.state)).length;
  const healthy = count("HEALTHY"), attention = count("DEGRADED", "CRITICAL"), dark = count("OFFLINE", "UNKNOWN");
  const critical = open.filter((i) => i.severity === "CRITICAL");
  const complete = hosts.ok && checks.ok && incidents.ok;
  const selfState = self.ok ? self.value.state : "UNKNOWN";

  let tone = "ok", title = "All systems operational";
  if (!complete) { tone = "none"; title = "Partly unknown: some data could not be loaded"; }
  else if (critical.length || count("CRITICAL", "OFFLINE")) {
    const n = Math.max(critical.length, count("CRITICAL", "OFFLINE"));
    tone = "crit"; title = `${n} critical problem${n === 1 ? "" : "s"} in the lab`;
  } else if (attention || open.length) {
    const n = Math.max(attention, open.length);
    tone = "warn"; title = `${n} system${n === 1 ? " needs" : "s need"} attention`;
  } else if (dark) { tone = "none"; title = `${dark} system${dark === 1 ? "" : "s"} without current data`; }
  else if (!items.length) { tone = "none"; title = "Nothing monitored yet"; }

  const head = pageHead("Lab overview", title,
    `${hostList.length} host${hostList.length === 1 ? "" : "s"} and ${checkList.length} service${checkList.length === 1 ? "" : "s"} monitored · ${open.length} open incident${open.length === 1 ? "" : "s"} · updates every 15 s`,
    el("span", { class: `badge s-${selfState}`, title: "Sentinel's own health", text: `Sentinel ${selfState.toLowerCase()}` }));
  head.classList.add(`tone-${tone}`);

  const profiles = readiness.ok ? readiness.value.profiles : [];
  const firstVerdict = profiles.find((p) => p.last_verdict);
  const stats = el("section", { class: "stats", "aria-label": "Summary" },
    stat("Systems", complete ? items.length : "?", `${plural(hostList.length, "host")}, ${plural(checkList.length, "service")}`, "none", "#/hosts"),
    stat("Healthy", complete ? healthy : "?", "with current, good evidence", "ok"),
    stat("Attention", complete ? attention : "?", "degraded or critical", attention ? (count("CRITICAL") ? "crit" : "warn") : "none"),
    stat("No data", complete ? dark : "?", "offline or unknown", dark ? (count("OFFLINE") ? "crit" : "none") : "none"),
    stat("Open incidents", incidents.ok ? open.length : "?", critical.length ? `${critical.length} critical` : "none critical", critical.length ? "crit" : open.length ? "warn" : "ok", "#/incidents"),
    stat("Readiness", firstVerdict ? VERDICT_WORD[firstVerdict.last_verdict] || firstVerdict.last_verdict : "-", firstVerdict ? firstVerdict.title : "no profile run yet",
      firstVerdict ? VERDICT_TONE[firstVerdict.last_verdict] || "none" : "none", "#/readiness"));

  const covered = new Set(open.map((i) => i.resource.id));
  const rows = [
    ...open.map((i) => attentionRow(i.severity === "CRITICAL" ? "crit" : "warn", "incidents", el("span", {}, badge(i.severity), " ", i.title),
      i.summary, i.acknowledged ? `acknowledged by ${i.acknowledged_by}` : `not acknowledged · ${ago(i.started_at)}`, `#/incidents/${i.id}`)),
    ...hostList.filter((h) => h.state !== "HEALTHY" && !covered.has(h.id)).map((h) => attentionRow(stateClass(h.state), "hosts",
      el("span", {}, badge(h.state), " ", h.name), (h.reasons || []).map((r) => `${r.check} ${r.observed}`).join("; ") || "host", `no incident (yet) · ${ago(h.state_since)}`, `#/hosts/${h.id}`)),
    ...checkList.filter((c) => c.state !== "HEALTHY" && !covered.has(c.id)).map((c) => attentionRow(stateClass(c.state), "services",
      el("span", {}, badge(c.state), " ", c.name), c.latest ? c.latest.observed : "not run yet", `no incident (yet) · ${ago(c.state_since)}`, `#/services/${c.id}`)),
  ];
  const attentionCard = card("Needs attention", "alert", { note: rows.length ? `${rows.length} item${rows.length === 1 ? "" : "s"}` : "" },
    rows.length ? el("div", { class: "status-list" }, ...rows)
      : empty(complete ? "Nothing: every monitored host and service is healthy." : "Partly unknown: some data could not be loaded."));

  const readinessCard = card("Readiness", "readiness", { actions: el("a", { class: "button small ghost", href: "#/readiness", text: "All profiles" }) },
    readiness.ok ? (profiles.length ? el("div", { class: "status-list" }, ...profiles.map((p) => attentionRow(
      VERDICT_TONE[p.last_verdict] || "none", "readiness", el("span", {}, p.title, " ", p.last_verdict ? badge(p.last_verdict) : el("span", { class: "muted", text: "never run" })),
      `${p.requirements} requirement${p.requirements === 1 ? "" : "s"} · ${p.schedule_every_s ? "scheduled" : "on demand"}`, ago(p.last_evaluated_at), `#/readiness/${encodeURIComponent(p.name)}`)))
      : empty("No readiness profiles yet.")) : errorBox(readiness.error, "readiness"));

  const selfCard = card("Sentinel itself", "shield", { actions: el("a", { class: "button small ghost", href: "#/admin", text: "Admin" }) },
    self.ok ? el("div", { class: "status-list" }, ...self.value.components.map((c) => el("div", { class: `status-row lvl-${stateClass(c.state)}` },
      el("span", { class: "row-icon" }, icon(c.name === "database" ? "storage" : c.name === "scheduler" ? "clock" : c.name === "notifications" ? "notifications" : "admin")),
      el("div", { class: "row-main" }, el("div", { class: "row-name" }, c.name), el("div", { class: "row-detail", text: c.detail })),
      el("div", { class: "row-right" }, badge(c.state))))) : errorBox(self.error, "self-health"));

  return el("div", {}, head, stats, attentionCard,
    el("div", { class: "section-title" }, el("h2", { text: "Hosts" }), el("span", { class: "count-pill", text: `${hostList.length} monitored` }),
      el("a", { href: "#/hosts", text: "All hosts →" })),
    hosts.ok ? (hostList.length ? el("div", { class: "fleet" }, ...hostList.map((h) => hostCard(h, limits)))
      : empty("No hosts yet: add one on the Hosts page, then install the Node Agent on it.")) : errorBox(hosts.error, "hosts"),
    el("div", { class: "section-title" }, el("h2", { text: "Services" }), el("span", { class: "count-pill", text: `${checkList.length} checked` }),
      el("a", { href: "#/services", text: "All services →" })),
    checks.ok ? (checkList.length ? el("div", { class: "svc-grid" }, ...checkList.map(serviceTile))
      : empty("No service checks yet.")) : errorBox(checks.error, "services"),
    el("div", { class: "section-title" }, el("h2", { text: "Readiness, forecasts and Sentinel" })),
    el("div", { class: "grid grid-3 grid-top" }, readinessCard, risksCard(risks), selfCard),
    askPanel(ai.ok ? ai.value : null, rerender));
}
