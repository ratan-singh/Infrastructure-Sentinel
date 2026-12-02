// Admin: who am I, API tokens, boards (pairing codes, ADR-0023), backups (create / restore), storage and retention,
// settings, audit trail, Sentinel's self-health. Everything needed to run and debug Sentinel without a shell (ADR-0013).
import { action, ago, api, badge, bytes, countdown, duration, el, empty, form, navigate, orError, pageHead, panel, row, settle,
  shownOnce, table, td, view } from "./ui.js";
import { adminPanel } from "./view-ai.js";

let issued = null; // a newly created API token, shown once
let pairing = null; // a new pairing code, shown once: the API reply plus `deadline` (ms, this browser's clock)

const deadlineOf = (record) => Date.now() + record.expires_in_s * 1000;

function tokens(list, showRevoked) {
  const visible = list.filter((t) => showRevoked || t.active);
  return table(["Name", "Scope", "Created", "Last used", "Status", ""], visible.map((t) => row(null,
    td(el("div", {}, el("div", { text: t.name }), el("div", { class: "sub", text: t.id + (t.current ? " (this session)" : "") }))),
    td(t.scope + (t.host_id ? ` (host ${t.host_id})` : "")), td(ago(t.created_at)), td(ago(t.last_used_at)),
    td(t.active ? badge("VALID") : el("span", { class: "sub", text: `revoked ${ago(t.revoked_at)} by ${t.revoked_by}` })),
    td(t.active && t.scope !== "agent" ? action("Revoke", async () => {
      const r = await api(`/api/v1/tokens/${encodeURIComponent(t.id)}/revoke`, { body: {} });
      if (!r.signed_out) navigate(location.hash);
    }, { cls: "small danger", confirmText: t.current
      ? "Revoke the token this dashboard is using? You will be signed out."
      : `Revoke token ${t.name}? Anything using it stops working immediately.` }) : null))));
}

function tokenForm() {
  return form([
    { name: "name", label: "Name", required: true, placeholder: "mosaico-board" },
    { name: "scope", label: "Scope", type: "select", options: [["device", "device (the board: summary only)"], ["admin", "admin (dashboard, API)"]], value: "device" },
  ], async (v) => {
    const r = await api("/api/v1/tokens", { body: { name: v.name, scope: v.scope || "device" } });
    issued = r;
    navigate(location.hash);
  }, { submitLabel: "Create token" });
}

// --- Boards: pair a board running the Sentinel console with a one-time code (ADR-0023) ---------------------------

// The new code, large, with its countdown and the two Vibe Mode keys to set. `unused` (ids still unused, or null when
// the list did not load) tells whether the board has used it meanwhile.
function pairBox(p, unused) {
  const left = p.deadline - Date.now();
  const used = unused !== null && !unused.has(p.record.id) && left > 0;
  const status = el("span", { class: "sub" });
  const copy = el("button", { type: "button", class: "small", text: "Copy code", onclick: async () => {
    try { await navigator.clipboard.writeText(p.code); status.textContent = "copied"; }
    catch { status.textContent = "select the code and copy it"; }
  } });
  const value = (text) => el("code", { text });
  return el("div", { class: "once pair-once" },
    el("strong", { text: `Pairing code for board "${p.record.name}"` }),
    el("div", { class: "pair-code", text: p.code, "aria-label": "pairing code" }),
    used
      ? el("p", { class: "ok-text", text: "Used: the board is paired. Its device token is listed under API tokens." })
      : el("p", { class: "warn-text" }, "Works once. Time left: ", countdown(p.deadline),
        ". Shown only now: Sentinel keeps only its hash (an expired code needs a new one)."),
    used ? null : el("ol", { class: "pair-steps" },
      el("li", { text: "On the board, open Vibe Mode > Settings > Shared information." }),
      el("li", {}, "Set ", value("sentinel_server"), " to ", value(p.server), " (this server's address, as the board reaches it)."),
      el("li", {}, "Set ", value("sentinel_code"), " to ", value(p.code), "."),
      el("li", { text: "Start the Sentinel console: it exchanges the code for its own device token." })),
    el("div", { class: "actions" }, used ? null : copy, status,
      el("button", { type: "button", class: "small ghost", text: "Done, hide it", onclick: () => { pairing = null; navigate(location.hash); } })));
}

