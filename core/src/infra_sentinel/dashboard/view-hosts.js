// Hosts: the fleet (cards with live metrics), add a host (agent token shown once, with the install command), and a
// host's page: platform, CPU, memory and disk, inventory, gauges, history charts, top processes, storage, clock and
// kernel, events; rotate the agent token, disable / enable, remove. S8: 7 and 30 days of hourly history, what is
// usual, forecasts, and a read-only investigation.
// Colours come from Sentinel's own rule results for each metric (ADR-0006); the dashboard never applies thresholds.
import { icon } from "./icons.js";
import { action, ago, api, areaChart, badge, bar, card, compactUptime, el, empty, errorBox, form, gauge, kv, levelOf,
  metric, navigate, num, pageHead, panel, percent, rate, row, settle, shownOnce, size, stateClass, table, td, view, worstFirst } from "./ui.js";
import { forecastCard, investigationCard } from "./view-insights.js";

let issued = null; // {title, token, install} after add / rotate: shown once, then forgotten
let editing = null; // the id of the host whose name and role are being edited
let edited = null; // what the last edit changed, said once on the host's page
let filter = ""; // the hosts search box, kept across refreshes
let rangeH = 1; // history shown on a host's page, in hours (above 24: days of hourly rollups)
const RANGES = [1, 6, 12, 24 * 7, 24 * 30];
const rangeLabel = (hrs) => (hrs > 24 ? `${hrs / 24} d` : `${hrs} h`);

function tokenNotice() {
  if (!issued) return null;
  const notice = shownOnce(issued.title, issued.token,
    el("p", { class: "sub", text: "Save it to a file on the host (for example ./<name>.token), then from agent/ run:" }),
    el("code", { class: "block", text: issued.install }),
    el("div", { class: "actions" }, el("button", { type: "button", class: "small ghost", text: "Done, hide it",
      onclick: () => { issued = null; view.dirty = false; navigate(location.hash); } })));
  view.dirty = true; // keep it on screen until dismissed
  return panel("New agent token", {}, notice);
}

// Rename a host and change its role (its id stays: agent, token and history are unchanged; readiness profiles that
// name it follow).
function editPanel(h) {
  if (editing !== h.id) {
    if (!edited || edited.id !== h.id) return null;
    const note = edited.text;
    edited = null;
    return panel("Saved", {}, el("p", { class: "sub", text: note }));
  }
  view.dirty = true; // a refresh must not wipe what is being typed
  return panel(`Edit ${h.name}`, { note: "the agent, its token and the history stay as they are" }, form([
    { name: "name", label: "Host name", required: true, value: h.name, hint: "letters, digits, . _ - (shown on the board)" },
    { name: "role", label: "Role", value: h.role || "", placeholder: "Test harness" },
  ], async (v) => {
    const r = await api(`/api/v1/hosts/${encodeURIComponent(h.id)}`, { method: "PATCH", body: { name: v.name, role: v.role || "" } });
    const profiles = r.profiles_updated || [];
    edited = { id: h.id, text: (r.name !== h.name ? `Renamed ${h.name} to ${r.name}.` : "Saved.")
      + (profiles.length ? ` Readiness profiles updated to the new name: ${profiles.join(", ")}.` : "") };
    editing = null;
    navigate(location.hash);
  }, { submitLabel: "Save", cancel: () => { editing = null; navigate(location.hash); } }));
}

function addForm() {
  return form([
    { name: "name", label: "Host name", required: true, placeholder: "lab-pi-1", hint: "letters, digits, . _ -" },
    { name: "role", label: "Role", placeholder: "Test harness" },
  ], async (v) => {
    const r = await api("/api/v1/hosts", { body: { name: v.name, role: v.role || "" } });
    issued = { title: `Agent token for ${r.host.name}`, token: r.token, install: r.install };
    navigate(`#/hosts/${r.host.id}`);
  }, { submitLabel: "Add host" });
}

const live = (h) => h.state !== "OFFLINE" && h.state !== "UNKNOWN" && h.last_seen_at;

function loadTrend(m) {
  if (!num(m.load_1m) || !num(m.load_5m)) return null;
  if (m.load_1m > m.load_5m * 1.15 + 0.02) return "up";
  if (m.load_1m < m.load_5m * 0.85 - 0.02) return "down";
  return null;
}

function prefixLevel(reasons, prefix) {
  const hits = (reasons || []).filter((r) => r.check.startsWith(prefix));
  if (!hits.length) return "ok";
  return hits.some((r) => r.level === "CRITICAL") ? "crit" : "warn";
}

