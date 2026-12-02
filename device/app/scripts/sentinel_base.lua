-- Sentinel board console v3 ("Arc Reactor" HUD, ADR-0022): constants and pure helpers, shared by every module (no
-- LVGL, no state). Split from main.lua because the board refuses a Lua script above its size limit.
local json = require("json")

local APP_VERSION = "3.0.1"
local SYSTEMS_PATH = "/api/v1/device/systems"
local INCIDENTS_PATH = "/api/v1/device/incidents"
local READINESS_PATH = "/api/v1/device/readiness"
local VOICE_PATH = "/api/v1/device/voice" -- spoken alerts (ADR-0021)
local SCHEMA_VERSION = 1
local TICK_MS = 50
local RENDER_EVERY_MS = 250
local REQUEST_TIMEOUT_MS = 10000
local RECHECK_TIMEOUT_MS = 90000 -- a readiness re-check runs the profile's checks first
local DEFAULT_POLL_S, DEFAULT_STALE_S = 15, 60
local NOTE_MS = 4000
local HOLD_GUARD_MS = 3000

-- The instrument palette (ADR-0022): quiet when normal, colour only for exceptions. Healthy is ice white and steel,
-- caution amber, critical red; one pale steel-blue accent marks what is selected or live. Grey when not live.
local C = {
    bg = "#080b0e", card = "#10161b", card2 = "#151c22", line = "#24303a", track = "#1d262d", tick = "#33414c",
    text = "#e8eef2", muted = "#8193a0", faint = "#56656f", steel = "#6f808c", ice = "#c9d6df",
    accent = "#8cc8dc", accent_bg = "#112129", accent_line = "#3c6878", accent_text = "#d7eef6",
    ok = "#c9d6df", warn = "#f0a830", crit = "#ff5a48", none = "#56656f",
    ok_bg = "#10161b", warn_bg = "#231a0c", crit_bg = "#28110e", none_bg = "#10161b",
    ok_line = "#2b3a45", warn_line = "#6b4c17", crit_line = "#7a2c23",
    crit_text = "#ff8a7c", crit_pale = "#ffc4bc", warn_text = "#ffd28a",
    alert = "#3a1410", alert_line = "#ff5a48", alert_text = "#ffd2cc", dark = "#080b0e",
}
local LEVEL_COLOR = { ok = C.ok, warn = C.warn, crit = C.crit, none = C.none }
local LEVEL_TEXT = { ok = C.text, warn = C.warn_text, crit = C.crit_text, none = C.muted }
local LEVEL_BG = { ok = C.ok_bg, warn = C.warn_bg, crit = C.crit_bg, none = C.none_bg }
local LEVEL_LINE = { ok = C.ok_line, warn = C.warn_line, crit = C.crit_line, none = C.line }
local STATE_LEVEL = {
    HEALTHY = "ok", DEGRADED = "warn", CRITICAL = "crit", OFFLINE = "crit", UNKNOWN = "none",
    PASS = "ok", WARN = "warn", FAIL = "crit", WARNING = "warn",
    READY = "ok", READY_WITH_WARNINGS = "warn", NOT_READY = "crit",
}
local WORD = { HEALTHY = "UP", DEGRADED = "WARN", CRITICAL = "DOWN", OFFLINE = "DOWN", UNKNOWN = "NO DATA" }
local VERDICT_WORD = { READY = "READY", READY_WITH_WARNINGS = "READY, WITH WARNINGS", NOT_READY = "NOT READY",
    UNKNOWN = "UNKNOWN" }
local TITLES = {
    home = "SENTINEL", systems = "SYSTEMS", system = "SYSTEM", incidents = "ALERTS", incident = "INCIDENT",
    readiness = "READY TO TEST", profile = "PROFILE", settings = "MORE",
}
local TABS = { { "home", "HOME" }, { "systems", "SYSTEMS" }, { "incidents", "ALERTS" }, { "readiness", "READY" },
    { "settings", "MORE" } }
