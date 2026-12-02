-- Infrastructure Sentinel: board console v3, the "Arc Reactor" HUD (ADR-0022; builds on ADR-0017, ADR-0014, ADR-0007).
--
-- A top bar (back, title, LIVE), a strip that speaks up only when something needs you, the body, and five tabs:
--   Home     the HUD: a ring segment per host and per service, healthy count, the worst system called out, voice
--   Systems  every host and service, worst first; a host (arc gauges, why it is not healthy, last hour, inventory,
--            facts) or a service (status, latency, answered share, last hour, observed)
--   Alerts   incidents, open first; an incident (gauge, timeline, suggested check, hold to acknowledge)
--   Ready    readiness profiles as segmented rings; a profile's requirements (hold to re-check)
--   More     voice alerts, connection, server, version; refresh; close the app
-- While a critical alert is spoken, a takeover screen shows it (sentinel_alert). The instrument palette: quiet when
-- normal (ice white, steel), amber and red only for Sentinel's own levels; grey when not live. Each screen is built
-- once and updated in place, and rebuilt only when what it lists changes. Rings, gauges and icons are drawn with the
-- line widget; text uses Sentinel Display (from Orbitron) and Rajdhani (fonts/, ASCII subsets), or the board's font if they cannot load.
--
-- Launched from the Mosaico app launcher (which names the job itself); this script never assumes its own job name.
-- Network calls run in scripts/net.lua as async job "sentinel_net", one at a time; this loop only reads its result
-- file. Spoken alerts (ADR-0021): sentinel_voice asks Sentinel what to say after each summary and plays it with
-- scripts/voice.lua (async job "sentinel_voice"). Staleness is measured with system.millis() (monotonic uptime).
-- Modules beside this file (the board refuses a Lua script above its size limit): sentinel_base (constants, pure
-- helpers), sentinel_widgets (panels, HUD drawing, updates), sentinel_home (Home), sentinel_lab (Systems, host and
-- service pages), sentinel_ops (Alerts, Ready, More), sentinel_voice (spoken alerts) and sentinel_alert (takeover);
-- all share the `app` table below. API contract: docs/api-v1.md.
local lvgl, storage, json = require("lvgl"), require("storage"), require("json")
local thread, delay, system = require("thread"), require("delay"), require("system")
local B = require("sentinel_base")

local SCRIPTS = assert(debug.getinfo(1, "S").source:match("^@(.*)/[^/]+$"))
local APP_DIR = SCRIPTS:match("^(.*)/scripts$") or SCRIPTS
local CONFIG = APP_DIR .. "/config.json"
local CACHE = storage.join_path(storage.get_root_dir(), "cache", "sentinel")
local RESULT = CACHE .. "/result.json"
local JOB = "sentinel_net"
local SUMMARY_PATH = "/api/v1/device/summary"
local APP_VERSION = B.APP_VERSION
local SYSTEMS_PATH = B.SYSTEMS_PATH
local INCIDENTS_PATH = B.INCIDENTS_PATH
local READINESS_PATH = B.READINESS_PATH
local TICK_MS = B.TICK_MS
local RENDER_EVERY_MS = B.RENDER_EVERY_MS
local REQUEST_TIMEOUT_MS = B.REQUEST_TIMEOUT_MS
local DEFAULT_POLL_S = B.DEFAULT_POLL_S
local DEFAULT_STALE_S = B.DEFAULT_STALE_S
local NOTE_MS = B.NOTE_MS
local C = B.C
local LEVEL_COLOR = B.LEVEL_COLOR
local LEVEL_BG = B.LEVEL_BG
local LEVEL_LINE = B.LEVEL_LINE
local LEVEL_TEXT = B.LEVEL_TEXT
local TITLES = B.TITLES
local TABS = B.TABS
local TAB_OF = B.TAB_OF
local X0 = B.X0
local CW = B.CW
local age_text = B.age_text
local plural = B.plural
local http_problem = B.http_problem
local parse_summary = B.parse_summary
local parse_doc = B.parse_doc
local lab_counts = B.lab_counts
local one_line = B.one_line
local chars = B.chars
local fit = B.fit
local clean_text = B.clean_text

-- State (shared with the modules through `app`) ---------------------------------------------------------