// The six tiles of a host: CPU, RAM, disk, load, temperature (or swap) and uptime.
function hostTiles(h, limits) {
  const m = h.metrics || {};
  const lv = (check) => (live(h) ? levelOf(h.reasons, check) : "none");
  const memUsed = num(m.mem_total_bytes) && num(m.mem_available_bytes) ? m.mem_total_bytes - m.mem_available_bytes : null;
  const disk = m.disk;
  const tiles = [
    metric({ label: "CPU", iconName: "cpu", value: percent(m.cpu_used_pct), level: lv("cpu"), barValue: m.cpu_used_pct,
      marks: limits.cpu, sub: num(m.cpu_count) ? `${m.cpu_count} cores` : "" }),
    metric({ label: "RAM", iconName: "memory", value: percent(m.mem_used_pct), level: lv("memory"), barValue: m.mem_used_pct,
      marks: limits.memory, sub: memUsed !== null ? `${size(memUsed)} / ${size(m.mem_total_bytes)}` : "" }),
    metric({ label: "Disk", iconName: "disk", value: percent(disk ? disk.used_pct : m.disk_used_pct_max), level: disk ? lv(`disk:${disk.mount}`) : "ok",
      barValue: disk ? disk.used_pct : m.disk_used_pct_max, marks: limits.disk,
      sub: disk && num(disk.total_bytes) && num(disk.free_bytes) ? `${size(disk.total_bytes - disk.free_bytes)} / ${size(disk.total_bytes)} on ${disk.mount}` : "" }),
    metric({ label: "Load", iconName: "load", value: num(m.load_1m) ? m.load_1m.toFixed(2) : "-", level: live(h) ? "ok" : "none",
      trend: loadTrend(m), sub: num(m.load_5m) ? `5m ${m.load_5m.toFixed(2)} • 15m ${m.load_15m.toFixed(2)}` : "" }),
  ];
  if (num(m.temp_c)) {
    tiles.push(metric({ label: "Temp", iconName: "temperature", value: `${m.temp_c.toFixed(0)}°C`, level: lv("temperature"),
      barValue: m.temp_c, marks: h.temp_limits || limits.temperature, sub: (h.temp_limits || limits.temperature) ? `warns at ${(h.temp_limits || limits.temperature)[0]}°C` : "" }));
  } else {
    tiles.push(swapTile(h, limits));
  }
  tiles.push(metric({ label: "Uptime", iconName: "uptime", value: compactUptime(m.uptime_s), level: live(h) ? "ok" : "none", sub: "since reboot" }));
  return tiles;
}

function swapTile(h, limits) {
  const m = h.metrics || {};
  if (m.swap_dynamic) return metric({ label: "Swap", iconName: "swap", value: size(m.swap_used_bytes), level: "none", sub: "used · grows as needed" });
  if (m.swap_total_bytes === 0) return metric({ label: "Swap", iconName: "swap", value: "Off", level: "none", sub: "swap disabled" });
  return metric({ label: "Swap", iconName: "swap", value: percent(m.swap_used_pct), level: live(h) ? levelOf(h.reasons, "swap") : "none",
    barValue: m.swap_used_pct, marks: limits.swap, sub: num(m.swap_used_bytes) ? `${size(m.swap_used_bytes)} / ${size(m.swap_total_bytes)}` : "" });
}

function chips(h) {
  const m = h.metrics || {};
  const out = [];
  const chip = (iconName, text, level = "ok") => el("span", { class: `chip lvl-${level}` }, icon(iconName), text);
  if (num(m.temp_c) && num(m.swap_total_bytes)) out.push(chip("swap", m.swap_total_bytes ? `Swap ${percent(m.swap_used_pct, m.swap_used_pct >= 99 && m.swap_used_pct < 100 ? 1 : 0)}` : "Swap off", m.swap_total_bytes ? levelOf(h.reasons, "swap") : "none"));
  if (num(m.net_rx_bps)) out.push(chip("network", `↓ ${rate(m.net_rx_bps)}  ↑ ${rate(m.net_tx_bps)}`));
  if (m.containers) out.push(chip("container", `Containers ${m.containers.running}/${m.containers.total}`, prefixLevel(h.reasons, "container:")));
  if (m.units) out.push(chip("unit", `Services ${m.units.running}/${m.units.total}`, prefixLevel(h.reasons, "unit:")));
  if (num(m.serial_devices)) out.push(chip("plug", `Serial ${m.serial_devices}`, prefixLevel(h.reasons, "device:")));
  if (num(m.usb_devices)) out.push(chip("plug", `USB ${m.usb_devices}`));
  if (m.time_synced !== undefined && m.time_synced !== null) out.push(chip("clock", m.time_synced ? "Clock synced" : "Clock NOT synced", prefixLevel(h.reasons, "time:")));
  return out;
}

function subline(h) {
  const os = h.metrics && h.metrics.platform && h.metrics.platform.os;
  return [h.hostname || h.name, os].filter(Boolean).join(" · ");
}

