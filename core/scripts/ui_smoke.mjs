// Dashboard smoke test in a real browser (S5). Drives headless Chrome over the DevTools protocol against a running
// Sentinel: signs in, visits every view, exercises the forms (add host, add check, run, channel, readiness profile,
// token, backup, restore, acknowledge), and fails on any JavaScript exception, console error, or missing content.
//
//   node scripts/ui_smoke.mjs --base http://127.0.0.1:8797 --token-file admin.token --chrome-port 9333 \
//        --service-port 8798 --hook-port 8799 --shots ./shots
//   add `--read-only yes` to only sign in, visit every view and check the phone layout (safe on a real Sentinel).
//
// Chrome must already run headless with --remote-debugging-port (see scripts/ui_smoke.sh). Loopback only.
import fs from "node:fs";
import path from "node:path";

const args = Object.fromEntries(process.argv.slice(2).reduce((acc, v, i, a) => (v.startsWith("--") ? [...acc, [v.slice(2), a[i + 1]]] : acc), []));
const BASE = args.base;
const READ_ONLY = args["read-only"] === "yes";
const TOKEN = fs.readFileSync(args["token-file"], "utf8").trim();
const SHOTS = args.shots;
fs.mkdirSync(SHOTS, { recursive: true });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const targets = await (await fetch(`http://127.0.0.1:${args["chrome-port"]}/json/list`)).json();
const page = targets.find((t) => t.type === "page");
const ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((r) => ws.addEventListener("open", r));

let seq = 0;
const pending = new Map();
const problems = [];
const prompts = []; // answers for window.prompt, in order
const dialogs = [];
ws.addEventListener("message", (event) => {
  const msg = JSON.parse(event.data);
  if (msg.id && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id); return; }
  if (msg.method === "Runtime.exceptionThrown") problems.push(`exception: ${msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text}`);
  if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") problems.push(`console.error: ${msg.params.args.map((a) => a.value ?? a.description).join(" ")}`);
  // A 4xx the page asked for (a refused form, a validation error) is handled by the page; a 5xx is a problem.
  if (msg.method === "Log.entryAdded" && msg.params.entry.level === "error" && !/favicon/.test(msg.params.entry.url || "")
      && !/status of 4\d\d/.test(msg.params.entry.text)) problems.push(`log: ${msg.params.entry.text} ${msg.params.entry.url || ""}`);
  if (msg.method === "Page.javascriptDialogOpening") {
    const { type, message } = msg.params;
    dialogs.push(`${type}: ${message.split("\n")[0]}`);
    const promptText = type === "prompt" ? prompts.shift() ?? "" : undefined;
    send("Page.handleJavaScriptDialog", { accept: true, promptText });
  }
});
function send(method, params = {}) {
  const id = ++seq;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((resolve) => pending.set(id, resolve));
}
async function js(expression) {
  const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  if (r.result.exceptionDetails) throw new Error(`evaluate failed: ${r.result.exceptionDetails.exception?.description || r.result.exceptionDetails.text}\n${expression}`);
  return r.result.result.value;
}
async function waitFor(predicate, what, timeout = 15000) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    if (await js(predicate)) return;
    await sleep(200);
  }
  await shot("FAILED").catch(() => {});
  const text = await js(`(document.getElementById("view") || document.body).innerText.slice(0, 1500)`).catch(() => "?");
  console.log(`--- page text at failure (${await js("location.hash").catch(() => "?")}):\n${text}\n--- problems so far:\n${problems.join("\n") || "(none)"}`);
  throw new Error(`timed out waiting for ${what}`);
}
const checks = [];
function expect(ok, what) { checks.push(`${ok ? "PASS" : "FAIL"} ${what}`); if (!ok) problems.push(`expectation failed: ${what}`); }
async function shot(name) {
  const r = await send("Page.captureScreenshot", { format: "png" });
  fs.writeFileSync(path.join(SHOTS, `${name}.png`), Buffer.from(r.result.data, "base64"));
}
const viewText = () => js(`document.getElementById("view").innerText.toLowerCase()`);
const H = `
  window.__set = (id, v) => { const e = document.getElementById(id); e.value = v; e.dispatchEvent(new Event("input", {bubbles: true})); e.dispatchEvent(new Event("change", {bubbles: true})); };
  window.__click = (text, scope) => { const b = [...(scope || document).querySelectorAll("button, a.button")].find((x) => x.textContent.trim() === text); if (!b) throw new Error("no button " + text); b.click(); };
  window.__submit = (label) => { window.__click(label); };
  window.__has = (t) => document.getElementById("view").innerText.toLowerCase().includes(String(t).toLowerCase());
  true`;