local app = {
    running = true,
    cfg = nil, cfg_error = nil,
    current = nil, -- last valid summary: { state, poll_s, stale_s, lab, readiness }
    last_ok_ms = nil, -- system.millis() of the last successful summary
    last_error = nil, -- why the most recent summary attempt failed (nil once one succeeds)
    poll_ms = DEFAULT_POLL_S * 1000, stale_ms = DEFAULT_STALE_S * 1000,
    inflight = nil, -- the request in progress: { kind, path, method, body, timeout, started, label }
    refresh_requested = false,
    view = "home", sel = {},
    docs = {}, -- per path: { doc, raw, at_ms, error }
    holding_until_ms = 0, -- a hold button is being pressed: do not rebuild it away under the finger
    dirty = true,
    ui = {}, fonts = {},
    seen = setmetatable({}, { __mode = "k" }), -- last values per widget, so LVGL is touched only on change
}
local next_poll_ms = 0
local action -- a queued action (acknowledge, re-check), sent before any poll
local notice, notice_color, notice_until_ms = nil, nil, 0
local view_next_ms = 0
local built_key -- what the body was built for; it is rebuilt only when this changes
local body_mode -- "home" (full width) or "page": where the body sits
local font_status = {} -- which faces loaded (diag.json)
local ui, fonts = app.ui, app.fonts

-- Files and configuration -------------------------------------------------------------------------

local function mkdirs(path)
    local cur = ""
    for part in path:gmatch("[^/]+") do
        cur = cur .. "/" .. part
        if not storage.exists(cur) then storage.mkdir(cur) end
    end
end

local function read_json_file(path)
    local ok, value = pcall(function() return json.decode(storage.read_file(path)) end)
    return ok and type(value) == "table" and value or nil
end

local function load_config()
    local c = read_json_file(CONFIG)
    if not c then return nil, "config.json is missing or unreadable - redeploy the app" end
    if type(c.server) ~= "string" or not c.server:match("^https?://[%w%.%-:%[%]]+$") then
        return nil, "config.json has no valid server address - redeploy the app"
    end
    if type(c.token) ~= "string" or #c.token ~= 48 or not c.token:match("^sntl_[%w_%-]+$") then
        return nil, "config.json has no valid device token - redeploy the app"
    end
    return c
end

-- LIVE, STALE, WAITING or NO_DATA, from the time since the last *successful* summary (ADR-0007).
local function connection_state(now_ms)
    if app.last_ok_ms == nil then
        return app.last_error and "NO_DATA" or "WAITING"
    end
    if now_ms - app.last_ok_ms > app.stale_ms then return "STALE" end
    return "LIVE"
end

-- Navigation and data -----------------------------------------------------------------------------

local function set_notice(text, color, now_ms)
    notice, notice_color, notice_until_ms = text, color or C.muted, now_ms + NOTE_MS
    app.dirty = true
end

-- The path whose reply the current screen shows (nil for Settings, which uses the summary). Home and Systems both
-- show the systems list.
local function view_path()
    if app.view == "home" or app.view == "systems" then return SYSTEMS_PATH end
    if app.view == "system" then return SYSTEMS_PATH .. "/" .. app.sel.kind .. "/" .. app.sel.id end
    if app.view == "incidents" then return INCIDENTS_PATH end
    if app.view == "incident" then return INCIDENTS_PATH .. "/" .. app.sel.id end
    if app.view == "readiness" or app.view == "profile" then return READINESS_PATH end
    return nil
end

local function set_view(name, selection)
    app.view, app.sel = name, selection or {}
    view_next_ms, built_key, app.dirty = 0, nil, true
end

local function back()
    if app.view == "home" then app.running = false
    elseif app.view == "system" then set_view("systems")
    elseif app.view == "incident" then set_view("incidents")
    elseif app.view == "profile" then set_view("readiness")
    else set_view("home") end
end

local function is_live(now_ms)
    return connection_state(now_ms) == "LIVE"
end

-- Is a screen's own data fresh? (Fetched within the stale window, and the summary is live.)
local function doc_live(entry, now_ms)
    return entry ~= nil and entry.at_ms ~= nil and now_ms - entry.at_ms <= app.stale_ms and is_live(now_ms)
end

local function entry_of(path)
    return path and app.docs[path] or nil
end

-- Network job -------------------------------------------------------------------------------------

local function job_active()
    local ok, info = thread.get(JOB)
    local state = ok and type(info) == "string" and info:match("\nstatus=(%w+)")
    return state == "running" or state == "queued"
end

