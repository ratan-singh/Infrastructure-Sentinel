// Readiness: profiles and verdicts, a run explained requirement by requirement, history, and a profile editor.
import { icon } from "./icons.js";
import { action, ago, api, badge, duration, el, empty, errorBox, navigate, orError, pageHead, panel, row, settle, table, td, view } from "./ui.js";
import { subjectPanel } from "./view-ai.js";

const TEMPLATE = {
  name: "my-profile", title: "Ready to run ...", max_age_s: 300, schedule_every_s: 0,
  requirements: [
    { name: "target-reachable", check: "<check name>", remediation: "What to do when this fails" },
    { name: "host-resources", host: "<host name>", mandatory: false, max_disk_pct: 90, max_mem_pct: 90 },
  ],
};

async function run(name, refresh) {
  await api(`/api/v1/readiness/profiles/${encodeURIComponent(name)}/run`, { body: { refresh } });
  navigate(`#/readiness/${encodeURIComponent(name)}`);
}

function editor(name, definition) {
  const area = el("textarea", { class: "code", spellcheck: "false", "aria-label": "Profile definition (JSON)" });
  area.value = JSON.stringify(definition, null, 2);
  area.addEventListener("input", () => { view.dirty = true; });
  const error = el("p", { class: "error", role: "alert" });
  const save = async () => {
    let parsed;
    try { parsed = JSON.parse(area.value); } catch (e) { error.textContent = `Not valid JSON: ${e.message}`; return; }
    if (!parsed || typeof parsed.name !== "string") { error.textContent = "The definition needs a name."; return; }
    try {
      const saved = await api(`/api/v1/readiness/profiles/${encodeURIComponent(parsed.name)}`, { method: "PUT", body: parsed });
      view.dirty = false;
      navigate(`#/readiness/${encodeURIComponent(saved.name)}`);
    } catch (err) { error.textContent = err.message; }
  };
  return panel(name ? `Edit ${name}` : "New readiness profile", {},
    el("p", { class: "sub", text: "Requirements reference existing checks (check) or hosts (host). Common fields: mandatory, depends_on (earlier requirements), max_age_s, remediation. Checks: field with equals or one_of (a value the HTTP check captures). Hosts: max_cpu_pct, max_mem_pct, max_disk_pct, min_disk_free_gb, max_temp_c, processes, mount. Reference: docs/adr/0012-readiness.md." }),
    area, error,
    el("div", { class: "actions" }, el("button", { type: "button", text: "Save", onclick: save }),
      el("button", { type: "button", class: "ghost", text: "Cancel", onclick: () => { view.dirty = false; navigate(name ? `#/readiness/${encodeURIComponent(name)}` : "#/readiness"); } })));
}