async function go(hash, waitText) {
  await js(`location.hash = ${JSON.stringify(hash)}; true`);
  await waitFor(`!document.querySelector("#view .loading") && document.getElementById("view").innerText.length > 20`, `view ${hash}`);
  if (waitText) await waitFor(`__has(${JSON.stringify(waitText)})`, `"${waitText}" on ${hash}`);
}

await send("Runtime.enable"); await send("Log.enable"); await send("Page.enable");
await send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 1000, deviceScaleFactor: 1, mobile: false });
await send("Page.navigate", { url: `${BASE}/dashboard/` });
await waitFor(`document.readyState === "complete" && !!document.getElementById("login-form")`, "dashboard page");
await shot("00-login");

// Sign in (a wrong token first: refused with a message, no request needed).
await js(`document.getElementById("token").value = "not-a-token"; document.getElementById("login-form").requestSubmit(); true`);
expect((await js(`document.getElementById("login-error").textContent`)).includes("does not look like"), "malformed token refused");
await js(`document.getElementById("token").value = ${JSON.stringify(TOKEN)}; document.getElementById("login-form").requestSubmit(); true`);
await waitFor(`!document.getElementById("nav").hidden && document.querySelectorAll("#nav a").length === 7`, "navigation after sign-in");
await js(H);
expect((await js(`document.getElementById("who").textContent`)).length > 0, "signed-in identity shown");

// Every view renders without errors.
for (const [hash, text] of [["#/overview", "Needs attention"], ["#/incidents", "Incidents"], ["#/readiness", "Readiness"],
  ["#/hosts", "Add a host"], ["#/services", "Add a check"], ["#/notifications", "Add a channel"], ["#/admin", "API tokens"]]) {
  await go(hash, text);
  const errors = await js(`[...document.querySelectorAll("#view .error")].map((e) => e.textContent).filter(Boolean)`);
  expect(errors.length === 0, `${hash} renders without error boxes ${errors.join(" | ")}`);
  await shot(`01-${hash.slice(2)}`);
}