function pairCodes(codes) {
  if (!codes.length) return empty("No unused pairing codes.");
  return table(["Board", "Code id", "Created", "Expires in", ""], codes.map((c) => row(null,
    td(c.name), td(c.id, "sub"), td(el("div", {}, el("div", { text: ago(c.created_at) }), el("div", { class: "sub", text: `by ${c.created_by}` }))),
    td(countdown(deadlineOf(c))),
    td(action("Cancel", async () => {
      await api(`/api/v1/device/pair-codes/${encodeURIComponent(c.id)}/cancel`, { body: {} });
      if (pairing && pairing.record.id === c.id) pairing = null;
      navigate(location.hash);
    }, { cls: "small danger", confirmText: `Cancel the pairing code for ${c.name}? A board that has not used it yet can no longer pair with it.` })))));
}

function pairForm() {
  return form([
    { name: "board", label: "Board name", required: true, placeholder: "lab-board", hint: "its device token gets this name" },
    { name: "minutes", label: "Minutes", type: "number", min: 1, max: 60, step: 1, placeholder: "10", hint: "how long the code works: 1-60, default 10" },
  ], async (v) => {
    const body = { name: v.board };
    if (v.minutes !== undefined) body.ttl_min = v.minutes;
    const r = await api("/api/v1/device/pair-codes", { body });
    pairing = { ...r, deadline: deadlineOf(r.record) };
    navigate(location.hash);
  }, { submitLabel: "Create pairing code" });
}

function boards(pc) {
  const unused = pc.ok ? new Set(pc.value.codes.map((c) => c.id)) : null;
  return panel("Boards", { note: "the Sentinel console IDEA pairs with a one-time code" },
    pairing ? pairBox(pairing, unused) : null,
    el("h3", { text: "Unused pairing codes" }),
    orError(pc, "pairing codes", (x) => pairCodes(x.codes)),
    el("h3", { text: "Pair a board" }), pairForm(),
    el("p", { class: "sub", text: "A code works once, for 1-60 minutes, and at most 5 unused codes exist at a time. The board's token is an ordinary device token: revoke it under API tokens. Boards running Mosaico Claw keep using the deploy tool." }));
}

function backups(b) {
  const rows = b.backups.map((x) => row(null, td(x.name), td(ago(x.created_at)), td(x.label), td(bytes(x.size_bytes), "num"),
    td(action("Restore", async () => {
      const typed = window.prompt(`Restore ${x.name}?\n\nThe current database is backed up first (restore that to undo). Hosts, checks, incidents and tokens become what they were then; a token created later (perhaps this one) stops working.\n\nType the backup name to confirm:`);
      if (typed === null) return;
      if (typed.trim() !== x.name) { window.alert("The name did not match; nothing was restored."); return; }
      const r = await api(`/api/v1/admin/backups/${encodeURIComponent(x.name)}/restore`, { body: { confirm: x.name } });
      window.alert(`Restored ${r.restored}. The previous state is saved as ${r.safety_backup}.${r.migrated.length ? ` Migrated: ${r.migrated.join(", ")}.` : ""}`);
      navigate(location.hash);
    }, { cls: "small danger" }))));
  return el("div", {},
    el("div", { class: "actions" }, action("Back up now", async () => { await api("/api/v1/admin/backups", { body: {} }); navigate(location.hash); })),
    rows.length ? table(["Backup", "Made", "Why", "Size", ""], rows) : empty("No backups yet."),
    el("p", { class: "sub", text: `The newest ${b.keep} are kept. Automatic backups are made before every schema migration and every restore.` }));
}