// A fleet card: the host's state, six live tiles, inventory chips and why it is not healthy.
export function hostCard(h, limits = {}) {
  const tone = h.enabled ? stateClass(h.state) : "none";
  const open = () => { location.hash = `#/hosts/${h.id}`; };
  const reasons = (h.reasons || []).slice(0, 2).map((r) => el("div", { class: "hc-reason" },
    badge(r.level), el("strong", { text: r.check }), el("span", { text: `${r.observed} (expected ${r.expected})` })));
  const node = el("article", { class: `host-card tone-${tone}${live(h) ? "" : " stale-card"}`, tabindex: 0, role: "link", "aria-label": `${h.name}, ${h.state}` },
    el("div", { class: "hc-head" },
      el("div", { class: "hc-icon" }, icon("server")),
      el("div", { class: "hc-title" },
        el("div", { class: "hc-name" }, el("h3", { text: h.name }), badge(h.enabled ? h.state : "PAUSED")),
        el("div", { class: "hc-sub", text: h.role ? `${h.role} · ${subline(h)}` : subline(h) })),
      el("div", { class: "hc-seen", text: h.last_seen_at ? `reported ${ago(h.last_seen_at)}` : "never reported" })),
    h.last_seen_at ? el("div", { class: "metric-grid" }, ...hostTiles(h, limits))
      : el("p", { class: "muted", text: "The Node Agent has not reported yet (agent/README.md)." }),
    el("div", { class: "hc-foot" }, ...chips(h)),
    reasons.length ? el("div", { class: "hc-reasons" }, ...reasons) : null);
  node.addEventListener("click", open);
  node.addEventListener("keydown", (e) => { if (e.key === "Enter") open(); });
  return node;
}

// A compact host tile for the hosts list: state, name, CPU, memory, disk.
function hostTile(h) {
  const m = h.metrics || {};
  const lv = (check) => (live(h) ? levelOf(h.reasons, check) : "none");
  const cell = (label, value, detail, pctValue, level) => el("div", { class: "ht-metric" },
    el("div", { class: "k" }, el("span", { text: label }), el("strong", { text: value })), bar(pctValue, level),
    el("div", { class: "d", text: detail || "" }));
  const gib = (n) => (num(n) ? (n / 2 ** 30).toFixed(n >= 100 * 2 ** 30 ? 0 : 1) : "?");
  const memText = num(m.mem_total_bytes) && num(m.mem_available_bytes) ? `${gib(m.mem_total_bytes - m.mem_available_bytes)}/${gib(m.mem_total_bytes)} GiB` : "";
  const disk = m.disk;
  const diskText = disk && num(disk.total_bytes) ? `${gib(disk.total_bytes - disk.free_bytes)}/${gib(disk.total_bytes)} GiB` : "";
  const node = el("article", { class: `host-tile tone-${h.enabled ? stateClass(h.state) : "none"}`, tabindex: 0, role: "link", "data-name": `${h.name} ${h.role} ${h.hostname || ""}`.toLowerCase() },
    el("div", { class: "ht-head" }, el("span", { class: "ht-state", title: h.state }), el("div", { class: "ht-icon" }, icon("server")),
      el("div", { class: "hc-title" }, el("div", { class: "ht-name", text: h.name }), el("div", { class: "ht-sub", text: subline(h) })),
      badge(h.enabled ? h.state : "PAUSED")),
    el("div", { class: "ht-role", text: h.role || "" }),
    el("div", { class: "ht-metrics" },
      cell("CPU", percent(m.cpu_used_pct), num(m.cpu_count) ? `${m.cpu_count} cores` : "", m.cpu_used_pct, lv("cpu")),
      cell("Memory", percent(m.mem_used_pct), memText, m.mem_used_pct, lv("memory")),
      cell("Disk", percent(disk ? disk.used_pct : m.disk_used_pct_max), disk ? `${diskText} on ${disk.mount}` : "", disk ? disk.used_pct : m.disk_used_pct_max, disk ? lv(`disk:${disk.mount}`) : "ok")),
    el("div", { class: "sub", text: h.last_seen_at ? `reported ${ago(h.last_seen_at)}` : "never reported" }));
  const open = () => { location.hash = `#/hosts/${h.id}`; };
  node.addEventListener("click", open);
  node.addEventListener("keydown", (e) => { if (e.key === "Enter") open(); });
  return node;
}

function listPage(result) {
  const hosts = result.ok ? result.value.hosts : [];
  const counts = { ok: 0, warn: 0, crit: 0, none: 0 };
  for (const h of hosts) counts[h.enabled ? stateClass(h.state) : "none"] += 1;
  const grid = el("div", { class: "host-tiles" }, ...worstFirst(hosts).map(hostTile));
  const apply = () => {
    for (const t of grid.children) t.hidden = Boolean(filter) && !t.dataset.name.includes(filter.toLowerCase());
  };
  const search = el("input", { type: "search", placeholder: "Search hosts by name, role or hostname", value: filter, "aria-label": "Search hosts" });
  search.addEventListener("input", () => { filter = search.value.trim(); apply(); });
  apply();
  return el("div", {}, tokenNotice(),
    pageHead("Fleet", "Hosts", result.ok
      ? `${hosts.length} enrolled · ${counts.ok} healthy · ${counts.warn + counts.crit} need attention · ${counts.none} without current data`
      : "Could not load the hosts."),
    result.ok ? null : errorBox(result.error, "hosts"),
    el("div", { class: "toolbar" }, el("label", { class: "search" }, icon("search"), search),
      el("span", { class: "count-note", text: `${hosts.length} host${hosts.length === 1 ? "" : "s"}` })),
    hosts.length ? grid : empty("No hosts yet. Add one below, then install the Node Agent on it (agent/README.md)."),
    card("Add a host", "plus", {}, el("p", { class: "sub", text: "Sentinel issues an agent token for it, shown once, with the install command." }), addForm()));
}