local function start_request(now_ms, req)
    if storage.exists(RESULT) then pcall(storage.remove, RESULT) end
    local ok, err = thread.start(SCRIPTS .. "/net.lua", {
        config = CONFIG, path = req.path, method = req.method or "GET", body = req.body, out = RESULT,
        timeout_ms = req.timeout or REQUEST_TIMEOUT_MS,
    }, { name = JOB, exclusive = JOB, replace = true, timeout_ms = (req.timeout or REQUEST_TIMEOUT_MS) + 5000 })
    if not ok then
        app.last_error = "Could not start the network job: " .. tostring(err):sub(1, 60)
        next_poll_ms, app.dirty = now_ms + app.poll_ms, true
        return
    end
    req.started = now_ms
    app.inflight, app.dirty = req, true
end

local function finish_summary(now_ms, res)
    local summary, problem
    if res and res.ok then summary, problem = parse_summary(res.body) else problem = res and res.problem end
    if summary then
        app.current, app.last_ok_ms, app.last_error = summary, now_ms, nil
        app.poll_ms = summary.poll_s * 1000
        -- Never treat data as live for less than two poll intervals, whatever the server says.
        app.stale_ms = math.max(summary.stale_s, 2 * summary.poll_s) * 1000
    else
        app.last_error = problem
    end
    next_poll_ms = now_ms + app.poll_ms
end

local function finish_doc(now_ms, req, res)
    local entry = app.docs[req.path] or {}
    app.docs[req.path] = entry
    local doc, problem
    if res and res.ok then doc, problem = parse_doc(res.body) else problem = res and res.problem end
    if doc then
        entry.doc, entry.at_ms, entry.error = doc, now_ms, nil
        if entry.raw ~= res.body then entry.raw = res.body end
    else
        entry.error = problem
    end
    if req.path == view_path() then view_next_ms = now_ms + app.poll_ms end
end

local function finish_action(now_ms, req, res)
    local doc, problem
    if res and res.ok then doc, problem = parse_doc(res.body) else problem = res and res.problem end
    if not doc then
        set_notice(req.label .. " failed: " .. tostring(problem), C.crit, now_ms)
        return
    end
    app.docs[req.store] = { doc = doc, raw = res.body, at_ms = now_ms }
    set_notice(req.done, C.ok, now_ms)
    next_poll_ms = now_ms -- refresh the status strip and counts at once
end

local function check_request(now_ms)
    local req = app.inflight
    local res
    if not storage.exists(RESULT) then
        if job_active() and now_ms - req.started < (req.timeout or REQUEST_TIMEOUT_MS) + 6000 then return end
        res = { ok = false, problem = "No answer from the network job" }
    else
        local raw = read_json_file(RESULT)
        pcall(storage.remove, RESULT)
        if not raw then
            res = { ok = false, problem = "Unreadable network result" }
        elseif raw.ok then
            res = { ok = true, body = raw.body }
        else
            res = { ok = false, problem = http_problem(raw.status, raw.error),
                status = math.floor(tonumber(raw.status) or 0) }
        end
    end
    app.inflight = nil
    if req.kind == "summary" then finish_summary(now_ms, res)
    elseif req.kind == "action" then finish_action(now_ms, req, res)
    elseif req.kind == "voice" or req.kind == "voice_test" or req.kind == "voice_report" then
        app.voice.finish(now_ms, req, res)
    else finish_doc(now_ms, req, res) end
    app.dirty = true
end

-- What to send next: a queued action, a voice confirmation or test, the summary when due, what to say (once Sentinel
-- answers), then the current screen's data when due.
local function schedule(now_ms)
    if action then
        local req = action
        action = nil
        return start_request(now_ms, req)
    end
    local voice_req = app.voice.urgent()
    if voice_req then return start_request(now_ms, voice_req) end
    if app.refresh_requested or now_ms >= next_poll_ms then
        app.refresh_requested = false
        return start_request(now_ms, { kind = "summary", path = SUMMARY_PATH })
    end
    voice_req = app.last_ok_ms and app.voice.poll(now_ms)
    if voice_req then return start_request(now_ms, voice_req) end
    local path = view_path()
    if path and now_ms >= view_next_ms then
        view_next_ms = now_ms + app.poll_ms -- also when it fails: retried on the next poll
        return start_request(now_ms, { kind = "doc", path = path })
    end
end

local function queue_action(now_ms, req)
    if action or (app.inflight and app.inflight.kind == "action") then
        return set_notice("Already sending - wait", C.muted, now_ms)
    end
    action = req
    set_notice(req.busy, C.muted, now_ms)
end

