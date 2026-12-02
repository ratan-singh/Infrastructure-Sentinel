// AI diagnostics (S7, ADR-0015): advisory explanations of an incident or a readiness verdict, and free questions.
// Everything shown comes from the stored answer: facts with the evidence they cite, hypotheses marked unverified,
// suggested next steps for a person, and the evidence the model was shown. Requests in flight survive the page's
// 15 s refresh (kept here, outside the views), so a slow answer is never lost or asked twice.
import { ago, api, badge, el, isAuthError, panel, row, table, td, view } from "./ui.js";

const pending = new Map(); // subject key -> started (Date)
const failures = new Map(); // subject key -> message of the last failed request
let asked = { question: "", answer: null, error: "", busy: false };

function when(iso) { return iso ? new Date(iso).toLocaleString() : "-"; }

function cites(evidence) {
  if (!evidence || !evidence.length) return null;
  return el("ul", { class: "cites" }, ...evidence.map((e) => el("li", {},
    el("span", { class: "cite-id", text: e.id }), " ", el("span", { class: "sub", text: `${when(e.at)}, ${e.source}: ` }), e.text)));
}

export function explanation(x) {
  const meta = `${x.model}, ${ago(x.created_at)}, asked by ${x.actor}${x.reused ? " (reused: nothing changed since)" : ""}`;
  return el("div", { class: "ai" },
    el("p", { class: "ai-note", text: "Advisory: written by an AI model from the evidence below. Sentinel's states, incidents and verdicts come from its fixed rules, not from this." }),
    x.current === false ? el("p", { class: "warn-text", text: "The subject has changed since this was written; ask again for a current explanation." }) : null,
    el("p", { class: "ai-summary", text: x.summary || "" }),
    x.facts.length ? el("h3", { text: "Facts (each backed by evidence)" }) : null,
    x.facts.length ? el("ul", { class: "reasons" }, ...x.facts.map((f) => el("li", {}, el("div", { text: f.text }), cites(f.evidence)))) : null,
    x.hypotheses.length ? el("h3", { text: "Possible causes (unverified)" }) : null,
    x.hypotheses.length ? el("ul", { class: "reasons" }, ...x.hypotheses.map((h) => el("li", {},
      el("div", {}, el("span", { class: `badge l-${h.likelihood}`, text: h.likelihood }), " ", h.text), cites(h.evidence)))) : null,
    x.next_steps.length ? el("h3", { text: "Suggested next steps (for a person; nothing is done automatically)" }) : null,
    x.next_steps.length ? el("ol", { class: "steps" }, ...x.next_steps.map((s) => el("li", { text: s.text }))) : null,
    x.dropped_unsupported ? el("p", { class: "sub", text: `${x.dropped_unsupported} statement(s) the evidence did not support were left out.` }) : null,
    el("details", {}, el("summary", { text: `What the model was shown (${x.evidence.length} evidence items)` }),
      table(null, x.evidence.map((e) => row(null, td(e.id), td(when(e.at), "sub"), td(e.source, "sub"), td(e.text))), "events")),
    el("p", { class: "sub", text: meta + (x.tokens ? `, ${x.tokens} tokens` : "") + (x.duration_ms ? `, ${(x.duration_ms / 1000).toFixed(1)} s` : "") }));
}

// A panel for one subject. `stored` is the GET answer ({enabled, explanation}); `path` the POST explain endpoint.
export function subjectPanel(title, key, stored, path, rerender) {
  if (!stored) return null;
  if (!stored.enabled && !stored.explanation) {
    return panel(title, {}, el("p", { class: "muted", text: "AI diagnostics are off (SENTINEL_AI_ENABLED, see the README)." }));
  }
  const started = pending.get(key);
  const ask = (refresh) => async () => {
    pending.set(key, new Date());
    failures.delete(key);
    rerender();
    try { await api(path, { body: { refresh } }); }
    catch (err) { if (!isAuthError(err)) failures.set(key, err.message || String(err)); }
    finally { pending.delete(key); rerender(); }
  };
  const x = stored.explanation;
  const label = x ? (x.current === false ? "Explain again (it changed)" : "Ask again") : "Explain with AI";
  const button = el("button", { type: "button", class: `small${x && x.current !== false ? " ghost" : ""}`, text: started ? "Asking..." : label,
    disabled: Boolean(started) || !stored.enabled, onclick: ask(Boolean(x)) });
  return panel(title, { actions: button },
    started ? el("p", { class: "muted", text: `Asking the model since ${started.toLocaleTimeString()}; this can take a minute.` }) : null,
    failures.has(key) ? el("p", { class: "error", role: "alert", text: failures.get(key) }) : null,
    x ? explanation(x) : el("p", { class: "muted", text: "Not explained yet. The model sees this subject's evidence (states, results, metrics, timeline), never tokens or credentials." }));
}