function profileView(p) {
  const run_ = p.latest_run;
  const name = p.name;
  const parts = [
    p.definition.description ? el("p", { class: "sub", text: p.definition.description }) : null,
    el("div", { class: "actions" },
      action("Run", () => run(name, false)),
      action("Re-check & run", () => run(name, true), { cls: "small ghost", title: "Run the referenced checks now, then evaluate" }),
      el("a", { class: "button small ghost", href: `#/readiness/${encodeURIComponent(name)}/edit`, text: "Edit" }),
      action("Delete", async () => { await api(`/api/v1/readiness/profiles/${encodeURIComponent(name)}`, { method: "DELETE" }); navigate("#/readiness"); },
        { cls: "small danger", confirmText: `Delete readiness profile ${name} and all its runs?` })),
    p.unresolved.length ? el("p", { class: "error", text: `Not configured (evaluates UNKNOWN): ${p.unresolved.join("; ")}` }) : null,
  ];
  if (!run_) parts.push(el("p", { class: "muted", text: "Not run yet." }));
  else {
    const tone = { READY: "ok", READY_WITH_WARNINGS: "warn", NOT_READY: "crit" }[run_.verdict] || "none";
    const counts = Object.entries(run_.counts || {}).filter(([, n]) => n).map(([k, n]) => `${n} ${k.toLowerCase()}`).join(" \u00B7 ");
    parts.unshift(el("div", { class: `verdict tone-${tone}` }, el("span", { class: "verdict-icon" }, icon(tone === "ok" ? "readiness" : "alert")),
      el("div", {}, el("div", { class: "big", text: run_.verdict.replaceAll("_", " ") }),
        el("div", { class: "sub", text: `${counts || "no requirements"} \u00B7 evaluated ${ago(run_.finished_at)}` }))));
    parts.push(el("h3", { text: `Run ${run_.id}: ${run_.verdict.replaceAll("_", " ")}, ${ago(run_.finished_at)} (${run_.trigger}${run_.refreshed ? ", checks re-run first" : ""})` }));
    parts.push(table(["State", "Requirement", "Observed", "Evidence age"], run_.results.map((r) => row(null,
      td(el("div", {}, badge(r.state), el("div", { class: "sub", text: r.mandatory ? "mandatory" : "optional" }))),
      td(el("div", {}, el("div", { text: r.name }), el("div", { class: "sub", text: r.source.check ? `check ${r.source.check}` : `host ${r.source.host}` }))),
      td(el("div", {}, el("div", { text: r.observed }), el("div", { class: "sub", text: `expected: ${r.expected}` }),
        r.state !== "PASS" ? el("div", { class: "sub", text: `why: ${r.rationale}` }) : null,
        r.remediation ? el("div", { class: "sub fix", text: `fix: ${r.remediation}` }) : null)),
      td(r.observed_at ? ago(r.observed_at) : "-")))));
    if (run_.previous) {
      parts.push(el("h3", { text: `Changes since run ${run_.previous.id} (${run_.previous.verdict.replaceAll("_", " ")})` }));
      parts.push(run_.changes.length
        ? el("ul", { class: "reasons" }, ...run_.changes.map((c) => el("li", { text: `${c.name}: ${c.from || "new"} -> ${c.to || "removed"}` })))
        : el("p", { class: "muted", text: "No changes." }));
    }
  }
  if (p.history.length > 1) {
    parts.push(el("h3", { text: "History" }), table(null, p.history.map((h) => row(null, td(`#${h.id}`), td(badge(h.verdict)),
      td(ago(h.finished_at)), td(`${h.trigger}${h.refreshed ? ", re-checked" : ""}`, "sub"))), "events"));
  }
  return panel(p.title, { actions: p.last_verdict ? badge(p.last_verdict) : null }, ...parts);
}

export async function render([name, mode], rerender) {
  if (name === "new") return editor(null, TEMPLATE);
  const path = name ? encodeURIComponent(name) : null;
  const [profiles, one, ai] = await settle([api("/api/v1/readiness/profiles"),
    name ? api(`/api/v1/readiness/profiles/${path}`) : Promise.resolve(null),
    name && mode !== "edit" ? api(`/api/v1/ai/readiness/${path}`) : Promise.resolve(null)]);
  if (name && mode === "edit" && one.ok) return editor(name, one.value.definition);
  const listing = panel("Readiness", { actions: el("a", { class: "button small ghost", href: "#/readiness/new", text: "New profile" }) },
    orError(profiles, "readiness profiles", (r) => r.profiles.length
      ? table(["Profile", "Verdict", "Evaluated", "Schedule", ""], r.profiles.map((p) => {
        const tr = row(() => { location.hash = `#/readiness/${encodeURIComponent(p.name)}`; },
          td(el("div", {}, el("div", { text: p.title }), el("div", { class: "sub", text: `${p.name}, ${p.requirements} requirements` }))),
          td(p.last_verdict ? badge(p.last_verdict) : el("span", { class: "muted", text: "never run" })),
          td(ago(p.last_evaluated_at)),
          td(p.schedule_every_s ? `every ${duration(p.schedule_every_s)}` : "on demand"),
          td(el("span", { class: "actions" }, action("Run", () => run(p.name, false)),
            action("Re-check & run", () => run(p.name, true), { cls: "small ghost" }))));
        if (p.name === name) tr.classList.add("selected");
        return tr;
      }))
      : empty("No readiness profiles. Add one with New profile, or `sentinel readiness add --file profile.json`.")));
  const head = pageHead("Readiness", "Is the lab ready to test?",
    "Each profile turns fresh evidence into READY, READY WITH WARNINGS or NOT READY, requirement by requirement, with what to fix.");
  return el("div", {}, name ? null : head, listing, name ? (one.ok ? profileView(one.value) : errorBox(one.error, "the profile")) : null,
    name && one.ok ? subjectPanel("AI explanation of this verdict", `readiness:${name}`, ai.ok ? ai.value : null,
      `/api/v1/ai/readiness/${path}/explain`, rerender) : null);
}
