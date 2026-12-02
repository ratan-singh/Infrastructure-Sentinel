// Incidents: open first, then recent; detail with the probable cause, evidence, suggested fixes, timeline, deliveries,
// acknowledgement, and a read-only investigation (S8).
import { action, ago, api, badge, duration, el, empty, errorBox, fact, form, orError, pageHead, panel, row, settle, table, td } from "./ui.js";
import { subjectPanel } from "./view-ai.js";
import { causeBlock, investigationCard, proposalsBlock } from "./view-insights.js";

export async function acknowledge(id, note) {
  await api(`/api/v1/incidents/${encodeURIComponent(id)}/ack`, { body: note ? { note } : {} });
}

function list(incidents, selected, rerender) {
  if (!incidents.length) return empty("No incidents. A problem that lasts (60 s critical, 5 min warning by default) opens one here.");
  return table(["Severity", "Incident", "Status", "Duration", ""], incidents.map((i) => {
    const tr = row(() => { location.hash = `#/incidents/${i.id}`; },
      td(badge(i.severity)),
      td(el("div", {}, el("div", { text: i.title }), el("div", { class: "sub", text: i.summary }))),
      td(el("div", {}, badge(i.status), i.reopen_count ? el("div", { class: "sub", text: `reopened ${i.reopen_count}x` }) : null)),
      td(i.status === "ACTIVE" ? `for ${duration(i.duration_s)}` : `${duration(i.duration_s)}, resolved ${ago(i.resolved_at)}`),
      td(i.status === "ACTIVE" && !i.acknowledged ? action("Acknowledge", async () => { await acknowledge(i.id); rerender(); })
        : el("span", { class: "sub", text: i.acknowledged ? `acked by ${i.acknowledged_by}` : "" })));
    if (i.id === selected) tr.classList.add("selected");
    if (i.status === "RESOLVED") tr.classList.add("resolved");
    return tr;
  }));
}

function detail(i, rerender) {
  const evidence = i.evidence || {};
  const reasons = (evidence.reasons || []).map((r) => el("li", {}, badge(r.level), " ", el("strong", { text: r.check }),
    el("span", { class: "muted", text: `  observed ${r.observed}, expected ${r.expected}` })));
  if (evidence.latest) reasons.push(el("li", {}, badge(evidence.latest.outcome), " ", el("strong", { text: evidence.latest.observed }),
    el("span", { class: "muted", text: `  expected ${evidence.latest.expected} (${ago(evidence.latest.at)})` })));
  const ack = i.status === "ACTIVE" && !i.acknowledged
    ? form([{ name: "note", label: "Acknowledge, with an optional note", placeholder: "e.g. rebooting the Pi" }],
      async (v) => { await acknowledge(i.id, v.note); rerender(); }, { submitLabel: "Acknowledge" })
    : null;
  return panel(i.title, { actions: [badge(i.severity), " ", badge(i.status)] },
    el("p", { text: i.summary }), causeBlock(i), ack,
    el("h3", { text: "Facts" }),
    el("div", { class: "facts" },
      fact("Resource", `${i.resource.name} (${i.resource.kind})`), fact("Current state", i.current_state),
      fact("Condition began", `${ago(i.started_at)} (${new Date(i.started_at).toLocaleString()})`),
      fact("Opened", ago(i.opened_at)), fact("Last seen", ago(i.last_observed_at)), fact("Duration", duration(i.duration_s)),
      fact("Acknowledged", i.acknowledged ? `${ago(i.acknowledged_at)} by ${i.acknowledged_by}${i.ack_note ? `: ${i.ack_note}` : ""}` : "no"),
      fact("Resolution", i.resolution || "-"), fact("Reopened", `${i.reopen_count} time(s)`)),
    reasons.length ? el("h3", { text: "Evidence" }) : null,
    reasons.length ? el("ul", { class: "reasons" }, ...reasons) : null,
    proposalsBlock(i.proposals),
    el("h3", { text: "Timeline" }),
    table(null, i.events.map((e) => row(null, td(ago(e.at)), td(e.event),
      td(e.detail.note || e.detail.resolution || e.detail.summary || "", "sub"))), "events"),
    el("h3", { text: "Notifications" }),
    i.notifications.length ? table(null, i.notifications.map((m) => row(null, td(ago(m.created_at)), td(m.channel), td(m.event),
      td(badge(m.status)), td(m.error || m.reason || "", "sub"))), "events")
      : el("p", { class: "muted", text: "None (no channel, or routed away by severity)." }));
}

export async function render([id], rerender) {
  const path = id ? encodeURIComponent(id) : null;
  const [incidents, one, ai] = await settle([api("/api/v1/incidents?limit=60"),
    id ? api(`/api/v1/incidents/${path}`) : Promise.resolve(null),
    id ? api(`/api/v1/ai/incidents/${path}`) : Promise.resolve(null)]);
  const open = incidents.ok ? incidents.value.incidents.filter((i) => i.status === "ACTIVE").length : 0;
  const critical = incidents.ok ? incidents.value.incidents.filter((i) => i.status === "ACTIVE" && i.severity === "CRITICAL").length : 0;
  const unacked = incidents.ok ? incidents.value.incidents.filter((i) => i.status === "ACTIVE" && !i.acknowledged).length : 0;
  const head = pageHead("Incidents", open ? `${open} open incident${open === 1 ? "" : "s"}` : "No open incidents",
    incidents.ok ? `${critical} critical \u00B7 ${unacked} not acknowledged \u00B7 a problem opens an incident only once it lasts (60 s critical, 5 min warning)` : "");
  head.classList.add(`tone-${critical ? "crit" : open ? "warn" : "ok"}`);
  return el("div", {}, id ? null : head,
    panel("All incidents", { note: incidents.ok ? `${open} open` : "" }, orError(incidents, "incidents", (r) => list(r.incidents, id, rerender))),
    id ? (one.ok ? detail(one.value, rerender) : errorBox(one.error, "the incident")) : null,
    id && one.ok ? investigationCard((one.value.investigations || [])[0], { incident_id: id }, rerender, { cls: "spaced" }) : null,
    id && one.ok ? subjectPanel("AI explanation", `incident:${id}`, ai.ok ? ai.value : null, `/api/v1/ai/incidents/${path}/explain`, rerender) : null);
}