// --- A host's page -------------------------------------------------------------------------------------------------

function series(samples, pick) { return samples.map((s) => [Date.parse(s.observed_at), pick(s.metrics || {})]); }

function inventory(m, h) {
  const rows = [];
  const required = new Set(m.containers_required || []);
  const mac = String((m.platform || {}).os || "").startsWith("macOS"); // agent 0.4 on a Mac: launchd, not systemd
  const statusRow = (level, iconName, name, tags, detail, right) => el("div", { class: `status-row lvl-${level}` },
    el("span", { class: "row-icon" }, icon(iconName)),
    el("div", { class: "row-main" }, el("div", { class: "row-name" }, name, ...tags), el("div", { class: "row-detail", text: detail })),
    el("div", { class: "row-right", text: right }));
  if (m.docker_stopped) rows.push(statusRow("warn", "container", "Docker", [], "not running: containers are not read (asking would start it)", "stopped"));
  for (const [name, c] of Object.entries(m.containers || {})) {
    const running = c.state === "running";
    const level = running ? (c.health === "unhealthy" ? (required.has(name) ? "crit" : "warn") : "ok") : required.has(name) ? "crit" : "none";
    rows.push(statusRow(level, "container", name, [required.has(name) ? el("span", { class: "badge s-VALID", text: "required" }) : null],
      `${c.image || ""}`, `${c.status || c.state}${c.health && c.health !== "none" ? `, ${c.health}` : ""}`));
  }
  for (const [unit, state] of Object.entries(m.units || {})) {
    rows.push(statusRow(state === "running" ? "ok" : state === "stopped" ? "crit" : "warn", "unit", unit, [], mac ? "launchd service" : "systemd service", state));
  }
  for (const d of m.serial_devices || []) {
    rows.push(statusRow("ok", "plug", d.tty, [], `${d.product || "?"} (${d.vendor_id || "?"}:${d.product_id || "?"})${d.serial ? `, serial ${d.serial}` : ""}`, "attached"));
  }
  // Agent 0.5: every USB device; those with a serial port are already listed above under their port.
  for (const d of (m.usb_devices || []).filter((u) => !(u.ttys || []).length)) {
    rows.push(statusRow("ok", "plug", d.product || `${d.vendor_id || "?"}:${d.product_id || "?"}`, [],
      `USB ${d.port} \u00B7 ${d.manufacturer ? `${d.manufacturer}, ` : ""}${d.vendor_id || "?"}:${d.product_id || "?"}${d.serial ? `, serial ${d.serial}` : ""}`, "attached"));
  }
  for (const [spec, ttys] of Object.entries(m.devices_required || {})) {
    if (!ttys.length) rows.push(statusRow("crit", "plug", spec, [el("span", { class: "badge s-VALID", text: "required" })], "required serial device", "NOT ATTACHED"));
  }
  if (!rows.length) return null;
  const bad = rows.filter((r) => r.classList.contains("lvl-crit") || r.classList.contains("lvl-warn")).length;
  return card("Inventory", "container", { cls: "span-2", note: bad ? `${bad} need attention` : "all operational" },
    el("div", { class: "status-list" }, ...rows));
}

function topProcesses(m) {
  const top = m.top_processes;
  if (!Array.isArray(top) || !top.length) {
    return card("Top processes", "processes", { cls: "span-2", note: "by memory" },
      el("p", { class: "muted", text: "Reported by agent 0.3 and later: re-run install.sh on the host to update the agent." }));
  }
  const most = Math.max(...top.map((t) => t.rss_bytes || 0), 1);
  return card("Top processes", "processes", { cls: "span-2", note: num(m.process_count) ? `${m.process_count} running · by memory` : "by memory" },
    el("div", { class: "hbar-list" }, ...top.map((t, i) => {
      const fill = el("span");
      fill.style.width = `${Math.max(2, (100 * t.rss_bytes) / most)}%`;
      return el("div", { class: "hbar-row" }, el("span", { class: "rank", text: String(i + 1).padStart(2, "0") }),
        el("span", { class: "name", text: t.count > 1 ? `${t.name} ×${t.count}` : t.name, title: t.name }), el("div", { class: "hbar" }, fill),
        el("span", { class: "val", text: size(t.rss_bytes, 2) }));
    })));
}