local TAB_OF = { home = "home", systems = "systems", system = "systems", incidents = "incidents",
    incident = "incidents", readiness = "readiness", profile = "readiness", settings = "settings" }

-- Geometry of the 480 x 480 rounded-square screen: everything stays inside a 24 px gutter, clear of the corners.
local X0, CW = 24, 432 -- content left edge and width
local STRIP_Y, STRIP_H = 74, 26
local BODY_Y, BODY_H = 106, 290 -- every screen but Home
local HOME_Y, HOME_H = 70, 326 -- Home draws on the full width
local FOOT_Y = 399
local NAV_Y, NAV_H, NAV_W, NAV_GAP = 420, 44, 64, 8
local IN = 12 -- padding inside a panel

-- Fonts: Sentinel Display (an ASCII subset of Orbitron, renamed as the OFL requires) for titles and numbers, Rajdhani for words (both SIL OFL, ASCII subsets in fonts/). Each role is a
-- face and a size; the board's own font stands in when a face cannot be loaded. CHAR_W is a cautious average
-- character width for fitting text; LINE_H the line height used to stack wrapped lines.
local FONT = {
    xs = { "rajdhani-bold", 12, 64 }, lbl = { "rajdhani-bold", 14, 96 }, sm = { "rajdhani-semibold", 16, 128 }, md = { "rajdhani-semibold", 18, 128 },
    nm = { "rajdhani-bold", 20, 96 }, h = { "sentinel-display-bold", 15, 64 }, n = { "sentinel-display-bold", 20, 48 },
    nl = { "sentinel-display-bold", 28, 32 }, hg = { "sentinel-display-bold", 52, 16 },
}
local CHAR_W = { xs = 7, lbl = 8, sm = 7.6, md = 8.6, nm = 10, h = 13, n = 17, nl = 23, hg = 42 }
local LINE_H = { xs = 15, lbl = 18, sm = 20, md = 23, nm = 25, h = 20, n = 26, nl = 36, hg = 64 }

-- Pure helpers ------------------------------------------------------------------------------------

local function clamp_int(value, lo, hi, default)
    local n = tonumber(value)
    if not n then return default end
    n = math.floor(n) -- JSON numbers arrive as floats (15.0)
    if n < lo then return lo end
    if n > hi then return hi end
    return n
end

local function age_text(ms)
    local s = math.floor(math.max(0, ms) / 1000)
    if s < 60 then return s .. " s" end
    if s < 3600 then return math.floor(s / 60) .. " min" end
    return math.floor(s / 3600) .. " h"
end

local function plural(n, word)
    return n .. " " .. word .. (n == 1 and "" or "s")
end

-- LIVE, STALE, WAITING or NO_DATA, from the time since the last *successful* summary (ADR-0007).

local function http_problem(status, err)
    status = math.floor(tonumber(status) or 0)
    if status == 401 then return "Device token rejected (HTTP 401) - redeploy with a valid token" end
    if status == 403 then return "Device token not allowed here (HTTP 403)" end
    if status == 404 then return "Not found on Sentinel (HTTP 404)" end
    if status == 409 then return "Already done or resolved (HTTP 409)" end
    if status == 429 then return "Too many actions - wait a minute (HTTP 429)" end
    if status == 503 then return "Sentinel cannot read its database (HTTP 503)" end
    if status == 0 then return "Cannot reach Sentinel: " .. tostring(err or "no connection"):sub(1, 50) end
    return "Sentinel answered HTTP " .. status
end

local KNOWN_STATES = { HEALTHY = true, DEGRADED = true, CRITICAL = true, OFFLINE = true, UNKNOWN = true }
local KNOWN_VERDICTS = { READY = true, READY_WITH_WARNINGS = true, NOT_READY = true, UNKNOWN = true }
local KNOWN_LEVELS = { ok = true, warn = true, crit = true, none = true }

