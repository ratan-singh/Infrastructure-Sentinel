// Shared dashboard helpers. No framework, no build step (ADR-0009, ADR-0013).
// Every value from the API is inserted with textContent or as an attribute, never parsed as HTML.
import { icon } from "./icons.js";

export const REFRESH_MS = 15000;
export const TOKEN_KEY = "sentinel.adminToken";
export const $ = (id) => document.getElementById(id);

// Shared state: `dirty` is set while a form or editor holds unsaved input, so the auto-refresh leaves it alone.
export const view = { dirty: false };

export function token() {
  try { return sessionStorage.getItem(TOKEN_KEY); } catch { return null; }
}

export class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

let authFailure = () => {};
export function onAuthFailure(fn) { authFailure = fn; }

// fetch() wrapper: JSON in and out, the admin token, and readable errors (the API's own message when it has one).
// A network failure is an ApiError with status 0.
export async function api(path, { method, body } = {}) {
  const options = { headers: { Authorization: `Bearer ${token()}` }, cache: "no-store" };
  if (method) options.method = method;
  if (body !== undefined) {
    options.method = method || "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new ApiError("Sentinel is not answering", 0);
  }
  if (response.status === 401) { authFailure("Your token was rejected (revoked, or the database was restored). Sign in again."); throw new ApiError("unauthorized", 401); }
  if (response.status === 403) { authFailure("That token is not an admin token."); throw new ApiError("unauthorized", 403); }
  if (response.status === 429) throw new ApiError("too many failed sign-ins; wait a minute", 429);
  if (!response.ok) {
    const detail = await response.json().catch(() => null);
    throw new ApiError((detail && detail.error && detail.error.message) || `HTTP ${response.status}`, response.status);
  }
  return response.json();
}

// Run several requests; each result is {ok, value} or {ok: false, error}, so one failing panel does not blank the page.
export async function settle(promises) {
  const results = await Promise.allSettled(promises);
  return results.map((r) => (r.status === "fulfilled" ? { ok: true, value: r.value } : { ok: false, error: r.reason }));
}

export function isAuthError(err) { return err && (err.status === 401 || err.status === 403); }

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) if (child !== null && child !== undefined && child !== false) node.append(child);
  return node;
}

export function badge(value) { return el("span", { class: `badge s-${value}`, text: String(value).replaceAll("_", " ") }); }
export function link(href, text) { return el("a", { href, text }); }