function storage(m, h, limits) {
  const mounts = Object.entries(m.disks || {});
  return card("Storage", "storage", { cls: "span-2", note: "mounted filesystems" },
    mounts.length ? el("div", {}, ...mounts.map(([mount, d]) => {
      const level = d.read_only ? "crit" : live(h) ? levelOf(h.reasons, `disk:${mount}`) : "none";
      const used = num(d.total_bytes) && num(d.free_bytes) ? d.total_bytes - d.free_bytes : null;
      return el("div", { class: "mount" },
        el("div", { class: "mount-head" }, el("strong", { text: mount }), d.read_only ? el("span", { class: "badge s-CRITICAL", text: "read-only" }) : null,
          el("span", { class: "right", text: used !== null ? `${size(used)} / ${size(d.total_bytes)}` : "-" }), el("span", { class: `badge s-${level === "ok" ? "HEALTHY" : level === "warn" ? "DEGRADED" : level === "crit" ? "CRITICAL" : "UNKNOWN"}`, text: percent(d.used_pct, 1) })),
        bar(d.used_pct, level, limits.disk),
        el("div", { class: "mount-sub", text: `${size(d.free_bytes)} free · inodes ${percent(d.inodes_used_pct, 1)} used` }));
    })) : el("p", { class: "muted", text: "No filesystems reported." }));
}

function kernelCard(m, h) {
  const pairs = [];
  if (m.time_synced !== undefined) pairs.push(["Clock", `${m.time_synced ? "synchronised" : "NOT synchronised"}${m.time_sync_source ? ` (${m.time_sync_source})` : ""}`]);
  if (num(h.clock_skew_s)) pairs.push(["Offset from Sentinel", `${h.clock_skew_s >= 0 ? "+" : ""}${h.clock_skew_s} s`]);
  if (m.oom_kills_1h !== undefined) pairs.push(["OOM kills", `${m.oom_kills_1h} last hour · ${m.oom_kills_since_boot} since boot`]);
  for (const [dev, n] of Object.entries(m.fs_errors || {})) pairs.push([`FS errors ${dev}`, `${n} since mount`]);
  if (m.kernel_tainted) pairs.push(["Kernel", m.kernel_tainted.oops ? "OOPS since boot" : m.kernel_tainted.warning ? "warning since boot" : "no oops or warning"]);
  if (m.throttling) pairs.push(["Power", m.throttling.under_voltage_now ? "UNDER-VOLTAGE now" : m.throttling.throttled_now ? "throttled now" : "no under-voltage"]);
  pairs.push(["Interfaces", Object.entries(m.interfaces || {}).filter(([n]) => !/^(veth|br-|docker)/.test(n)).map(([n, s]) => `${n} ${s}`).join(", ") || "-"]);
  return card("Clock and kernel", "kernel", {}, kv(pairs));
}

function agentCard(h, latest) {
  return card("Agent", "shield", {}, kv([
    ["Version", h.agent_version || "-"], ["Hostname", h.hostname || "-"], ["Last report", ago(h.last_seen_at)],
    ["Metrics observed", ago(latest.observed_at)], ["Boot id", h.boot_id ? `${h.boot_id.slice(0, 8)}...` : "-"],
    ["Monitoring", h.enabled ? "enabled" : "disabled"], ["Enrolled", ago(h.created_at)]]));
}

// Minimum, average and maximum over the history range shown, from the samples already fetched for the charts.
const STATS = [["CPU", "cpu", (x) => x.cpu_used_pct, (v) => `${v.toFixed(0)}%`], ["Memory", "mem", (x) => x.mem_used_pct, (v) => `${v.toFixed(0)}%`],
  ["Temperature", "temp", (x) => x.temp_c, (v) => `${v.toFixed(0)} °C`], ["Load (1 min)", "load", (x) => x.load_1m, (v) => v.toFixed(2)]];

// Min / average / max over the range shown, and what is usual (the 10th-90th percentile of 7 days of hourly averages).
function rangeStats(samples, hours, usual) {
  const rows = STATS.map(([label, key, pick, fmt]) => {
    const long = rangeH > 24;
    const avgs = long ? hours.map((r) => (Array.isArray(r[key]) ? r[key][0] : r[key])).filter(num) : samples.map((s) => pick(s.metrics || {})).filter(num);
    const peaks = long ? hours.map((r) => (Array.isArray(r[key]) ? r[key][1] : r[key])).filter(num) : avgs;
    if (!avgs.length) return null;
    const u = usual && usual[key];
    return row(null, td(label), td(fmt(Math.min(...avgs)), "num"), td(fmt(avgs.reduce((a, b) => a + b, 0) / avgs.length), "num"),
      td(fmt(Math.max(...peaks)), "num"), td(u ? `${fmt(u.p10)} – ${fmt(u.p90)}` : "-", "num"));
  }).filter(Boolean);
  if (!rows.length) return null;
  return el("div", { class: "range-stats" }, el("h3", { text: `Last ${rangeLabel(rangeH)}${rangeH > 24 ? " (hourly)" : ""}` }),
    table(["", "Min", "Average", "Max", "Usual (7 d)"], rows, "events"));
}