function storage(s) {
  return el("div", {},
    el("div", { class: "facts" },
      el("div", {}, el("span", { text: "Database" }), bytes(s.database_bytes)),
      el("div", {}, el("span", { text: "Backups" }), `${s.backups.count} (${bytes(s.backups.bytes)})`),
      el("div", {}, el("span", { text: "Metrics and results kept" }), `${s.retention.metrics_days} days`),
      el("div", {}, el("span", { text: "Events and incidents kept" }), `${s.retention.events_days} days`),
      el("div", {}, el("span", { text: "Retention last ran" }), ago(s.retention.last_run_at))),
    el("h3", { text: "Rows" }),
    el("div", { class: "facts" }, ...Object.entries(s.rows).map(([t, n]) => el("div", {}, el("span", { text: t }), n < 0 ? "-" : String(n)))));
}

function settings(s) {
  return el("div", {},
    el("p", { class: "sub", text: s.note }),
    table(["Setting", "Value"], Object.entries(s.settings).map(([k, v]) => row(null, td(k), td(v, "sub")))));
}

function audit(events) {
  return events.length ? table(["When", "Who", "What", "Subject"], events.map((e) => row(null, td(ago(e.at)), td(e.actor),
    td(e.event), td(e.ref || "", "sub")))) : empty("No audit events.");
}

function selfHealth(s) {
  return el("div", {},
    table(["Component", "State", "Detail"], s.components.map((c) => row(null, td(c.name), td(badge(c.state)), td(c.detail)))),
    el("p", { class: "sub", text: `Version ${s.version}, up ${duration(s.uptime_s)}, checked ${ago(s.checked_at)}.` }));
}

export async function render([section]) {
  const showRevoked = section === "revoked";
  const [me, tok, bk, st, set, au, self, aiStatus, aiHistory, pc] = await settle([api("/api/v1/auth/whoami"),
    api(`/api/v1/tokens?include_revoked=${showRevoked}`), api("/api/v1/admin/backups"), api("/api/v1/admin/storage"),
    api("/api/v1/admin/settings"), api("/api/v1/admin/audit?limit=100"), api("/api/v1/status/self"),
    api("/api/v1/ai/status"), api("/api/v1/ai/history?limit=20"), api("/api/v1/device/pair-codes")]);
  const once = issued ? panel("New token", {}, shownOnce(`${issued.record.scope} token "${issued.record.name}"`, issued.token,
    el("div", { class: "actions" }, el("button", { type: "button", class: "small ghost", text: "Done, hide it",
      onclick: () => { issued = null; view.dirty = false; navigate(location.hash); } })))) : null;
  if (issued) view.dirty = true;
  return el("div", {}, pageHead("Administration", "Admin", "Tokens, boards, backups and restore, storage, settings, the audit trail and AI diagnostics."), once,
    panel("Sentinel itself", {}, orError(self, "self-health", selfHealth)),
    panel("API tokens", { note: me.ok ? `signed in as ${me.value.name} (${me.value.scope})` : "",
      actions: el("a", { class: "button small ghost", href: showRevoked ? "#/admin" : "#/admin/revoked", text: showRevoked ? "Hide revoked" : "Show revoked" }) },
      orError(tok, "tokens", (t) => tokens(t.tokens, showRevoked)),
      el("p", { class: "sub", text: "Agent tokens belong to hosts: rotate or remove them on the host's page." }),
      el("h3", { text: "Create a token" }), tokenForm()),
    boards(pc),
    adminPanel(aiStatus, aiHistory),
    panel("Backups", {}, orError(bk, "backups", backups)),
    panel("Storage and retention", {}, orError(st, "storage", storage)),
    panel("Settings", {}, orError(set, "settings", settings)),
    panel("Audit trail", { note: "newest first" }, orError(au, "audit trail", (a) => audit(a.events))));
}
