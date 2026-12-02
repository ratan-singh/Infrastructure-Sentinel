// Notifications: remote channels (add, test, pause, remove) and the delivery history. In-app notifications are the
// incidents themselves (dashboard and board). A "board" channel is the Mosaico board's speaker (ADR-0021): the board
// collects its announcements while its Sentinel app is open, so its row says whether the board is listening.
import { action, ago, api, badge, el, empty, form, navigate, orError, pageHead, panel, row, settle, table, td } from "./ui.js";

function addForm() {
  const is = (k) => (v) => (v.kind || "telegram") === k;
  return form([
    { name: "kind", label: "Kind", type: "select", options: [["telegram", "Telegram"], ["webhook", "Webhook (Slack, Mattermost, ...)"], ["board", "Mosaico board (spoken alerts)"]], value: "telegram" },
    { name: "name", label: "Name", required: true, placeholder: "phone" },
    { name: "chat_id", label: "Chat id", placeholder: "123456789", hint: "your chat with the bot (send it a message first)", show: is("telegram") },
    { name: "token", label: "Bot token", type: "password", placeholder: "123456:ABC...", hint: "from @BotFather; stored in a private file, never shown again", show: is("telegram") },
    { name: "url", label: "Webhook URL", placeholder: "https://hooks.example/...", show: is("webhook") },
    { name: "bearer", label: "Bearer token (optional)", type: "password", show: is("webhook") },
    { name: "speech", label: "On the board", type: "select", options: [["yes", "chime, then the alert spoken"], ["no", "chime only (text on screen)"]], value: "yes", show: is("board"), hint: "speech uses the AI provider's voice; the board's Sentinel app must be open" },
    { name: "min_severity", label: "Send", type: "select", options: [["WARNING", "warnings and critical"], ["CRITICAL", "critical only"]], value: "WARNING" },
  ], async (v) => {
    const kind = v.kind || "telegram";
    const body = { name: v.name, kind, min_severity: v.min_severity || "WARNING" };
    if (kind === "telegram") { body.chat_id = v.chat_id; body.secret = v.token; }
    else if (kind === "board") { body.speech = (v.speech || "yes") === "yes"; }
    else { body.url = v.url; if (v.bearer) body.secret = v.bearer; }
    await api("/api/v1/notifications/channels", { body });
    navigate("#/notifications");
  }, { submitLabel: "Add channel" });
}

// The board's row: is it asking for its announcements, and are they spoken?
function boardLine(c) {
  const b = c.board || {};
  const listening = b.listening ? `listening (asked ${ago(b.last_seen_at)})`
    : b.last_seen_at ? `not listening since ${ago(b.last_seen_at)}: open Sentinel on the board, voice on (More tab)`
      : "not listening yet: open Sentinel on the board, voice on (More tab)";
  const speech = c.speech === false ? "chime only" : b.speech_problem || "chime and speech";
  return `board speaker \u00B7 ${listening} \u00B7 ${speech}`;
}

function channels(list) {
  if (!list.length) return empty("No remote channel: incidents show on the dashboard and the board only.");
  return table(["Channel", "Sends", "Status", "Last success", "Last failure", ""], list.map((c) => {
    const id = encodeURIComponent(c.id);
    const sub = c.kind === "board" ? boardLine(c) : `${c.kind} ${c.target || ""}`;
    return row(null,
      td(el("div", {}, el("div", { text: c.name }), el("div", { class: "sub", text: sub }))),
      td(c.min_severity === "CRITICAL" ? "critical only" : "warnings and critical"),
      td(badge(!c.enabled ? "PAUSED" : c.failing ? "FAILED" : "HEALTHY")),
      td(ago(c.last_success_at)),
      td(c.last_failure_at ? `${ago(c.last_failure_at)}: ${c.last_error || ""}` : "-", "sub"),
      td(el("span", { class: "actions" },
        action("Test", async () => {
          const r = await api(`/api/v1/notifications/channels/${id}/test`, { body: {} });
          window.alert(r.queued ? `Test queued: the board says it within about 15 s if its Sentinel app is open with voice alerts on. The result shows under Deliveries.`
            : r.delivered ? `Test message delivered to ${c.name}.` : `Test failed: ${r.error}`);
          navigate(location.hash);
        }),
        action(c.enabled ? "Pause" : "Resume", async () => {
          await api(`/api/v1/notifications/channels/${id}`, { method: "PATCH", body: { enabled: !c.enabled } });
          navigate(location.hash);
        }, { cls: "small ghost" }),
        action("Remove", async () => { await api(`/api/v1/notifications/channels/${id}`, { method: "DELETE" }); navigate(location.hash); },
          { cls: "small danger", confirmText: `Remove channel ${c.name} and its delivery history?` }))));
  }));
}

export async function render() {
  const [data] = await settle([api("/api/v1/notifications?limit=50")]);
  const channelsList = data.ok ? data.value.channels : [];
  const failing = channelsList.filter((c) => c.enabled && c.failing).length;
  const head = pageHead("Alerts", "Notifications", data.ok
    ? `${channelsList.length} channel${channelsList.length === 1 ? "" : "s"}${failing ? ` \u00B7 ${failing} failing` : ""} \u00B7 incidents are sent here with severity routing, quiet hours, cooldown and reminders`
    : "");
  head.classList.add(`tone-${failing ? "crit" : channelsList.length ? "ok" : "none"}`);
  return el("div", {}, head,
    panel("Channels", {}, orError(data, "channels", (d) => channels(d.channels)),
      el("h3", { text: "Add a channel" }), addForm()),
    panel("Deliveries", { note: "newest first" }, orError(data, "deliveries", (d) => d.notifications.length
      ? table(["When", "Channel", "Event", "Status", "Attempts", "Detail"], d.notifications.map((m) => row(
        m.incident_id ? () => { location.hash = `#/incidents/${m.incident_id}`; } : null,
        td(ago(m.created_at)), td(m.channel), td(m.event), td(badge(m.status)), td(String(m.attempts), "num"),
        td(m.error || m.reason || (m.message ? m.message.slice(0, 120) : ""), "sub"))))
      : empty("Nothing sent yet."))));
}