export function ago(iso) {
  if (!iso) return "never";
  const s = Math.round((Date.now() - Date.parse(iso)) / 1000);
  if (s < 0) return "just now";
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

// Time left until `deadline` (ms, this browser's clock) as m:ss, ticking every second while it is on the page. Build
// the deadline from a server duration (Date.now() + expires_in_s * 1000), so a wrong browser clock does not matter.
export function countdown(deadline, { expired = "expired" } = {}) {
  const node = el("span", { class: "countdown" });
  const born = Date.now();
  let attached = false;
  const update = () => {
    const s = Math.max(0, Math.round((deadline - Date.now()) / 1000));
    node.textContent = s > 0 ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` : expired;
    node.classList.toggle("done", s === 0);
    return s;
  };
  update();
  const timer = setInterval(() => {
    // Stop once the node has left the page (or never reached it: a render that was superseded).
    if (!node.isConnected) { if (attached || Date.now() - born > 5000) clearInterval(timer); return; }
    attached = true;
    if (update() === 0) clearInterval(timer);
  }, 1000);
  return node;
}

export function pct(v) { return typeof v === "number" ? `${v.toFixed(1)} %` : "-"; }
export function ms(v) { return typeof v === "number" ? `${v < 10 ? v.toFixed(1) : Math.round(v)} ms` : "-"; }
export function bytes(n) {
  if (typeof n !== "number") return "-";
  return n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.round(n / 1e3)} kB`;
}
export function duration(s) {
  if (typeof s !== "number") return "-";
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return d ? `${d} d ${h} h` : h ? `${h} h ${m} min` : m ? `${m} min` : `${s} s`;
}

export function panel(title, { actions, note } = {}, ...children) {
  return el("section", { class: "panel" },
    el("div", { class: "panel-head" }, el("h2", { text: title }), note ? el("span", { class: "muted", text: note }) : null,
      actions ? el("span", { class: "actions" }, actions) : null),
    ...children);
}

export function table(headers, rows, cls = "") {
  return el("div", { class: "table-wrap" }, el("table", { class: cls },
    headers ? el("thead", {}, el("tr", {}, ...headers.map((h) => el("th", { text: h })))) : null,
    el("tbody", {}, ...rows)));
}

export function row(onOpen, ...cells) {
  const tr = el("tr", {}, ...cells);
  if (onOpen) {
    tr.tabIndex = 0;
    tr.classList.add("clickable");
    tr.addEventListener("click", onOpen);
    tr.addEventListener("keydown", (e) => { if (e.key === "Enter") onOpen(); });
  }
  return tr;
}

export function td(content, cls) {
  return typeof content === "string" || typeof content === "number"
    ? el("td", { class: cls, text: String(content) })
    : el("td", { class: cls }, content);
}

export function fact(label, value) { return el("div", {}, el("span", { text: label }), String(value ?? "-")); }
export function loading(what = "Loading") { return el("p", { class: "loading", text: `${what}...` }); }
export function empty(...content) { return el("p", { class: "empty" }, ...content); }

export function errorBox(err, what) {
  const message = err && err.message ? err.message : String(err);
  const retry = err && err.status === 0 ? " Retrying every 15 s." : "";
  return el("p", { class: "error", role: "alert", text: `Could not load ${what}: ${message}.${retry}` });
}

// A section from a settled result: the content when it loaded, otherwise an error box in its place.
export function orError(result, what, build) { return result.ok ? build(result.value) : errorBox(result.error, what); }

export function navigate(hash) {
  if (location.hash === hash) window.dispatchEvent(new HashChangeEvent("hashchange"));
  else location.hash = hash;
}

// A secret shown exactly once (new token): read-only field, copy button, and a clear warning.
export function shownOnce(title, secret, ...extra) {
  const input = el("input", { type: "text", readonly: true, class: "secret", value: secret, "aria-label": title });
  const status = el("span", { class: "sub" });
  const copy = el("button", { type: "button", class: "small", text: "Copy", onclick: async () => {
    try { await navigator.clipboard.writeText(secret); status.textContent = "copied"; }
    catch { input.select(); status.textContent = "select and copy it"; }
  } });
  return el("div", { class: "once" }, el("strong", { text: title }),
    el("p", { class: "warn-text", text: "Copy it now: it is shown only this once (Sentinel keeps only its hash)." }),
    el("div", { class: "actions" }, input, copy, status), ...extra);
}

// A form from field specs: {name, label, type: text|number|password|select|textarea|checkbox, options, value,
// placeholder, hint, required, show(values)}. `submit(values)` may throw; its message is shown under the form.
export function form(fields, submit, { submitLabel = "Save", cancel, onChange } = {}) {
  const inputs = {};
  const rows = [];
  const error = el("p", { class: "error", role: "alert" });
  const update = () => {
    const values = collect();
    for (const f of fields) if (f.show) rows[fields.indexOf(f)].hidden = !f.show(values);
    if (onChange) onChange(values);
  };
  const collect = () => {
    const values = {};
    for (const f of fields) {
      const input = inputs[f.name];
      if (f.type === "checkbox") values[f.name] = input.checked;
      else if (f.type === "number") values[f.name] = input.value === "" ? undefined : Number(input.value);
      else values[f.name] = input.value.trim() === "" ? undefined : input.value.trim();
    }
    return values;
  };
  for (const f of fields) {
    let input;
    if (f.type === "select") {
      input = el("select", { id: `f-${f.name}` }, ...f.options.map(([value, label]) => el("option", { value, text: label })));
      if (f.value !== undefined) input.value = f.value;
    } else if (f.type === "textarea") {
      input = el("textarea", { id: `f-${f.name}`, spellcheck: "false", placeholder: f.placeholder });
      input.value = f.value ?? "";
    } else {
      input = el("input", { id: `f-${f.name}`, type: f.type || "text", placeholder: f.placeholder, autocomplete: "off",
        spellcheck: "false", min: f.min, max: f.max, step: f.step });
      if (f.type === "checkbox") input.checked = Boolean(f.value);
      else if (f.value !== undefined) input.value = f.value;
    }
    input.addEventListener("input", () => { view.dirty = true; update(); });
    input.addEventListener("change", () => { view.dirty = true; update(); });
    inputs[f.name] = input;
    rows.push(el("div", { class: `field${f.type === "checkbox" ? " check" : ""}` },
      el("label", { for: `f-${f.name}`, text: f.label + (f.required ? " *" : "") }), input,
      f.hint ? el("span", { class: "sub", text: f.hint }) : null));
  }
  const button = el("button", { type: "submit", text: submitLabel });
  const node = el("form", { class: "form", novalidate: true, onsubmit: async (e) => {
    e.preventDefault();
    error.textContent = "";
    const values = collect();
    const missing = fields.filter((f) => f.required && (!f.show || f.show(values)) && values[f.name] === undefined);
    if (missing.length) { error.textContent = `Required: ${missing.map((f) => f.label).join(", ")}`; return; }
    button.disabled = true;
    try { await submit(values); view.dirty = false; }
    catch (err) { if (!isAuthError(err)) error.textContent = err.message || String(err); }
    finally { button.disabled = false; }
  } }, el("div", { class: "fields" }, ...rows), error,
    el("div", { class: "actions" }, button,
      cancel ? el("button", { type: "button", class: "ghost", text: "Cancel", onclick: () => { view.dirty = false; cancel(); } }) : null));
  update();
  return node;
}

export function csv(value) { return value ? value.split(",").map((s) => s.trim()).filter(Boolean) : undefined; }

// Button that runs an async action, with a confirmation when `confirmText` is given; errors are shown in an alert.
export function action(label, fn, { confirmText, cls = "small", title } = {}) {
  const button = el("button", { type: "button", class: cls, text: label, title });
  button.addEventListener("click", async (e) => {
    e.stopPropagation();
    if (confirmText && !window.confirm(confirmText)) return;
    button.disabled = true;
    try { await fn(); }
    catch (err) { if (!isAuthError(err)) window.alert(`${label} failed: ${err.message || err}`); }
    finally { button.disabled = false; }
  });
  return button;
}

export function sparkline(title, points, unit) {
  return areaChart(title, [{ label: title, color: "accent", points }], { unit });
}

// --- Visual building blocks (UI refresh) -----------------------------------------------------------------------------

const SVG = "http://www.w3.org/2000/svg";
function svgEl(tag, attrs = {}) {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  return node;
}

export const COLORS = {
  accent: "#f5a524", cpu: "#a78bfa", mem: "#fbbf24", temp: "#fb923c", load: "#60a5fa", disk: "#34d399",
  rx: "#2dd4bf", tx: "#f472b6", read: "#34d399", write: "#c084fc", latency: "#60a5fa",
};

// A page's title block: small uppercase eyebrow, title, one line of context, and anything on the right.
export function pageHead(eyebrow, title, subtitle, ...right) {
  return el("header", { class: "page-head" },
    el("div", { class: "page-head-text" }, el("div", { class: "eyebrow", text: eyebrow }), el("h1", { text: title }),
      subtitle ? el("p", { class: "lede", text: subtitle }) : null),
    right.length ? el("div", { class: "page-head-right" }, ...right) : null);
}

// Sentinel's own verdict for one host metric: the level of the rule that fired for it (ADR-0006), never a UI guess.
export function levelOf(reasons, check) {
  const r = (reasons || []).find((x) => x.check === check);
  return !r ? "ok" : r.level === "CRITICAL" || r.level === "OFFLINE" ? "crit" : "warn";
}

// Hosts needing attention first: offline, critical, degraded, no data, healthy, paused last; then the one with more
// problems; then by name.
const STATE_RANK = { OFFLINE: 0, CRITICAL: 1, DEGRADED: 2, UNKNOWN: 3, HEALTHY: 4 };
export function worstFirst(list) {
  const rank = (x) => (x.enabled === false ? 9 : STATE_RANK[x.state] ?? 3);
  return [...list].sort((a, b) => rank(a) - rank(b) || (b.reasons || []).length - (a.reasons || []).length
    || String(a.name).localeCompare(String(b.name)));
}

export function stateClass(state) {
  return { HEALTHY: "ok", DEGRADED: "warn", CRITICAL: "crit", OFFLINE: "crit", UNKNOWN: "none" }[state] || "none";
}

export function num(v) { return typeof v === "number" && Number.isFinite(v); }

export function size(n, digits = 1) {
  if (!num(n)) return "-";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i += 1; }
  return `${n.toFixed(i === 0 || n >= 100 ? 0 : digits)} ${units[i]}`;
}

export function rate(bps) {
  if (!num(bps)) return "-";
  return bps >= 1e6 ? `${(bps / 1e6).toFixed(1)} MB/s` : bps >= 1e3 ? `${(bps / 1e3).toFixed(1)} KB/s` : `${Math.round(bps)} B/s`;
}

export function compactUptime(s) {
  if (!num(s)) return "-";
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
}

export function percent(v, digits = 0) { return num(v) ? `${v.toFixed(digits)}%` : "-"; }

// A thin progress bar; `marks` are the rule levels, drawn as ticks.
export function bar(value, level = "ok", marks = []) {
  const fill = el("span", { class: "bar-fill" });
  fill.style.width = `${Math.max(0, Math.min(100, num(value) ? value : 0))}%`;
  const node = el("div", { class: `bar lvl-${level}` }, fill);
  for (const m of marks) {
    if (!num(m)) continue;
    const tick = el("i", { class: "bar-tick" });
    tick.style.left = `${Math.min(100, m)}%`;
    node.append(tick);
  }
  return node;
}

// One metric tile: label with a status dot, icon, a large value, an optional bar and a line of detail.
export function metric({ label, iconName, value, level = "ok", barValue, marks, sub, trend }) {
  const known = value !== "-" && value !== undefined && value !== null;
  return el("div", { class: `metric lvl-${known ? level : "none"}` },
    el("div", { class: "metric-head" }, el("span", { class: "dot" }), el("span", { class: "metric-label", text: label }),
      iconName ? el("span", { class: "metric-icon" }, icon(iconName)) : null),
    el("div", { class: "metric-value" }, el("span", { text: known ? String(value) : "-" }),
      trend ? el("span", { class: `trend trend-${trend}`, text: trend === "up" ? "▲" : "▼", title: trend === "up" ? "rising" : "falling" }) : null),
    barValue !== undefined ? bar(barValue, known ? level : "none", marks) : null,
    sub ? el("div", { class: "metric-sub", text: sub }) : null);
}

// A 270-degree ring gauge with the value in the middle and Sentinel's verdict under it.
export function gauge(label, value, { unit = "%", max = 100, level = "ok", marks = [] } = {}) {
  const svg = svgEl("svg", { viewBox: "0 0 120 120", class: "gauge-svg", "aria-hidden": "true" });
  const angle = (frac) => ((135 + 270 * frac) * Math.PI) / 180;
  const point = (frac, r = 46) => [60 + r * Math.cos(angle(frac)), 60 + r * Math.sin(angle(frac))];
  const arc = (from, to) => {
    const [x1, y1] = point(from), [x2, y2] = point(to);
    return `M ${x1.toFixed(2)} ${y1.toFixed(2)} A 46 46 0 ${(to - from) * 270 > 180 ? 1 : 0} 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`;
  };
  svg.append(svgEl("path", { d: arc(0, 1), class: "gauge-track" }));
  const known = num(value);
  const frac = known ? Math.max(0, Math.min(1, value / max)) : 0;
  if (known && frac > 0.002) svg.append(svgEl("path", { d: arc(0, frac), class: `gauge-value lvl-${level}` }));
  for (const m of marks) {
    if (!num(m) || m > max) continue;
    const [x1, y1] = point(m / max, 53), [x2, y2] = point(m / max, 39);
    svg.append(svgEl("line", { x1: x1.toFixed(2), y1: y1.toFixed(2), x2: x2.toFixed(2), y2: y2.toFixed(2), class: "gauge-mark" }));
  }
  const text = svgEl("text", { x: 60, y: 66, "text-anchor": "middle", class: "gauge-text" });
  text.textContent = known ? String(Math.round(value)) : "-";
  const small = svgEl("text", { x: 60, y: 84, "text-anchor": "middle", class: "gauge-unit" });
  small.textContent = known ? unit : "";
  svg.append(text, small);
  const verdict = !known ? "no data" : level === "crit" ? "critical" : level === "warn" ? "warning" : "normal";
  return el("div", { class: `gauge lvl-${known ? level : "none"}` },
    el("div", { class: "gauge-label", text: label }), svg, el("div", { class: "gauge-verdict" }, el("span", { class: "dot" }), verdict));
}

function niceMax(v) {
  if (!(v > 0)) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  for (const m of [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]) if (m * p >= v) return m * p;
  return 10 * p;
}

let chartSeq = 0;
// An area chart of one or more series of [time ms, value] points: gaps where no data arrived, dashed rule levels
// (`marks`), y-axis labels, and the latest value of each series in the header.
export function areaChart(title, series, { unit = "", max, format, marks = [], iconName, sub } = {}) {
  const fmt = format || ((v) => `${v >= 100 ? Math.round(v) : v.toFixed(v >= 10 || v === 0 ? 0 : 1)}${unit === "%" ? "%" : unit ? ` ${unit}` : ""}`);
  const clean = series.map((s) => ({ ...s, points: s.points.filter(([t, v]) => num(t) && num(v)).sort((a, b) => a[0] - b[0]) }));
  const all = clean.flatMap((s) => s.points);
  const legend = el("div", { class: "chart-now" }, ...clean.map((s) => {
    const last = s.points[s.points.length - 1];
    const swatch = el("i", { class: "swatch" });
    swatch.style.background = COLORS[s.color] || COLORS.accent;
    return el("span", { class: "legend" }, swatch, clean.length > 1 ? el("span", { class: "legend-label", text: s.label }) : null,
      el("strong", { text: last ? fmt(last[1]) : "-" }));
  }));
  const head = el("div", { class: "chart-head" },
    iconName ? el("span", { class: "chart-icon" }, icon(iconName)) : null,
    el("div", { class: "chart-titles" }, el("div", { class: "chart-title", text: title }), sub ? el("div", { class: "chart-sub", text: sub }) : null),
    legend);
  const box = el("div", { class: "chart-card" }, head);
  if (all.length < 2) { box.append(el("div", { class: "chart-empty", text: "Not enough data yet." })); return box; }
  const t0 = Math.min(...all.map((p) => p[0])), t1 = Math.max(...all.map((p) => p[0]));
  const dataMax = Math.max(...all.map((p) => p[1]));
  // A rule level is drawn when it is near the data; one far above (1000 ms against 30 ms) would flatten the line.
  const top = max ?? niceMax(Math.max(dataMax * 1.15, ...marks.filter((m) => num(m) && m <= dataMax * 2)));
  const W = 600, H = 160;
  const x = (t) => ((t - t0) / (t1 - t0 || 1)) * W;
  const y = (v) => H - (Math.max(0, Math.min(v, top)) / top) * (H - 4);
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", class: "chart-svg", "aria-hidden": "true" });
  for (const f of [0.25, 0.5, 0.75]) svg.append(svgEl("line", { x1: 0, x2: W, y1: H * f, y2: H * f, class: "chart-grid" }));
  for (const m of marks) if (num(m) && m <= top) svg.append(svgEl("line", { x1: 0, x2: W, y1: y(m), y2: y(m), class: "chart-mark" }));
  const steps = all.map((p, i, a) => (i ? p[0] - a[i - 1][0] : 0)).filter((d) => d > 0).sort((a, b) => a - b);
  const gap = (steps[Math.floor(steps.length / 2)] || 60000) * 4;
  const defs = svgEl("defs");
  svg.append(defs);
  for (const s of clean) {
    if (s.points.length < 2) continue;
    const color = COLORS[s.color] || COLORS.accent;
    const id = `grad${++chartSeq}`;
    const grad = svgEl("linearGradient", { id, x1: 0, y1: 0, x2: 0, y2: 1 });
    grad.append(svgEl("stop", { offset: 0, "stop-color": color, "stop-opacity": 0.3 }), svgEl("stop", { offset: 1, "stop-color": color, "stop-opacity": 0 }));
    defs.append(grad);
    // Runs of samples without long gaps: a gap in the data stays a gap on the chart.
    const runs = [[]];
    s.points.forEach((p, i) => { if (i && p[0] - s.points[i - 1][0] > gap) runs.push([]); runs[runs.length - 1].push(p); });
    for (const run of runs) {
      if (run.length < 2) continue;
      const line = run.map(([t, v], i) => `${i ? "L" : "M"}${x(t).toFixed(1)} ${y(v).toFixed(1)}`).join(" ");
      svg.append(svgEl("path", { d: `${line} L${x(run[run.length - 1][0]).toFixed(1)} ${H} L${x(run[0][0]).toFixed(1)} ${H} Z`, fill: `url(#${id})`, class: "chart-area" }));
      svg.append(svgEl("path", { d: line, stroke: color, class: "chart-line" }));
    }
  }
  const time = (t) => (t1 - t0 > 36 * 3600 * 1000 ? new Date(t).toLocaleDateString([], { month: "short", day: "numeric" })
    : new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }));
  box.append(
    el("div", { class: "chart-body" },
      el("div", { class: "chart-y" }, el("span", { text: fmt(top) }), el("span", { text: fmt(top / 2) }), el("span", { text: fmt(0) })), svg),
    el("div", { class: "chart-x" }, el("span", { text: time(t0) }), el("span", { text: time((t0 + t1) / 2) }), el("span", { text: time(t1) })));
  return box;
}

// A card with an icon, an uppercase title and content: the building block of the overview and host pages.
export function card(title, iconName, { cls = "", actions, note } = {}, ...children) {
  return el("section", { class: `card ${cls}` },
    el("div", { class: "card-head" }, iconName ? el("span", { class: "card-icon" }, icon(iconName)) : null,
      el("h2", { text: title }), note ? el("span", { class: "card-note", text: note }) : null,
      actions ? el("span", { class: "actions" }, actions) : null),
    ...children);
}

// Label / value rows (the platform and agent cards).
export function kv(pairs) {
  return el("dl", { class: "kv" }, ...pairs.filter(([, v]) => v !== undefined && v !== null && v !== "")
    .flatMap(([k, v]) => [el("dt", { text: k }), el("dd", { text: String(v) })]));
}