// Days of hourly rollups (S8): averages and peaks, disk use per filesystem.
function hourly(hours, pick) { return hours.map((r) => [Date.parse(r.hour) + 1800 * 1000, pick(r)]); }
const pair = (key, i) => (r) => (Array.isArray(r[key]) ? r[key][i] : null);

function rollupCharts(hours, limits) {
  const span = `last ${rangeLabel(rangeH)}`;
  const mounts = [...new Set(hours.flatMap((r) => Object.keys(r.disks || {})))].slice(0, 4);
  const mountColors = ["disk", "write", "load", "rx"];
  return [
    areaChart("CPU usage", [{ label: "average", color: "cpu", points: hourly(hours, pair("cpu", 0)) },
      { label: "peak", color: "load", points: hourly(hours, pair("cpu", 1)) }], { unit: "%", max: 100, marks: limits.cpu, iconName: "cpu", sub: `${span} · hourly average and peak` }),
    areaChart("Memory usage", [{ label: "Memory", color: "mem", points: hourly(hours, pair("mem", 0)) }], { unit: "%", max: 100, marks: limits.memory, iconName: "memory", sub: `${span} · hourly average` }),
    mounts.length ? areaChart("Disk used", mounts.map((mount, i) => ({ label: mount, color: mountColors[i], points: hourly(hours, (r) => r.disks && r.disks[mount]) })),
      { unit: "%", max: 100, marks: limits.disk, iconName: "disk", sub: `${span} · per filesystem, end of each hour` }) : null,
    hours.some((r) => r.temp) ? areaChart("Temperature", [{ label: "average", color: "temp", points: hourly(hours, pair("temp", 0)) },
      { label: "peak", color: "accent", points: hourly(hours, pair("temp", 1)) }], { unit: "°C", marks: limits.temperature, iconName: "temperature", sub: `${span} · hourly` }) : null,
    areaChart("Load average", [{ label: "1 min", color: "load", points: hourly(hours, (r) => r.load) }], { iconName: "load", sub: `${span} · hourly average`, format: (v) => v.toFixed(2) }),
    hours.some((r) => r.net) ? areaChart("Network traffic", [{ label: "in", color: "rx", points: hourly(hours, pair("net", 0)) },
      { label: "out", color: "tx", points: hourly(hours, pair("net", 1)) }], { iconName: "network", sub: `${span} · hourly average`, format: rate }) : null,
    hours.some((r) => r.io) ? areaChart("Disk I/O", [{ label: "read", color: "read", points: hourly(hours, pair("io", 0)) },
      { label: "write", color: "write", points: hourly(hours, pair("io", 1)) }], { iconName: "io", sub: `${span} · hourly average`, format: rate }) : null,
  ];
}