-- What the screen modules use from here.
app.set_view = set_view
app.is_live = is_live
app.doc_live = doc_live
app.entry_of = entry_of
app.view_path = view_path
app.queue_action = queue_action
app.set_notice = set_notice
app.connection_state = connection_state

-- Spoken alerts, then widgets and screens (each screen module fills `shape` and `build`), then the takeover.
app.voice = require("sentinel_voice")(app, B, { scripts = SCRIPTS, cache = CACHE })
local W = require("sentinel_widgets")(app, B)
local shape, build = {}, {}
require("sentinel_home")(app, B, W, shape, build)
require("sentinel_lab")(app, B, W, shape, build)
require("sentinel_ops")(app, B, W, shape, build)
local takeover = require("sentinel_alert")(app, B, W)

-- Widget helpers used by the frame below.
local upd = W.upd
local box = W.box

-- Chrome: top bar, strip, footer and tabs ---------------------------------------------------------

-- The title and the line under it: the screen, or what it shows.
local function heading()
    local entry = entry_of(view_path())
    local doc = entry and entry.doc
    if app.view == "system" then
        return fit(tostring(doc and doc.name or "SYSTEM"):upper(), 270, "h"),
            fit(tostring(doc and doc.sub or ""):upper(), 270, "lbl")
    end
    if app.view == "incident" then return "INCIDENT", fit(tostring(doc and doc.title or ""):upper(), 270, "lbl") end
    if app.view == "profile" then return "PROFILE", fit(tostring(app.sel.name or ""):upper(), 270, "lbl") end
    local sub = { home = "LAB OPS", systems = "WORST FIRST", incidents = "OPEN FIRST", readiness = "WORST FIRST",
        settings = "VOICE - CONNECTION" }
    return TITLES[app.view] or "SENTINEL", sub[app.view] or ""
end

-- The strip under the title, on every screen but Home: critical first, then staleness, then the lab in one line.
local function strip(now_ms)
    if not app.cfg then return "NOT CONFIGURED", C.crit_text, C.crit_bg, C.crit_line end
    local conn = connection_state(now_ms)
    if conn == "WAITING" then return "Connecting to Sentinel...", C.muted, C.card, C.line end
    if conn == "NO_DATA" then return "NO DATA - Sentinel has not answered", C.crit_text, C.crit_bg, C.crit_line end
    local inc = app.current and app.current.lab and app.current.lab.incidents
    local stale = conn == "STALE" and ("STALE - last update " .. age_text(now_ms - app.last_ok_ms) .. " ago") or nil
    if inc and inc.critical_unacked > 0 then
        local text = "! " .. inc.critical_unacked .. " CRITICAL, not acknowledged - tap"
        if stale then return text .. " (stale)", C.muted, C.card, C.line end
        return text, C.alert_text, C.alert, C.alert_line
    end
    if stale then return stale, C.warn_text, C.warn_bg, C.warn_line end
    if inc and inc.active > 0 then
        return plural(inc.active, "open incident") .. " - tap to see", C.warn_text, C.warn_bg, C.warn_line
    end
    local counts, color = lab_counts(app.current and app.current.lab)
    return counts, color, C.card, C.line
end

local function footer(now_ms)
    if notice and now_ms < notice_until_ms then return notice, notice_color end
    if not app.cfg then return "Redeploy the app with the deploy tool", C.crit end
    if app.inflight and app.inflight.kind == "action" then return app.inflight.busy or "Sending...", C.muted end
    if app.last_error and app.last_ok_ms then return "Last try failed: " .. app.last_error, C.warn end
    if app.last_error then return app.last_error, C.crit end
    local entry = entry_of(view_path())
    if entry and entry.error and entry.doc then return "Last try failed: " .. entry.error, C.warn end
    if app.inflight then return "Updating...", C.faint end
    if app.last_ok_ms then
        return "Updated " .. age_text(now_ms - app.last_ok_ms) .. " ago - v" .. APP_VERSION, C.faint
    end
    return "v" .. APP_VERSION, C.faint
end