// "Ask Sentinel": a free question answered from a snapshot of the lab.
export function askPanel(status, rerender) {
  if (!status || !status.enabled) return null;
  const input = el("input", { type: "text", id: "ai-question", maxlength: 500, autocomplete: "off", value: asked.question,
    placeholder: "e.g. Is the test bench ready, and if not, why?", "aria-label": "Question for Sentinel" });
  input.addEventListener("input", () => { asked.question = input.value; view.dirty = input.value.trim() !== ""; });
  const submit = async (e) => {
    e.preventDefault();
    const question = input.value.trim();
    if (question.length < 3 || asked.busy) return;
    asked = { question, answer: null, error: "", busy: true };
    view.dirty = false;
    rerender();
    try { asked.answer = await api("/api/v1/ai/ask", { body: { question } }); }
    catch (err) { if (!isAuthError(err)) asked.error = err.message || String(err); }
    finally { asked.busy = false; rerender(); }
  };
  return panel("Ask Sentinel", { note: `AI, advisory (${status.model})` },
    el("form", { class: "ask", onsubmit: submit }, input,
      el("button", { type: "submit", text: asked.busy ? "Asking..." : "Ask", disabled: asked.busy })),
    asked.busy ? el("p", { class: "muted", text: "Asking the model with a snapshot of the lab; this can take a minute." }) : null,
    asked.error ? el("p", { class: "error", role: "alert", text: asked.error }) : null,
    asked.answer ? explanation(asked.answer) : null,
    asked.answer ? el("button", { type: "button", class: "small ghost", text: "Clear", onclick: () => { asked = { question: "", answer: null, error: "", busy: false }; rerender(); } }) : null);
}

// Admin: provider status and recent requests.
export function adminPanel(status, history) {
  const s = status.ok ? status.value : null;
  const facts = s ? el("div", { class: "facts" },
    el("div", {}, el("span", { text: "AI diagnostics" }), s.enabled ? badge("VALID") : el("span", { class: "muted", text: "off" })),
    el("div", {}, el("span", { text: "Provider and model" }), `${s.provider}, ${s.model}`),
    el("div", {}, el("span", { text: "API key" }), s.enabled ? (s.key_problem || "file readable, owner-only") : "-"),
    el("div", {}, el("span", { text: "Calls in the last 24 h" }), `${s.calls_24h} of ${s.daily_limit}`),
    el("div", {}, el("span", { text: "Last call" }), s.last_call ? `${ago(s.last_call.at)}: ${s.last_call.status}${s.last_call.error ? ` (${s.last_call.error})` : ""}` : "never"))
    : el("p", { class: "error", text: "AI status unavailable." });
  const items = history.ok ? history.value.items : [];
  return panel("AI diagnostics", { note: "advisory only; never part of monitoring" },
    s && s.key_problem ? el("p", { class: "error", text: s.key_problem }) : null, facts,
    items.length ? el("h3", { text: "Recent requests" }) : null,
    items.length ? table(["When", "What", "Subject", "Result"], items.map((i) => row(
      i.kind === "incident" ? () => { location.hash = `#/incidents/${i.subject}`; }
        : i.kind === "readiness" ? () => { location.hash = `#/readiness/${encodeURIComponent(i.subject)}`; } : null,
      td(ago(i.created_at)), td(i.kind), td(i.subject, "sub"),
      td(el("div", {}, el("span", { class: `badge s-${i.status === "ok" ? "PASS" : "FAIL"}`, text: i.status }), " ", el("span", { class: "sub", text: i.error || i.summary || "" })))))) : null);
}