function detailPage(h, history, trends, investigation, rerender) {
  const latest = h.latest || { metrics: {}, errors: [] };
  const m = latest.metrics || {};
  const limits = h.limits || {};
  const lv = (check) => (live(h) ? levelOf(h.reasons, check) : "none");
  const id = encodeURIComponent(h.id);
  const tone = h.enabled ? stateClass(h.state) : "none";
  const actions = [
    action("Edit", async () => { editing = h.id; navigate(location.hash); }, { cls: "small ghost", title: "Rename the host or change its role" }),
    action("Rotate agent token", async () => {
      const r = await api(`/api/v1/hosts/${id}/rotate-token`, { body: {} });
      issued = { title: `New agent token for ${r.host}`, token: r.token, install: r.install };
      navigate(location.hash);
    }, { cls: "small ghost", confirmText: `Revoke ${h.name}'s current agent token and issue a new one? The agent stops reporting until it has the new token.` }),
    action(h.enabled ? "Disable" : "Enable", async () => { await api(`/api/v1/hosts/${id}`, { method: "PATCH", body: { enabled: !h.enabled } }); navigate(location.hash); },
      { cls: "small ghost", confirmText: h.enabled ? `Stop monitoring ${h.name}? Its agent's reports will be refused.` : null }),
    action("Remove", async () => {
      if (window.prompt(`Remove ${h.name} with its metrics and events? Type its name to confirm.`) !== h.name) return;
      await api(`/api/v1/hosts/${id}`, { method: "DELETE" });
      navigate("#/hosts");
    }, { cls: "small danger" }),
  ];
  const platform = m.platform || {};
  const memUsed = num(m.mem_total_bytes) && num(m.mem_available_bytes) ? m.mem_total_bytes - m.mem_available_bytes : null;
  const shownMount = h.metrics && h.metrics.disk ? h.metrics.disk.mount : null; // the core's choice (rule, "/", fullest)
  const fullest = shownMount && m.disks && m.disks[shownMount] ? [shownMount, m.disks[shownMount]]
    : Object.entries(m.disks || {}).sort((a, b) => (b[1].used_pct ?? 0) - (a[1].used_pct ?? 0))[0];
  const samples = history.samples || [];
  const hasNet = samples.some((s) => s.metrics && s.metrics.net);
  const hasIo = samples.some((s) => s.metrics && s.metrics.disk_io);
  const reasons = (h.reasons || []).map((r) => el("li", {}, badge(r.level), " ", el("strong", { text: r.check }),
    el("span", { class: "muted", text: `  observed ${r.observed}, expected ${r.expected}` })));
  const rangeButtons = el("div", { class: "range", role: "group", "aria-label": "History range" }, ...RANGES.map((hrs) =>
    el("button", { type: "button", class: hrs === rangeH ? "on" : "", text: rangeLabel(hrs), onclick: () => { rangeH = hrs; rerender(); } })));
  const hours = trends.hours || [];
  const long = rangeH > 24;
  const subtitle = [h.role, h.hostname, platform.os, h.agent_version ? `agent ${h.agent_version}` : null].filter(Boolean).join(" · ");
  const head = pageHead("Host", h.name, subtitle || "No report yet", badge(h.enabled ? h.state : "PAUSED"), ...actions);
  head.classList.add(`tone-${tone}`);

  return el("div", {}, tokenNotice(),
    el("a", { class: "back", href: "#/hosts" }, icon("back"), "All hosts"),
    head,
    editPanel(h),
    reasons.length ? panel("Why it is not healthy", {}, el("ul", { class: "reasons" }, ...reasons))
      : !h.last_seen_at ? panel("Waiting for the agent", {}, el("p", { class: "muted", text: "The Node Agent has not reported yet. Install it with the command shown when the host was added (agent/README.md)." })) : null,
    h.last_seen_at ? el("div", { class: "grid grid-4" },
      card("Platform", "platform", {},
        el("div", { class: "platform-os", text: platform.os || "Linux" }),
        el("div", { class: "platform-sub", text: platform.board || platform.cpu_model || (platform.os ? "system" : "OS and kernel: agent 0.3") }),
        kv([["Kernel", platform.kernel], ["Arch", platform.arch], ["Uptime", compactUptime(m.uptime_s)], ["Processes", m.process_count]])),
      card("CPU", "cpu", {},
        el("div", { class: `big lvl-${lv("cpu")}` }, percent(m.cpu_used_pct, 1)), el("div", { class: "big-label", text: "CPU used" }),
        bar(m.cpu_used_pct, lv("cpu"), limits.cpu),
        kv([["Cores", m.cpu_count], ["Load", num(m.load_1m) ? `${m.load_1m} · ${m.load_5m} · ${m.load_15m}` : "-"], ["Temp", num(m.temp_c) ? `${m.temp_c} °C` : null]])),
      card("Memory", "memory", {},
        el("div", { class: "big" }, percent(m.mem_used_pct, 1)), el("div", { class: "big-label", text: "utilisation" }),
        bar(m.mem_used_pct, lv("memory"), limits.memory),
        kv([["Used", memUsed !== null ? size(memUsed, 2) : null], ["Free", size(m.mem_available_bytes, 2)], ["Total", size(m.mem_total_bytes, 2)],
          ["Swap", m.swap_dynamic ? `${size(m.swap_used_bytes)} used (grows as needed)` : m.swap_total_bytes ? `${percent(m.swap_used_pct, 1)} of ${size(m.swap_total_bytes)}` : "off"]])),
      card("Disk", "disk", { note: fullest ? fullest[0] : "" },
        el("div", { class: "big" }, percent(fullest && fullest[1].used_pct, 1)), el("div", { class: "big-label", text: "used · more under Storage" }),
        bar(fullest && fullest[1].used_pct, fullest ? lv(`disk:${fullest[0]}`) : "none", limits.disk),
        kv([["Free", fullest ? size(fullest[1].free_bytes, 2) : null], ["Total", fullest ? size(fullest[1].total_bytes, 2) : null],
          ["Disk I/O", num(m.disk_io && m.disk_io.read_bps) ? `↓ ${rate(m.disk_io.read_bps)} ↑ ${rate(m.disk_io.write_bps)}` : null]]))) : null,
    h.last_seen_at ? el("div", { class: "grid grid-4" },
      inventory(m, h) || card("Inventory", "container", { cls: "span-2" }, el("p", { class: "muted", text: "No containers, services or devices reported for this host (install.sh --docker --units --devices)." })),
      card("System resources", "load", { cls: "span-2", note: "now, against Sentinel's limits" },
        el("div", { class: `gauges gauges-${num(m.temp_c) ? 4 : 3}` },
          gauge("CPU", m.cpu_used_pct, { level: lv("cpu"), marks: limits.cpu }),
          gauge("Memory", m.mem_used_pct, { level: lv("memory"), marks: limits.memory }),
          gauge("Disk", fullest && fullest[1].used_pct, { level: fullest ? lv(`disk:${fullest[0]}`) : "none", marks: limits.disk }),
          num(m.temp_c) ? gauge("Temp", m.temp_c, { unit: "°C", level: lv("temperature"), marks: limits.temperature }) : null),
        rangeStats(samples, hours, trends.usual))) : null,
    h.last_seen_at ? el("div", { class: "grid grid-2 grid-top" },
      forecastCard(trends.risks || [], trends.policy ? `critical within ${trends.policy.warn_days} d warns · from ${trends.policy.window_days} d of hourly data` : null),
      investigationCard(investigation, { host_id: h.id }, rerender)) : null,
    h.last_seen_at ? el("div", { class: "section-title" }, el("h2", { text: "History" }),
      el("span", { class: "count-pill", text: long ? `${hours.length} hours` : `${samples.length} samples` }), rangeButtons) : null,
    h.last_seen_at && long ? el("div", { class: "charts" }, ...rollupCharts(hours, limits)) : null,
    h.last_seen_at && !long ? el("div", { class: "charts" },
      areaChart("CPU usage", [{ label: "CPU", color: "cpu", points: series(samples, (x) => x.cpu_used_pct) }], { unit: "%", max: 100, marks: limits.cpu, iconName: "cpu", sub: `last ${rangeH} h · %` }),
      areaChart("Memory usage", [{ label: "Memory", color: "mem", points: series(samples, (x) => x.mem_used_pct) }], { unit: "%", max: 100, marks: limits.memory, iconName: "memory", sub: `last ${rangeH} h · %` }),
      num(m.temp_c) ? areaChart("Temperature", [{ label: "Temp", color: "temp", points: series(samples, (x) => x.temp_c) }], { unit: "°C", marks: limits.temperature, iconName: "temperature", sub: `last ${rangeH} h · °C` }) : null,
      areaChart("Load average", [{ label: "1 min", color: "load", points: series(samples, (x) => x.load_1m) }], { iconName: "load", sub: `last ${rangeH} h · 1-minute load`, format: (v) => v.toFixed(2) }),
      hasNet ? areaChart("Network traffic", [
        { label: "in", color: "rx", points: series(samples, (x) => x.net && x.net.rx_bps) },
        { label: "out", color: "tx", points: series(samples, (x) => x.net && x.net.tx_bps) }], { iconName: "network", sub: `last ${rangeH} h · physical interfaces`, format: rate }) : null,
      hasIo ? areaChart("Disk I/O", [
        { label: "read", color: "read", points: series(samples, (x) => x.disk_io && x.disk_io.read_bps) },
        { label: "write", color: "write", points: series(samples, (x) => x.disk_io && x.disk_io.write_bps) }], { iconName: "io", sub: `last ${rangeH} h · physical disks`, format: rate }) : null,
      !hasNet && !hasIo ? el("div", { class: "chart-card" }, el("div", { class: "chart-head" }, el("span", { class: "chart-icon" }, icon("network")),
        el("div", { class: "chart-titles" }, el("div", { class: "chart-title", text: "Network and disk I/O" }))),
        el("div", { class: "chart-empty", text: "Reported by agent 0.3 and later: re-run install.sh on the host to update the agent." })) : null) : null,
    h.last_seen_at ? el("div", { class: "grid grid-4" }, topProcesses(m), storage(m, h, limits)) : null,
    h.last_seen_at ? el("div", { class: "grid grid-2" }, kernelCard(m, h), agentCard(h, latest)) : null,
    latest.errors && latest.errors.length ? panel("Collector errors (from the agent)", {}, ...latest.errors.map((e) => el("p", { class: "error", text: `${e.collector}: ${e.message}` }))) : null,
    card("Events", "clock", { note: "state changes, reboots, enrolment" },
      (h.events || []).length ? table(null, h.events.map((e) => row(null, td(ago(e.at)), td(e.event),
        td(e.from && e.to ? `${e.from} -> ${e.to}` : "", "sub"))), "events") : el("p", { class: "muted", text: "None." })));
}

export async function render([id], rerender) {
  if (!id) return listPage((await settle([api("/api/v1/hosts")]))[0]);
  const since = new Date(Date.now() - rangeH * 3600 * 1000).toISOString();
  const path = encodeURIComponent(id);
  const [one, history, trends, investigations] = await settle([api(`/api/v1/hosts/${path}`),
    rangeH > 24 ? Promise.resolve({ samples: [] })
      : api(`/api/v1/hosts/${path}/metrics?since=${encodeURIComponent(since)}&limit=2000&fields=cpu_used_pct,mem_used_pct,temp_c,load_1m,net,disk_io`),
    api(`/api/v1/hosts/${path}/trends?days=${rangeH > 24 ? rangeH / 24 : 7}`),
    api(`/api/v1/investigations?subject_kind=host&subject_id=${path}&limit=1`)]);
  if (!one.ok) return el("div", {}, el("a", { class: "back", href: "#/hosts" }, icon("back"), "All hosts"), errorBox(one.error, "the host"));
  return detailPage(one.value, history.ok ? history.value : { samples: [] }, trends.ok ? trends.value : {},
    investigations.ok ? investigations.value.investigations[0] : null, rerender);
}