-- Text from Sentinel is ASCII already (the server filters it); the board re-checks, so nothing outside the ASCII
-- font can reach the screen, and long values are cut.
local function clean_text(value, limit)
    local s = tostring(value == nil and "-" or value):gsub("[^\32-\126\n]", "?")
    if #s > limit then s = s:sub(1, limit - 3) .. "..." end
    return s
end

local function safe_name(value)
    local name = tostring(value or "?"):gsub("[^%w%._%-]", "")
    return name:sub(1, 24)
end

local function safe_id(value)
    local id = tostring(value or "")
    return id:match("^[%w_%-%.]+$") and #id <= 64 and id or nil
end

local function safe_level(value)
    return KNOWN_LEVELS[value] and value or "none"
end

local function parse_counts(counts)
    if type(counts) ~= "table" then return nil end
    local out = { total = clamp_int(counts.total, 0, 9999, 0) }
    for _, key in ipairs({ "healthy", "degraded", "critical", "offline", "unknown" }) do
        out[key] = clamp_int(counts[key], 0, 9999, 0)
    end
    return out
end

-- Open incidents (counts and up to 4, critical and unacknowledged first).
local function parse_incidents(inc)
    if type(inc) ~= "table" then return nil end
    local out = { active = clamp_int(inc.active, 0, 9999, 0), critical = clamp_int(inc.critical, 0, 9999, 0),
        unacked = clamp_int(inc.unacknowledged, 0, 9999, 0), list = {}, critical_unacked = 0 }
    if type(inc.list) == "table" then
        for i = 1, math.min(#inc.list, 4) do
            local item = inc.list[i]
            if type(item) == "table" then
                local critical = item.severity == "CRITICAL"
                out.list[#out.list + 1] = { name = safe_name(item.name), ack = item.ack == true, critical = critical }
                if critical and item.ack ~= true then out.critical_unacked = out.critical_unacked + 1 end
            end
        end
    end
    return out
end

local function parse_readiness(items)
    local out = {}
    if type(items) ~= "table" then return out end
    for i = 1, math.min(#items, 4) do
        local item = items[i]
        if type(item) == "table" then
            out[#out + 1] = { name = safe_name(item.name), title = clean_text(item.title or item.name, 60),
                verdict = KNOWN_VERDICTS[item.verdict] and item.verdict or "UNKNOWN" }
        end
    end
    return out
end

-- The lab summary: host and service counts and open incidents. nil when the server reports neither hosts nor
-- services (an empty lab is never an all-clear).
local function parse_lab(data)
    local lab = { hosts = parse_counts(data.hosts), services = parse_counts(data.services),
        incidents = parse_incidents(data.incidents) }
    if lab.hosts == nil and lab.services == nil then return nil end
    return lab
end

-- Every readiness profile counted by verdict (console v3: Home's READY x/y). nil from an older server.
local function parse_ready_counts(counts)
    if type(counts) ~= "table" then return nil end
    local out = {}
    for _, key in ipairs({ "total", "ready", "warnings", "not_ready", "unknown" }) do
        out[key] = clamp_int(counts[key], 0, 9999, 0)
    end
    return out
end

local function parse_summary(body)
    local ok, data = pcall(json.decode, body or "")
    if not ok or type(data) ~= "table" then return nil, "Unreadable reply from Sentinel" end
    if tonumber(data.v) ~= SCHEMA_VERSION then return nil, "Unsupported reply version (this app needs v1)" end
    local state = KNOWN_STATES[data.core_state] and data.core_state or "UNKNOWN"
    return {
        state = state,
        poll_s = clamp_int(data.poll_after_s, 5, 300, DEFAULT_POLL_S),
        stale_s = clamp_int(data.stale_after_s, 10, 3600, DEFAULT_STALE_S),
        lab = parse_lab(data),
        readiness = parse_readiness(data.readiness),
        ready = parse_ready_counts(data.readiness_counts),
    }
end

-- Any other console reply: a JSON object with v = 1.
local function parse_doc(body)
    local ok, doc = pcall(json.decode, body or "")
    if not ok or type(doc) ~= "table" then return nil, "Unreadable reply from Sentinel" end
    if tonumber(doc.v) ~= SCHEMA_VERSION then return nil, "Unsupported reply version (this app needs v1)" end
    return doc
end

-- The lab's verdict for the Home card: a level and a headline.
local function lab_verdict(lab)
    if lab == nil then return "none", "Lab monitoring is not set up" end
    local h, s, inc = lab.hosts or {}, lab.services or {}, lab.incidents or {}
    local function sum(key) return (h[key] or 0) + (s[key] or 0) end
    if sum("total") == 0 then return "none", "Nothing monitored yet" end
    local crit = math.max(sum("critical") + sum("offline"), inc.critical or 0)
    if crit > 0 then return "crit", plural(crit, "critical problem") end
    local warn = math.max(sum("degraded"), inc.active or 0)
    if warn > 0 then return "warn", warn .. (warn == 1 and " system needs" or " systems need") .. " attention" end
    if sum("unknown") > 0 then return "none", sum("unknown") .. " without current data" end
    return "ok", "All systems operational"
end

-- The worst level among a group's counts (hosts or services).
local function counts_level(counts)
    if counts == nil or counts.total == 0 then return "none" end
    if counts.critical + counts.offline > 0 then return "crit" end
    if counts.degraded > 0 then return "warn" end
    if counts.unknown > 0 then return "none" end
    return "ok"
end

-- "Hosts 3/4 OK | Services 5/6 OK" for the strip.
local function lab_counts(lab)
    if lab == nil then return "Lab monitoring: not set up yet", C.muted end
    local parts, worst = {}, "ok"
    local rank = { ok = 1, none = 2, warn = 3, crit = 4 }
    for _, group in ipairs({ { "Hosts", lab.hosts }, { "Services", lab.services } }) do
        local counts = group[2]
        if counts ~= nil and counts.total > 0 then
            parts[#parts + 1] = group[1]:upper() .. " " .. counts.healthy .. "/" .. counts.total .. " OK"
            local level = counts_level(counts)
            if rank[level] > rank[worst] then worst = level end
        end
    end
    if #parts == 0 then return "Lab monitoring: nothing added yet", C.muted end
    return table.concat(parts, "   "), worst == "ok" and C.muted or LEVEL_TEXT[worst]
end

local function wrap(text, width)
    local out = {}
    for para in (tostring(text) .. "\n"):gmatch("(.-)\n") do
        local line = ""
        for w in para:gmatch("%S+") do
            local word = w
            while #word > width do
                if #line > 0 then out[#out + 1] = line; line = "" end
                out[#out + 1] = word:sub(1, width)
                word = word:sub(width + 1)
            end
            if #line == 0 then
                line = word
            elseif #line + 1 + #word <= width then
                line = line .. " " .. word
            else
                out[#out + 1] = line
                line = word
            end
        end
        out[#out + 1] = line
    end
    return table.concat(out, "\n")
end

local function one_line(text, width)
    local s = tostring(text)
    if #s <= width then return s end
    return s:sub(1, width - 3) .. "..."
end

-- How many characters fit in `px` in a font role (cautiously).
local function chars(px, role)
    return math.max(4, math.floor(px / CHAR_W[role]))
end

-- Text that fits one line of `px` in a font role.
local function fit(value, px, role)
    return one_line(clean_text(value, 300), chars(px, role))
end

-- Text wrapped to `px` in a font role, at most `max_lines` lines: the text and its line count.
local function wrapped(value, px, role, max_lines)
    local lines = {}
    for l in (wrap(clean_text(value, 800), chars(px, role)) .. "\n"):gmatch("(.-)\n") do lines[#lines + 1] = l end
    while #lines > 1 and lines[#lines] == "" do lines[#lines] = nil end
    if max_lines and #lines > max_lines then
        local kept = {}
        for i = 1, max_lines do kept[i] = lines[i] end
        kept[max_lines] = one_line(kept[max_lines] .. " ...", chars(px, role))
        lines = kept
    end
    return table.concat(lines, "\n"), #lines
end

-- A metric in an incident or reason text: "swap 99.4% (expected < 95% to clear)" gives 99.4, 95 and "swap".
local function parse_metric(text)
    local s = tostring(text or "")
    local name, value = s:match("([%a][%a ]-)%s+(%d+%.?%d*)%%")
    if not value then value = s:match("(%d+%.?%d*)%%") end
    local clear = s:match("<%s*(%d+%.?%d*)%%")
    return tonumber(value), tonumber(clear), name
end

local function items_of(doc)
    return doc and type(doc.items) == "table" and doc.items or {}
end

-- An item of a list document by its id (or name, for readiness profiles).
local index_cache = setmetatable({}, { __mode = "k" }) -- items by id, per document

local function find_item(doc, key)
    if not doc then return nil end
    local index = index_cache[doc]
    if not index then
        index = {}
        for _, it in ipairs(items_of(doc)) do
            if type(it) == "table" then index[tostring(it.id or safe_name(it.name))] = it end
        end
        index_cache[doc] = index
    end
    return index[key]
end

local function list_len(value)
    return type(value) == "table" and #value or 0
end

return { APP_VERSION = APP_VERSION, SYSTEMS_PATH = SYSTEMS_PATH, INCIDENTS_PATH = INCIDENTS_PATH,
    READINESS_PATH = READINESS_PATH, VOICE_PATH = VOICE_PATH, SCHEMA_VERSION = SCHEMA_VERSION, TICK_MS = TICK_MS,
    RENDER_EVERY_MS = RENDER_EVERY_MS, REQUEST_TIMEOUT_MS = REQUEST_TIMEOUT_MS,
    RECHECK_TIMEOUT_MS = RECHECK_TIMEOUT_MS, DEFAULT_POLL_S = DEFAULT_POLL_S, DEFAULT_STALE_S = DEFAULT_STALE_S,
    NOTE_MS = NOTE_MS, HOLD_GUARD_MS = HOLD_GUARD_MS, C = C, LEVEL_COLOR = LEVEL_COLOR, LEVEL_TEXT = LEVEL_TEXT,
    LEVEL_BG = LEVEL_BG, LEVEL_LINE = LEVEL_LINE, STATE_LEVEL = STATE_LEVEL, WORD = WORD, VERDICT_WORD = VERDICT_WORD,
    TITLES = TITLES, TABS = TABS, TAB_OF = TAB_OF, X0 = X0, CW = CW, STRIP_Y = STRIP_Y, STRIP_H = STRIP_H,
    BODY_Y = BODY_Y, BODY_H = BODY_H, HOME_Y = HOME_Y, HOME_H = HOME_H, FOOT_Y = FOOT_Y, NAV_Y = NAV_Y, NAV_H = NAV_H,
    NAV_W = NAV_W, NAV_GAP = NAV_GAP, IN = IN, FONT = FONT, CHAR_W = CHAR_W, LINE_H = LINE_H,
    clamp_int = clamp_int, age_text = age_text, plural = plural, http_problem = http_problem,
    KNOWN_STATES = KNOWN_STATES, KNOWN_VERDICTS = KNOWN_VERDICTS, KNOWN_LEVELS = KNOWN_LEVELS,
    clean_text = clean_text, safe_name = safe_name, safe_id = safe_id, safe_level = safe_level,
    parse_counts = parse_counts, parse_incidents = parse_incidents, parse_readiness = parse_readiness,
    parse_lab = parse_lab, parse_summary = parse_summary, parse_doc = parse_doc, lab_verdict = lab_verdict,
    counts_level = counts_level, lab_counts = lab_counts, wrap = wrap, one_line = one_line, chars = chars, fit = fit,
    wrapped = wrapped, items_of = items_of, find_item = find_item, list_len = list_len, parse_metric = parse_metric }