local function build_ui()
    local screen = lvgl.create_screen()
    screen:set_style({ bg_color = C.bg, pad = 0 })
    screen:clear_flag("SCROLLABLE")

    local back_button = lvgl.button(screen, { text = "<", x = 28, y = 22, w = 44, h = 44, radius = 12,
        bg_color = C.card, text_color = C.ice, border_width = 1, border_color = C.line, font = fonts.nm })
    back_button:on("clicked", function() back(); app.dirty = true end)
    ui.title = lvgl.label(screen, { text = "SENTINEL", x = 86, y = 24, text_color = C.text, font = fonts.h })
    ui.sub = lvgl.label(screen, { text = "", x = 87, y = 46, text_color = C.muted, font = fonts.lbl })

    ui.live = lvgl.button(screen, { text = "", x = 370, y = 28, w = 86, h = 30, radius = 15, bg_color = C.card,
        border_width = 1, border_color = C.accent_line, pad = 0 })
    ui.live:on("clicked", function() set_view("settings") end)
    ui.live_dot = box(ui.live, 12, 11, 8, 8, C.accent, { radius = 4 })
    ui.live_text = lvgl.label(ui.live, { text = "", x = 26, y = 5, text_color = C.accent, font = fonts.lbl })

    ui.strip = lvgl.button(screen, { text = "", x = X0, y = B.STRIP_Y, w = CW, h = B.STRIP_H, radius = 7,
        bg_color = C.card, text_color = C.muted, border_width = 1, border_color = C.line, font = fonts.lbl })
    ui.strip:on("clicked", function()
        local inc = app.current and app.current.lab and app.current.lab.incidents
        set_view(inc and inc.active > 0 and "incidents" or "home")
    end)

    ui.body = lvgl.object(screen, { x = X0, y = B.BODY_Y, w = CW, h = B.BODY_H, bg_opa = 0, pad = 0,
        border_width = 0 })
    ui.body:set_flex({ flow = "column", main = "start", cross = "start", track = "start" })
    ui.body:set_style({ pad_row = 8 })
    ui.body:set_scroll({ dir = "ver", scrollbar = "auto" })

    ui.footer = lvgl.label(screen, { text = "", x = 30, y = B.FOOT_Y, w = 420, text_color = C.faint,
        font = fonts.xs })

    ui.tabs = {}
    local left = math.floor((480 - (#TABS * B.NAV_W + (#TABS - 1) * B.NAV_GAP)) / 2)
    for i, tab in ipairs(TABS) do
        local name = tab[1]
        local b = lvgl.button(screen, { text = "", x = left + (i - 1) * (B.NAV_W + B.NAV_GAP), y = B.NAV_Y,
            w = B.NAV_W, h = B.NAV_H, radius = 10, bg_color = C.card, border_width = 1, border_color = C.line,
            pad = 0 })
        b:on("clicked", function() set_view(name) end)
        local icon = W.icon(b, name, 20, 2, C.steel)
        local label = lvgl.label(b, { text = tab[2], text_color = C.steel, font = fonts.xs })
        label:align("top_mid", 0, 26)
        local badge, count
        if name == "incidents" then
            badge = box(b, 40, 2, 18, 16, C.crit, { radius = 8 })
            count = lvgl.label(badge, { text = "", text_color = "#ffffff", font = fonts.xs })
            count:align("center", 0, 0)
        end
        ui.tabs[i] = { button = b, name = name, icon = icon, label = label, badge = badge, count = count }
    end
    takeover.build(screen)
    screen:load()
end

local function chrome(now_ms)
    local title, sub = heading()
    upd(ui.title, { text = title })
    upd(ui.sub, { text = sub })
    local conn = app.cfg and connection_state(now_ms) or "SETUP"
    local level = conn == "LIVE" and "ok" or ((conn == "STALE" or conn == "SETUP") and "warn")
        or (conn == "NO_DATA" and "crit") or "none"
    local color = level == "ok" and C.accent or (level == "none" and C.faint or LEVEL_COLOR[level])
    upd(ui.live, { bg = level == "ok" and C.accent_bg or LEVEL_BG[level],
        border = level == "ok" and C.accent_line or LEVEL_LINE[level] })
    upd(ui.live_dot, { bg = color })
    upd(ui.live_text, { text = conn == "NO_DATA" and "NO DATA" or conn, color = color })
    local text, tcolor, bg, border = strip(now_ms)
    upd(ui.strip, { text = one_line(text, chars(CW - 24, "lbl")), color = tcolor, bg = bg, border = border,
        hidden = app.view == "home" })
    local foot, foot_color = footer(now_ms)
    upd(ui.footer, { text = one_line(foot, chars(420, "xs")), color = foot_color })
    local inc = app.current and app.current.lab and app.current.lab.incidents
    local active_tab = TAB_OF[app.view]
    for _, t in ipairs(ui.tabs) do
        local on = t.name == active_tab
        local tint = on and C.accent_text or C.steel
        upd(t.button, { bg = on and C.accent_bg or C.card, border = on and C.accent or C.line })
        W.set_icon(t.icon, tint)
        upd(t.label, { color = tint })
        if t.badge then
            local open = inc and inc.active or 0
            upd(t.badge, { hidden = open == 0, bg = inc and inc.critical > 0 and C.crit or C.warn })
            upd(t.count, { text = tostring(open) })
        end
    end
end

-- The body: rebuilt when the screen's shape changes (never under a finger holding a button), then kept current.
-- Home draws on the full width; every other screen sits in the gutter, under the strip.
local function place_body()
    local mode = app.view == "home" and "home" or "page"
    if mode == body_mode then return end
    if mode == "home" then
        ui.body:set_pos(0, B.HOME_Y)
        ui.body:set_size(480, B.HOME_H)
    else
        ui.body:set_pos(X0, B.BODY_Y)
        ui.body:set_size(CW, B.BODY_H)
    end
    body_mode = mode
end

local function draw_body(now_ms)
    local key = app.view .. "|" .. tostring(app.sel.id or app.sel.name or "") .. "|" .. shape[app.view](now_ms)
    if key ~= built_key then
        local holding = now_ms < app.holding_until_ms and built_key
            and built_key:sub(1, #app.view + 1) == app.view .. "|"
        if not holding then
            ui.body:clean()
            W.reset()
            place_body()
            build[app.view](now_ms)
            built_key = key
        end
    end
    W.run_binders(now_ms)
end

local function render_frame(now_ms)
    chrome(now_ms)
    draw_body(now_ms)
    takeover.update(now_ms)
end

-- What the app knows about itself on this board (no secrets, no replies): its version, which font faces loaded,
-- and the last screen error. Read back with the board's file API to check a deploy without looking at the screen.
local function write_diag(problem)
    pcall(function()
        storage.write_file(CACHE .. "/diag.json", json.encode({ v = APP_VERSION, fonts = font_status,
            problem = problem and clean_text(problem, 160) or nil }))
    end)
end

-- A frame that fails (a widget call the firmware refuses, a value nobody expected) must not stop the app: the error
-- is shown in the notice line, the body is built again on the next frame, and polling and navigation carry on.
local function screen_failed(err, now_ms)
    built_key = nil
    -- The message without its file:line prefixes (nothing is printed: job logs must not carry replies or the token).
    local message = tostring(err):gsub("[%w_%./%-]*%.lua:%d+: ", "")
    set_notice(one_line("Screen error: " .. message, chars(420, "xs")), C.crit, now_ms)
    write_diag(message)
end

-- Fonts: each role's face from fonts/ (Sentinel Display, Rajdhani), or the board's own font at that size.
local function load_fonts()
    for role, spec in pairs(B.FONT) do
        local path = APP_DIR .. "/fonts/" .. spec[1] .. ".ttf"
        local ok, font = false, nil
        if storage.exists(path) then ok, font = pcall(lvgl.font_load, path, { size = spec[2], cache_size = spec[3] }) end
        if ok and font then
            if font_status[spec[1]] == nil then font_status[spec[1]] = true end
        else
            font_status[spec[1]] = false
            font = lvgl.font_load({ size = spec[2], cache_size = spec[3] })
        end
        fonts[role] = font
    end
    lvgl.set_default_font(fonts.md)
end

-- Main --------------------------------------------------------------------------------------------

local function run()
    pcall(mkdirs, CACHE)
    app.cfg, app.cfg_error = load_config()

    lvgl.init()
    load_fonts()
    build_ui()
    write_diag(nil)

    local last_render_ms = -RENDER_EVERY_MS
    while app.running do
        lvgl.process_events(0)
        local now_ms = system.millis()
        if app.cfg then
            app.voice.check(now_ms)
            if app.inflight then check_request(now_ms) end
            if not app.inflight then schedule(now_ms) end
        end
        if app.dirty or now_ms - last_render_ms >= RENDER_EVERY_MS then
            local ok, err = pcall(render_frame, now_ms)
            if not ok then screen_failed(err, now_ms) end
            app.dirty, last_render_ms = false, now_ms
        end
        delay.delay_ms(TICK_MS)
    end
end

local ok, err = xpcall(run, debug.traceback)
pcall(app.voice.stop)
pcall(thread.stop, JOB, 200)
pcall(lvgl.deinit)
if not ok then error(err) end
