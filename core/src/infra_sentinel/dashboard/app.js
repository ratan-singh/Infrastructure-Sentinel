// Infrastructure Sentinel dashboard: sign-in, navigation and the refresh loop. No framework, no build step
// (ADR-0009, ADR-0013). Views live in view-*.js; helpers in ui.js. Every API value is inserted as text.
// The admin token lives in sessionStorage (this tab only). When the API stops answering, the last data stays
// visible but greyed and labelled stale; it is never shown as live.
import { icon } from "./icons.js";
import { $, ApiError, REFRESH_MS, TOKEN_KEY, api, el, errorBox, isAuthError, loading, onAuthFailure, token, view } from "./ui.js";
import * as admin from "./view-admin.js";
import * as hosts from "./view-hosts.js";
import * as incidents from "./view-incidents.js";
import * as notifications from "./view-notifications.js";
import * as overview from "./view-overview.js";
import * as readiness from "./view-readiness.js";
import * as services from "./view-services.js";

const VIEWS = { overview, incidents, readiness, hosts, services, notifications, admin };
const NAV = [["overview", "Overview"], ["incidents", "Incidents"], ["readiness", "Readiness"], ["hosts", "Hosts"],
  ["services", "Services"], ["notifications", "Notifications"], ["admin", "Admin"]];
const state = { lastOk: null, timer: null, routeKey: null, rendering: 0 };

function route() {
  const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
  const name = VIEWS[parts[0]] ? parts[0] : "overview";
  return { name, params: VIEWS[parts[0]] ? parts.slice(1) : [], key: location.hash || "#/overview" };
}

function renderNav(active, openIncidents) {
  $("nav").replaceChildren(...NAV.map(([name, label]) => el("a", {
    href: `#/${name}`, class: name === active ? "active" : "", "aria-current": name === active ? "page" : null,
  }, icon(name, "icon nav-icon"), el("span", { class: "nav-label", text: label }),
  name === "incidents" && openIncidents ? el("span", { class: "count", text: String(openIncidents) }) : null)));
}

async function render(force = false) {
  if (view.dirty && !force) return; // never wipe a form or editor the user is typing in
  const r = route();
  const container = $("view");
  const ticket = ++state.rendering;
  if (r.key !== state.routeKey) { container.replaceChildren(loading()); state.routeKey = r.key; }
  try {
    const node = await VIEWS[r.name].render(r.params, () => render(true));
    if (ticket === state.rendering && (!view.dirty || force)) container.replaceChildren(node);
  } catch (err) {
    if (!isAuthError(err) && ticket === state.rendering) container.replaceChildren(errorBox(err, "this page"));
  }
}

async function refresh(force = false) {
  let open = 0;
  try {
    const [me, active] = await Promise.all([api("/api/v1/auth/whoami"), api("/api/v1/incidents?status=active&limit=200")]);
    $("who").textContent = `${me.name}`;
    open = active.incidents.length;
    live(true);
  } catch (err) {
    if (err instanceof ApiError && err.status === 0) live(false);
    return; // auth failures sign out (see onAuthFailure)
  }
  renderNav(route().name, open);
  await render(force);
}

function live(ok) {
  const status = $("connection");
  if (ok) {
    state.lastOk = new Date();
    status.replaceChildren(el("span", { class: "live-dot" }), `Live, updated ${state.lastOk.toLocaleTimeString()}`);
    status.className = "status live";
    $("stale-banner").hidden = true;
    $("app").classList.remove("stale");
  } else {
    status.replaceChildren(el("span", { class: "live-dot" }), "Disconnected");
    status.className = "status stale";
    const since = state.lastOk ? `the data below is from ${state.lastOk.toLocaleTimeString()}` : "no data yet";
    $("stale-banner").textContent = `Sentinel is not answering: ${since}. Retrying every ${REFRESH_MS / 1000} s.`;
    $("stale-banner").hidden = false;
    $("app").classList.add("stale");
  }
}

function signOut(message = "") {
  try { sessionStorage.removeItem(TOKEN_KEY); } catch { /* storage unavailable */ }
  clearInterval(state.timer);
  view.dirty = false;
  $("app").hidden = true; $("signout").hidden = true; $("nav").hidden = true; $("login").hidden = false;
  document.body.classList.add("signed-out");
  $("login-error").textContent = message;
  $("connection").textContent = "";
  $("who").textContent = "";
}

function start() {
  $("login").hidden = true; $("app").hidden = false; $("signout").hidden = false; $("nav").hidden = false;
  document.body.classList.remove("signed-out");
  state.routeKey = null;
  refresh(true);
  clearInterval(state.timer);
  state.timer = setInterval(() => refresh(false), REFRESH_MS);
}

onAuthFailure(signOut);
window.addEventListener("hashchange", () => { view.dirty = false; refresh(true); });
$("login-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const value = $("token").value.trim();
  $("token").value = "";
  if (!/^sntl_[A-Za-z0-9_-]{43}$/.test(value)) { $("login-error").textContent = "That does not look like a Sentinel token."; return; }
  try { sessionStorage.setItem(TOKEN_KEY, value); } catch { $("login-error").textContent = "This browser blocks session storage."; return; }
  start();
});
$("signout").addEventListener("click", () => signOut());

if (token()) start(); else signOut();