if (!READ_ONLY) {
// Hosts: add one; its agent token is shown once with the install command.
await go("#/hosts", "Add a host");
await js(`__set("f-name", "e2e-host"); __set("f-role", "test bench"); __click("Add host"); true`);
await waitFor(`__has("Agent token for e2e-host")`, "agent token notice");
const agentToken = await js(`document.querySelector("input.secret").value`);
expect(/^sntl_[A-Za-z0-9_-]{43}$/.test(agentToken), "agent token shown once");
expect((await viewText()).includes("--core-url http://<sentinel address>:"), "install command shown (loopback: address placeholder)");
await shot("02-host-added");
await new Promise((r) => setTimeout(r, 16000)); // a refresh must not wipe the one-time token
expect((await js(`document.querySelector("input.secret") && document.querySelector("input.secret").value`)) === agentToken, "token survives auto-refresh");
await js(`__click("Done, hide it"); true`);
await waitFor(`!document.querySelector("input.secret")`, "token hidden");
expect((await viewText()).includes("e2e-host"), "host listed");

// Services: a target outside the allowlist is refused with the reason; an allowed one is added and run.
await go("#/services", "Add a check");
await js(`__set("f-kind", "tcp"); __set("f-name", "lab-switch"); __set("f-target", "192.0.2.32:80"); __click("Add check"); true`);
await waitFor(`document.querySelector("#view form .error").textContent.includes("not on SENTINEL_CHECK_ALLOWLIST")`, "allowlist refusal");
expect(true, "allowlist refusal shown in the form");
await js(`__set("f-kind", "http"); __set("f-name", "web"); __set("f-target", "http://127.0.0.1:${args["service-port"]}/"); __set("f-capture", ""); __click("Add check"); true`);
await waitFor(`location.hash.startsWith("#/services/chk_")`, "navigated to the new check");
await go(await js("location.hash"));
await js(`__click("Run now"); true`);
await waitFor(`__has("HTTP 200")`, "check ran");
expect(true, "check added and run (HTTP 200)");
await shot("03-check");

// A failing check opens an incident; acknowledge it from the incident page.
await go("#/services", "Add a check");
await js(`__set("f-kind", "tcp"); __set("f-name", "dead-port"); __set("f-target", "127.0.0.1:9"); __set("f-interval_s", "10"); __set("f-timeout_s", "2"); __click("Add check"); true`);
await waitFor(`location.hash.startsWith("#/services/chk_")`, "dead-port added");
const deadPort = await js("location.hash");
await go("#/incidents");
await waitFor(`__has("dead-port failing")`, "incident opened", 60000);
await js(`[...document.querySelectorAll("#view tbody tr.clickable")].find((r) => r.innerText.includes("dead-port")).click(); true`);
await waitFor(`__has("Timeline")`, "incident detail");
await js(`__set("f-note", "ui smoke ack"); __click("Acknowledge", document.querySelector("#view form")); true`);
await waitFor(`__has("ui smoke ack")`, "acknowledged with note");
expect(true, "incident acknowledged with a note");
expect((await js(`document.querySelector("#nav .count") && document.querySelector("#nav .count").textContent`)) === "1", "open-incident count in the navigation");
await shot("04-incident");

// AI diagnostics (S7; the provider is a local stand-in): explain the incident, ask a question, see the status.
await js(`__click("Explain with AI"); true`);
await waitFor(`__has("Facts (each backed by evidence)")`, "AI explanation", 20000);
const aiText = await viewText();
expect(aiText.includes("advisory: written by an ai model") && aiText.includes("mock answer from the smoke test")
  && aiText.includes("possible causes (unverified)") && aiText.includes("what the model was shown"), "incident explained by AI, labelled advisory");
expect((await js(`[...document.querySelectorAll("#view button")].some((b) => b.textContent === "Ask again")`)), "explanation stored (offered again)");
await shot("04b-incident-ai");

// S8: suggested fixes and a read-only investigation on the incident page.
const fixes = await viewText();
expect(fixes.includes("suggested fixes") && fixes.includes("nc -vz -w 5 127.0.0.1 9"), "suggested fixes with a command to copy");
await js(`__click("Investigate"); true`);
await waitFor(`__has("Run dead-port now") && __has("Ping 127.0.0.1")`, "investigation ran", 30000);
const found = await viewText();
expect(found.includes("nothing answers on port 9") || found.includes("does not answer at all"), "investigation concludes (host up / port closed)");
await shot("04d-investigation");
// Link the service to the host it runs on; latency over days from the hourly rollups.
await go(deadPort, "Runs on");
await js(`(() => { const s = document.querySelector(".runs-on select"); s.value = "e2e-host"; s.dispatchEvent(new Event("change", {bubbles: true})); return true; })()`);
await waitFor(`__has("e2e-host →")`, "service linked to its host");
expect(true, "service linked to a host");
await js(`__click("7 d"); true`);
await waitFor(`__has("share of runs answered each hour")`, "latency over 7 days");
expect(true, "7-day latency and availability shown");
await shot("04e-service-s8");
await go("#/overview", "Ask Sentinel");
await js(`__set("ai-question", "Is the lab ready?"); __click("Ask"); true`);
await waitFor(`__has("Mock answer from the smoke test")`, "AI answer to a question", 20000);
expect(true, "question answered on the overview");
expect((await viewText()).includes("forecasts"), "forecasts card on the overview");
await shot("04c-ask");

// Notifications: add a webhook channel and test it.
await go("#/notifications", "Add a channel");
await js(`__set("f-kind", "webhook"); __set("f-name", "hook"); __set("f-url", "http://127.0.0.1:${args["hook-port"]}/hook"); __click("Add channel"); true`);
await waitFor(`__has("webhook http://127.0.0.1:${args["hook-port"]}/hook")`, "channel listed");
await js(`__click("Test"); true`);
for (let i = 0; i < 75 && !dialogs.some((d) => d.includes("Test")); i++) await sleep(200);
expect(dialogs.some((d) => d.includes("Test message delivered to hook")), `webhook test delivered (${dialogs.filter((d) => d.includes("Test")).join("; ")})`);
await shot("05-notifications");

// Readiness: create a profile in the editor, save, run.
await go("#/readiness/new", "New readiness profile");
await js(`(() => { const a = document.querySelector("textarea.code"); a.value = JSON.stringify({name: "smoke", title: "Smoke profile", requirements: [{name: "web-up", check: "web"}, {name: "pi", host: "e2e-host", mandatory: false, max_disk_pct: 90}]}); a.dispatchEvent(new Event("input")); __click("Save"); return true; })()`);
await waitFor(`location.hash === "#/readiness/smoke"`, "profile saved");
await go("#/readiness/smoke", "Smoke profile");
await js(`__click("Re-check & run", document.getElementById("view").querySelectorAll("section")[1]); true`);
await waitFor(`__has("Run 1")`, "profile run", 20000);
const verdictText = await viewText();
expect(verdictText.includes("ready with warnings") && verdictText.includes("never reported"), "readiness verdict explained");
await shot("06-readiness");

// Admin: create a device token (shown once), back up, restore (typed confirmation), self-health.
await go("#/admin", "API tokens");
await js(`__set("f-name", "board"); __set("f-scope", "device"); __click("Create token"); true`);
await waitFor(`!!document.querySelector("input.secret")`, "device token shown");
expect(/^sntl_/.test(await js(`document.querySelector("input.secret").value`)), "device token shown once");
await js(`__click("Done, hide it"); true`);
await waitFor(`!document.querySelector("input.secret")`, "device token hidden");
await js(`__click("Back up now"); true`);
await waitFor(`__has("-manual.sqlite3")`, "backup listed");
const backupName = await js(`[...document.querySelectorAll("#view td")].map((t) => t.textContent).find((t) => t.endsWith("-manual.sqlite3"))`);
prompts.push("wrong name");
await js(`[...document.querySelectorAll("#view tr")].find((r) => r.innerText.includes(${JSON.stringify(backupName)})).querySelector("button").click(); true`);
await waitFor(`true`, "noop");
await sleep(800);
expect(dialogs.some((d) => d.includes("did not match")), "restore refused without the typed name");
prompts.push(backupName);
await js(`[...document.querySelectorAll("#view tr")].find((r) => r.innerText.includes(${JSON.stringify(backupName)})).querySelector("button").click(); true`);
await waitFor(`__has("pre-restore")`, "restore done", 20000);
expect(dialogs.some((d) => d.startsWith("alert: Restored")), "restore confirmed");
expect((await viewText()).includes("calls in the last 24 h"), "AI status on the admin page");
await shot("07-admin");

// Admin > Boards (ADR-0023): a pairing code shown large with its countdown; the board's exchange is noticed; cancel.
await js(`__set("f-board", "smoke-board"); __set("f-minutes", "5"); __click("Create pairing code"); true`);
await waitFor(`!!document.querySelector(".pair-code")`, "pairing code shown");
const pairCode = await js(`document.querySelector(".pair-code").textContent`);
expect(/^[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}$/.test(pairCode), "pairing code shown as XXXX-XXXX");
const pairText = await viewText();
expect(pairText.includes("sentinel_server") && pairText.includes("sentinel_code") && pairText.includes("shared information"), "pairing instructions shown");
await sleep(1500);
expect(/^4:5\d$/.test(await js(`document.querySelector(".pair-once .countdown").textContent`)), "pairing countdown ticks");
await js(`document.querySelector(".pair-once").scrollIntoView(); true`);
await shot("07b-admin-pairing");
const paired = await (await fetch(`${BASE}/api/v1/device/pair`, { method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ code: pairCode.toLowerCase() }) })).json(); // as the board would, typed loosely
expect(/^sntl_/.test(paired.token) && paired.name === "smoke-board", "the code became a device token");
await js(`window.dispatchEvent(new HashChangeEvent("hashchange")); true`);
await waitFor(`__has("the board is paired")`, "pairing noticed");
await js(`__click("Done, hide it"); true`);
await waitFor(`!document.querySelector(".pair-code") && __has("no unused pairing codes")`, "pairing code hidden");
await js(`__set("f-board", "spare-board"); __click("Create pairing code"); true`);
await waitFor(`!!document.querySelector(".pair-code")`, "second pairing code shown");
await js(`[...document.querySelectorAll("#view tr")].find((r) => r.innerText.includes("spare-board")).querySelector("button").click(); true`);
await waitFor(`!document.querySelector(".pair-code") && __has("no unused pairing codes")`, "pairing code cancelled");
expect(dialogs.some((d) => d.includes("Cancel the pairing code for spare-board")), "cancel confirmed");

}

// Narrow screen: no horizontal page scroll, navigation still usable.
await send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
await go("#/overview", "Needs attention");
const overflow = await js(`document.documentElement.scrollWidth - document.documentElement.clientWidth`);
expect(overflow <= 0, `no horizontal page scroll on a phone (${overflow}px)`);
await shot("08-phone-overview");

// Sign out clears the session.
await js(`document.getElementById("signout").click(); true`);
await waitFor(`!document.getElementById("login").hidden`, "signed out");
expect((await js(`sessionStorage.getItem("sentinel.adminToken")`)) === null, "token removed from the tab on sign-out");

console.log(checks.join("\n"));
console.log(`dialogs: ${dialogs.length}`);
if (problems.length) { console.log("PROBLEMS:\n" + problems.join("\n")); process.exit(1); }
console.log("UI SMOKE: OK");
process.exit(0);
