-- Sentinel board console v3: Alerts, Ready and More (incidents, readiness, voice alerts, settings).
-- Each screen has a shape (what it lists) and a build (widgets plus binders); see main.lua.
local system = require("system")

return function(app, B, W, shape, build)
    local APP_VERSION = B.APP_VERSION
    local INCIDENTS_PATH = B.INCIDENTS_PATH
    local READINESS_PATH = B.READINESS_PATH
    local RECHECK_TIMEOUT_MS = B.RECHECK_TIMEOUT_MS
    local C = B.C
    local LEVEL_COLOR = B.LEVEL_COLOR
    local LEVEL_TEXT = B.LEVEL_TEXT
    local LEVEL_BG = B.LEVEL_BG
    local LEVEL_LINE = B.LEVEL_LINE
    local STATE_LEVEL = B.STATE_LEVEL
    local VERDICT_WORD = B.VERDICT_WORD
    local CW = B.CW
    local IN = B.IN
    local LINE_H = B.LINE_H
    local age_text = B.age_text
    local KNOWN_VERDICTS = B.KNOWN_VERDICTS
    local clean_text = B.clean_text
    local safe_name = B.safe_name
    local safe_id = B.safe_id
    local fit = B.fit
    local wrapped = B.wrapped
    local items_of = B.items_of
    local find_item = B.find_item
    local list_len = B.list_len
    local parse_metric = B.parse_metric
    local upd = W.upd
    local bind = W.bind
    local box = W.box
    local text_at = W.text_at
    local text_right = W.text_right
    local text_mid = W.text_mid
    local card = W.card
    local row_area = W.row_area
    local section = W.section
    local arc = W.arc
    local set_arc = W.set_arc
    local line = W.line
    local chip = W.chip
    local set_chip = W.set_chip
    local status_ring = W.status_ring
    local set_status_ring = W.set_status_ring
    local state_level = W.state_level
    local hold_button = W.hold_button
    local button = W.button
    local message = W.message
    local text_card = W.text_card
    local doc_shape = W.doc_shape
    local list_ids = W.list_ids
    local not_ready = W.not_ready

    -- A ring cut into one segment per requirement, coloured by result (readiness).
    local SEG_COLOR = { ok = C.ice, warn = C.warn, crit = C.crit, none = C.faint }

    local function seg_ring(parent, cx, cy, r, width, n)
        local out, step = {}, 360 / math.max(1, n)
        local gap = n > 1 and math.min(12, step / 3) or 0
        for i = 1, math.max(1, n) do
            local mid = -90 + (i - 1) * step + step / 2
            out[i] = arc(parent, cx, cy, r, mid - step / 2 + gap / 2, mid + step / 2 - gap / 2, C.track, width)
        end
        return out
    end

    -- The levels of a profile's requirements, failures first: from its lines, or from its counts.
    local function result_levels(item, live)
        local out = {}
        if type(item.lines) == "table" and #item.lines > 0 then
            for i = 1, math.min(#item.lines, 14) do
                local l = item.lines[i]
                out[#out + 1] = state_level(type(l) == "table" and l.state or "UNKNOWN", live)
            end
        else
            local counts = type(item.counts) == "table" and item.counts or {}
            for _, k in ipairs({ { "fail", "crit" }, { "warn", "warn" }, { "unknown", "none" }, { "pass", "ok" } }) do
                for _ = 1, math.min(14, math.floor(tonumber(counts[k[1]]) or 0)) do
                    out[#out + 1] = live and k[2] or "none"
                end
            end
        end
        return out
    end

    local function paint_ring(segs, levels)
        for i, s in ipairs(segs) do upd(s, { line = SEG_COLOR[levels[i] or "none"] }) end
    end

    -- Incidents ---------------------------------------------------------------------------------------

    function shape.incidents()
        local entry = app.entry_of(INCIDENTS_PATH)
        return doc_shape(entry) .. "|" .. list_ids(entry and entry.doc, function(it) return it.status == "ACTIVE" end)
            .. "|" .. list_ids(entry and entry.doc)
    end

    local function open_card(it)
        local id = it.id
        local c = card(84, function() app.set_view("incident", { id = id }) end)
        local outer = arc(c, 30, 41, 20, 0, 360, C.crit, 1, 110)
        local inner = arc(c, 30, 41, 13, 0, 360, C.crit, 3)
        local mark = line(c, { { x = 30, y = 34 }, { x = 30, y = 43 } }, C.crit, 3)
        local dot = box(c, 28, 47, 4, 4, C.crit, { radius = 2 })
        local title = text_at(c, 62, 6, "", "nm", C.crit_text)
        local summary = text_at(c, 62, 32, "", "sm", C.crit_pale)
        local status = text_at(c, 62, 54, "", "sm", C.muted)
        bind(function(now_ms)
            local entry = app.entry_of(INCIDENTS_PATH)
            local item = find_item(entry and entry.doc, id)
            if not item then return end
            local live = app.doc_live(entry, now_ms)
            local severity = item.severity == "CRITICAL" and "CRITICAL" or "WARNING"
            local level = state_level(severity, live)
            local color = level == "none" and C.faint or LEVEL_COLOR[level]
            upd(c, { bg = LEVEL_BG[level], border = LEVEL_LINE[level] })
            for _, o in ipairs({ outer, inner, mark }) do upd(o, { line = color }) end
            upd(dot, { bg = color })
            upd(title, { text = fit(item.title, CW - 90, "nm"), color = LEVEL_TEXT[level] })
            upd(summary, { text = fit(item.summary or "", CW - 80, "sm") })
            upd(status, { text = fit(severity .. " - " .. clean_text(item.when, 30) .. " - "
                .. (item.ack == true and "acknowledged" or "not acknowledged"), CW - 80, "sm"),
                color = item.ack == true and C.muted or C.warn })
        end)
    end

    local function resolved_panel(items)
        local panel = card(#items * 44)
        for i, it in ipairs(items) do
            local id = it.id
            local row = card(44, function() app.set_view("incident", { id = id }) end,
                { parent = panel, x = 0, y = (i - 1) * 44, w = CW - 2, radius = 8, border = C.card })
            local r = status_ring(row, 10, 11)
            set_status_ring(r, "none")
            text_at(row, 42, 1, fit(it.title, CW - 150, "md"), "md", C.ice)
            text_at(row, 42, 22, fit(clean_text(it.when, 40), CW - 150, "sm"), "sm", C.faint)
            text_right(row, 12, it.severity == "CRITICAL" and "CRIT" or "WARN", "lbl", C.faint)
        end
    end

    function build.incidents()
        local entry = app.entry_of(INCIDENTS_PATH)
        if not_ready(entry) then return end
        local open, closed = {}, {}
        for i, it in ipairs(items_of(entry.doc)) do
            if i <= 20 and type(it) == "table" and safe_id(it.id) then
                if it.status == "ACTIVE" then open[#open + 1] = it else closed[#closed + 1] = it end
            end
        end
        if #open + #closed == 0 then
            return message("No incidents. A problem that lasts opens one here, and Sentinel alerts by Telegram.")
        end
        if #open > 0 then section("OPEN   " .. #open) end
        for _, it in ipairs(open) do open_card(it) end
        if #closed > 0 then
            section("RESOLVED")
            resolved_panel(closed)
        end
    end

    -- The timeline, the suggested check and the other evidence lines of an incident.
    local function incident_parts(doc)
        local timeline, evidence, fix, in_timeline = {}, {}, nil, false
        for i = 1, math.min(list_len(doc.lines), 24) do
            local l = clean_text(doc.lines[i], 160)
            if l == "Timeline:" then
                in_timeline = true
            elseif in_timeline then
                local when, what = l:match("^%s*(.-) ago: (.+)$")
                if what then timeline[#timeline + 1] = { what = what, when = when } end
            elseif l:match("^Fix: ") then
                fix = l:match("try: (.+)$") or l:sub(6)
            elseif not (l:match("^Severity: ") or l:match("^Status: ") or l:match("^Began: ") or l:match("^Now: ")
                or l:match("^Acknowledged ")) then
                evidence[#evidence + 1] = l
            end
        end
        return timeline, evidence, fix
    end

    function shape.incident(now_ms)
        local entry = app.entry_of(app.view_path())
        local doc = entry and entry.doc
        if not doc then return doc_shape(entry) end
        local timeline, evidence, fix = incident_parts(doc)
        local ai = type(doc.ai) == "table" and doc.ai.t or ""
        local _, ai_lines = wrapped(ai, CW - 2 * IN, "md", 6)
        local _, ev_lines = wrapped(table.concat(evidence, "\n"), CW - 2 * IN, "md", 10)
        local value = parse_metric(doc.summary)
        return table.concat({ "doc", value and "g" or "-", #timeline, ev_lines, fix and "f" or "-",
            ai ~= "" and ai_lines or 0, tostring(doc.ack_by ~= nil),
            tostring(doc.can_ack == true and app.doc_live(entry, now_ms)) }, "|")
    end

    local SWEEP = 240 -- the incident gauge: 240 degrees, from 150 (lower left) round to 30 (lower right)

    function build.incident(now_ms)
        local path = app.view_path()
        local entry = app.entry_of(path)
        if not_ready(entry) then return end
        local doc = entry.doc
        local value, clear, name = parse_metric(doc.summary)
        local top = row_area(150)
        local gx, gy, gr = 68, 74, 58
        local g_value, g_text
        if value then
            arc(top, gx, gy, gr, 150, 150 + SWEEP, C.track, 10)
            g_value = arc(top, gx, gy, gr, 150, 151, C.crit, 10)
            if clear then
                local a = (150 + clear * SWEEP / 100) * math.pi / 180
                line(top, { { x = math.floor(gx + (gr - 9) * math.cos(a) + 0.5), y = math.floor(gy + (gr - 9) * math.sin(a) + 0.5) },
                    { x = math.floor(gx + (gr + 11) * math.cos(a) + 0.5), y = math.floor(gy + (gr + 11) * math.sin(a) + 0.5) } },
                    C.text, 2)
            end
            g_text = text_mid(top, gy - 16, "", "n", C.crit, gx - 216)
            text_mid(top, gy + 10, fit((name or "VALUE"):upper(), 100, "lbl"), "lbl", C.muted, gx - 216)
            text_mid(top, gy + 50, clear and ("CLEARS < " .. math.floor(clear)) or "", "lbl", C.text, gx - 216)
        else
            g_value = arc(top, gx, gy, 40, 0, 360, C.crit, 4)
            g_text = text_mid(top, gy - 13, "!", "n", C.crit, gx - 216)
        end
        local sev = chip(top, 150, 2, 200, 24)
        local title = text_at(top, 150, 32, "", "nm", C.text)
        local sub = text_at(top, 150, 84, "", "sm", C.muted)
        local ack = text_at(top, 150, 106, "", "sm", C.muted)
        bind(function(now)
            local e = app.entry_of(path)
            local d = e and e.doc
            if not d then return end
            local live = app.doc_live(e, now)
            local active = d.status == "ACTIVE"
            local severity = d.severity == "CRITICAL" and "CRITICAL" or "WARNING"
            local level = active and state_level(severity, live) or "none"
            local color = level == "none" and C.faint or LEVEL_COLOR[level]
            set_chip(sev, (active and severity or "RESOLVED") .. "  " .. clean_text(d.when, 20):upper(), level)
            upd(title, { text = (wrapped(d.title, CW - 160, "nm", 2)), color = active and LEVEL_TEXT[level] or C.text })
            upd(sub, { text = fit(d.summary, CW - 160, "sm") })
            local who = d.ack_by and ("acknowledged by " .. clean_text(d.ack_by, 30))
                or (active and "not acknowledged" or "")
            upd(ack, { text = fit(who, CW - 160, "sm"), color = (active and not d.ack_by) and C.warn or C.muted })
            local v = parse_metric(d.summary)
            if v and g_value then set_arc(g_value, gx, gy, gr, 150, 150 + math.min(100, v) * SWEEP / 100) end
            upd(g_value, { line = color })
            upd(g_text, { text = v and (clean_text(v, 6) .. "%") or "!", color = color })
        end)

        local timeline, evidence, fix = incident_parts(doc)
        if #timeline > 0 then
            local c = card(34 + math.min(#timeline, 5) * 26 + 6)
            text_at(c, IN, 9, "TIMELINE", "lbl", C.muted)
            for i = 1, math.min(#timeline, 5) do
                local t = timeline[i]
                local y = 34 + (i - 1) * 26
                local what = t.what:lower()
                local dot = what:find("ack") and C.accent or (what:find("escalat") or what:find("open")) and C.crit
                    or what:find("resolv") and C.ice or C.faint
                box(c, IN, y + 7, 8, 8, dot, { radius = 4 })
                text_at(c, IN + 18, y, fit(t.what:sub(1, 1):upper() .. t.what:sub(2), 240, "md"), "md", C.text)
                text_right(c, y, fit(t.when, 120, "md"), "md", C.faint)
            end
        end
        if fix then
            local s, n = wrapped("$ " .. fix, CW - 2 * IN, "md", 3)
            local c = card(34 + n * LINE_H.md + 10)
            text_at(c, IN, 9, "SUGGESTED CHECK - NOT RUN BY SENTINEL", "lbl", C.muted)
            text_at(c, IN, 32, s, "md", C.ice)
        end
        if type(doc.ai) == "table" and doc.ai.t then
            local ai_text, ai_lines = wrapped(doc.ai.t, CW - 2 * IN, "md", 6)
            local a = card(36 + ai_lines * LINE_H.md + 12, nil, { border = C.accent_line })
            local head = text_at(a, IN, 9, "", "lbl", C.accent)
            local body = text_at(a, IN, 32, ai_text, "md", C.text)
            bind(function()
                local e = app.entry_of(path)
                local ai = e and e.doc and type(e.doc.ai) == "table" and e.doc.ai or nil
                if not ai then return end
                upd(head, { text = fit("AI, ADVISORY" .. (ai.older and " - written before the latest change" or "")
                    .. " - " .. clean_text(ai.when, 20), CW - 2 * IN, "lbl") })
                upd(body, { text = (wrapped(ai.t, CW - 2 * IN, "md", 6)) })
            end)
        end
        if doc.can_ack == true and app.doc_live(entry, now_ms) then
            local id = app.sel.id
            hold_button("HOLD TO ACKNOWLEDGE", "crit", function()
                app.queue_action(system.millis(), { kind = "action", method = "POST", body = "{}",
                    path = INCIDENTS_PATH .. "/" .. id .. "/ack", store = INCIDENTS_PATH .. "/" .. id,
                    label = "Acknowledge", busy = "Acknowledging...", done = "Acknowledged" })
            end)
        elseif doc.can_ack == true then
            message("Acknowledging needs live data.", C.warn)
        elseif doc.ack_by then
            local c = card(56, nil, { bg = C.accent_bg, border = C.accent_line })
            arc(c, 26, 27, 11, 0, 360, C.accent, 2)
            line(c, { { x = 21, y = 27 }, { x = 25, y = 31 }, { x = 32, y = 23 } }, C.accent, 2)
            text_at(c, 50, 6, "ACKNOWLEDGED", "nm", C.accent_text)
            text_at(c, 50, 30, fit("by " .. clean_text(doc.ack_by, 40) .. " - reminders stopped", CW - 70, "sm"),
                "sm", C.muted)
        end
        if #evidence > 0 then
            local _, _, details = text_card("EVIDENCE", table.concat(evidence, "\n"), C.text, 10)
            bind(function()
                local e = app.entry_of(path)
                local d = e and e.doc
                if not d then return end
                local _, ev = incident_parts(d)
                upd(details, { text = (wrapped(table.concat(ev, "\n"), CW - 2 * IN, "md", 10)) })
            end)
        end
    end

    -- Readiness ---------------------------------------------------------------------------------------

    local function counts_text(counts)
        if type(counts) ~= "table" then return "" end
        local parts = {}
        for _, k in ipairs({ "pass", "warn", "fail", "unknown" }) do
            local n = math.floor(tonumber(counts[k]) or 0)
            if n > 0 then parts[#parts + 1] = n .. " " .. k end
        end
        return table.concat(parts, " - ")
    end

    function shape.readiness()
        local entry = app.entry_of(READINESS_PATH)
        local sizes = {}
        for _, it in ipairs(items_of(entry and entry.doc)) do
            if type(it) == "table" then sizes[#sizes + 1] = #result_levels(it, true) end
        end
        return doc_shape(entry) .. "|" .. list_ids(entry and entry.doc) .. "|" .. table.concat(sizes, ",")
    end

    local function profile_row(it)
        local name = safe_name(it.name)
        local c = card(66, function() app.set_view("profile", { name = name }) end)
        local segs = seg_ring(c, 32, 32, 17, 5, #result_levels(it, true))
        local count = text_mid(c, 24, "", "lbl", C.text, 32 - 216)
        local verdict = text_at(c, 62, 4, "", "lbl", C.none)
        local title = text_at(c, 62, 20, "", "md", C.text)
        local sub = text_at(c, 62, 42, "", "sm", C.faint)
        bind(function(now_ms)
            local entry = app.entry_of(READINESS_PATH)
            local item = find_item(entry and entry.doc, name)
            if not item then return end
            local live = app.doc_live(entry, now_ms)
            local v = KNOWN_VERDICTS[item.verdict] and item.verdict or "UNKNOWN"
            local level = state_level(v, live)
            local levels = result_levels(item, live)
            paint_ring(segs, levels)
            upd(count, { text = tostring(#levels) })
            upd(c, { border = level == "ok" and C.line or LEVEL_LINE[level] })
            upd(verdict, { text = VERDICT_WORD[v], color = level == "ok" and C.accent or LEVEL_COLOR[level] })
            upd(title, { text = fit(item.title, CW - 80, "md") })
            local counts = counts_text(item.counts)
            upd(sub, { text = fit((counts ~= "" and (counts .. " - ") or "") .. "evaluated "
                .. clean_text(item.when, 20), CW - 80, "sm") })
        end)
    end

    function build.readiness()
        local entry = app.entry_of(READINESS_PATH)
        if not_ready(entry) then return end
        local items = items_of(entry.doc)
        if #items == 0 then return message("No readiness profiles yet: add one on the Sentinel dashboard.") end
        local ready, warn = 0, 0
        for _, it in ipairs(items) do
            if type(it) == "table" then
                if it.verdict == "READY" then ready = ready + 1 elseif it.verdict ~= nil then warn = warn + 1 end
            end
        end
        section(ready .. " READY" .. (warn > 0 and ("   " .. warn .. " NEED ATTENTION") or ""),
            warn > 0 and C.warn or C.muted)
        for i = 1, math.min(#items, 8) do
            if type(items[i]) == "table" then profile_row(items[i]) end
        end
    end

    local function current_profile()
        local entry = app.entry_of(READINESS_PATH)
        local recheck = app.docs["recheck:" .. tostring(app.sel.name)]
        if recheck and recheck.at_ms and (not entry or not entry.at_ms or recheck.at_ms > entry.at_ms) then
            entry = recheck -- a re-check's answer is newer than the list
        end
        return entry, find_item(entry and entry.doc, tostring(app.sel.name))
    end

    local function requirement_lines(it)
        local out = {}
        for i = 1, math.min(list_len(it.lines), 14) do
            local l = it.lines[i]
            if type(l) == "table" then
                local state = STATE_LEVEL[l.state] and l.state or "UNKNOWN"
                local text_s, n = wrapped(l.text, CW - 2 * IN - 34, "md", 2)
                local fix_s, m = "", 0
                if l.fix then fix_s, m = wrapped("fix: " .. tostring(l.fix), CW - 2 * IN - 34, "sm", 2) end
                out[#out + 1] = { state = state, text = text_s, n = n, fix = fix_s, m = m }
            end
        end
        return out
    end

    function shape.profile(now_ms)
        local entry, it = current_profile()
        if not it then return doc_shape(entry) .. "|missing" end
        local parts = { "doc", tostring(app.doc_live(entry, now_ms)) }
        for _, r in ipairs(requirement_lines(it)) do parts[#parts + 1] = r.n .. "." .. r.m end
        return table.concat(parts, "|")
    end

    function build.profile(now_ms)
        local entry, it = current_profile()
        if not it then
            message(entry and entry.error or (entry and entry.doc and "Profile not found." or "Loading..."), C.muted)
            return
        end
        local top = row_area(120)
        local segs = seg_ring(top, 56, 58, 46, 8, #result_levels(it, true))
        arc(top, 56, 58, 34, 0, 360, C.tick, 1)
        local count = text_mid(top, 44, "", "n", C.text, 56 - 216)
        local short = text_mid(top, 70, "", "lbl", C.accent, 56 - 216)
        local verdict = text_at(top, 124, 6, "", "nm", C.none)
        local title = text_at(top, 124, 34, "", "md", C.text)
        local when = text_at(top, 124, 92, "", "lbl", C.faint)
        bind(function(now)
            local e, item = current_profile()
            if not item then return end
            local live = app.doc_live(e, now)
            local v = KNOWN_VERDICTS[item.verdict] and item.verdict or "UNKNOWN"
            local level = state_level(v, live)
            local levels = result_levels(item, live)
            paint_ring(segs, levels)
            local passed = 0
            for _, lv in ipairs(levels) do if lv == "ok" then passed = passed + 1 end end
            upd(count, { text = passed .. "/" .. #levels })
            upd(short, { text = level == "ok" and "PASS" or (level == "none" and "NOT LIVE" or "CHECK"),
                color = level == "ok" and C.accent or (level == "none" and C.faint or LEVEL_COLOR[level]) })
            upd(verdict, { text = VERDICT_WORD[v], color = level == "ok" and C.accent_text or LEVEL_COLOR[level] })
            upd(title, { text = (wrapped(item.title, CW - 130, "md", 2)) })
            upd(when, { text = live and ("EVALUATED " .. clean_text(item.when, 20):upper()) or "NOT LIVE",
                color = live and C.faint or C.warn })
        end)
        local reqs = requirement_lines(it)
        if #reqs > 0 then
            local h = 34
            for _, r in ipairs(reqs) do h = h + r.n * LINE_H.md + r.m * LINE_H.sm + 10 end
            local list = card(h)
            text_at(list, IN, 9, "REQUIREMENTS", "lbl", C.muted)
            local y, widgets = 34, {}
            for i, r in ipairs(reqs) do
                local ring = status_ring(list, IN - 2, y)
                local t = text_at(list, IN + 30, y, r.text, "md", C.text)
                local f = r.m > 0 and text_at(list, IN + 30, y + r.n * LINE_H.md, r.fix, "sm", C.muted) or nil
                widgets[i] = { ring = ring, text = t, fix = f }
                y = y + r.n * LINE_H.md + r.m * LINE_H.sm + 10
            end
            bind(function(now)
                local e, item = current_profile()
                if not item then return end
                local live = app.doc_live(e, now)
                for i, r in ipairs(requirement_lines(item)) do
                    local w = widgets[i]
                    if w then
                        local level = state_level(r.state, live)
                        set_status_ring(w.ring, level)
                        upd(w.text, { text = r.text, color = level == "ok" and C.text or LEVEL_TEXT[level] })
                        if w.fix then upd(w.fix, { text = r.fix }) end
                    end
                end
            end)
        end
        if app.doc_live(entry, now_ms) then
            local name = app.sel.name
            hold_button("HOLD TO RE-CHECK NOW", "ok", function()
                app.queue_action(system.millis(), { kind = "action", method = "POST", body = "{}",
                    timeout = RECHECK_TIMEOUT_MS,
                    path = READINESS_PATH .. "/" .. name .. "/run", store = "recheck:" .. name,
                    label = "Re-check", busy = "Re-checking (up to a minute)...", done = "Re-checked" })
            end)
        end
    end

    -- Settings (More) -----------------------------------------------------------------------------------

    function shape.settings()
        return (app.cfg and "c" or "-") .. "|" .. tostring(app.last_error ~= nil)
    end

    -- Voice alerts (ADR-0021): on / off, volume and a test, kept on this board; what is said comes from Sentinel.
    local function voice_card()
        local vc = card(156)
        text_at(vc, IN, 9, "VOICE ALERTS", "lbl", C.muted)
        local state = text_at(vc, IN, 28, "", "nm", C.text)
        local switch = W.button(vc, "", { x = CW - IN - 76, y = 12, w = 74, h = 40 }, function(now) app.voice.toggle(now) end)
        local vols = {}
        text_at(vc, IN, 76, "VOLUME", "lbl", C.muted)
        for i, v in ipairs({ 60, 80, 100 }) do
            vols[v] = button(vc, tostring(v), { x = 86 + (i - 1) * 66, y = 64, w = 58, h = 44 },
                function(now) app.voice.set_volume(v, now) end)
        end
        button(vc, "TEST", { x = CW - IN - 100, y = 64, w = 98, h = 44 }, function(now) app.voice.test(now) end)
        local detail = text_at(vc, IN, 118, "", "sm", C.muted)
        bind(function(now_ms)
            local v = app.voice.info(now_ms)
            local word = not v.on and "Off" or v.speaking and "On - speaking now"
                or v.listening and "On - listening" or "On - waiting for Sentinel"
            upd(state, { text = word, color = v.on and (v.listening or v.speaking) and C.accent_text or C.muted })
            upd(switch, { text = v.on and "ON" or "OFF", color = v.on and C.accent_text or C.muted,
                bg = v.on and C.accent_bg or C.card2, border = v.on and C.accent or C.line })
            for vol, b in pairs(vols) do
                local on = vol == v.volume
                upd(b, { color = on and C.accent_text or C.ice, bg = on and C.accent_bg or C.card2,
                    border = on and C.accent or C.line })
            end
            local text, color = "Says Sentinel's critical alerts while this app is open", C.muted
            if not v.on then
                text = "Alerts are still shown here and sent to the other channels"
            elseif v.problem then
                text, color = "Last try failed: " .. v.problem, C.warn
            elseif v.last then
                text = (v.last.ok and "Said " or "Could not say ") .. age_text(now_ms - v.last.at_ms) .. " ago: "
                    .. v.last.text
                color = v.last.ok and C.muted or C.warn
            end
            upd(detail, { text = fit(text, CW - 2 * IN, "sm"), color = color })
        end)
    end

    function build.settings()
        voice_card()
        local conn = card(80)
        local track = arc(conn, 34, 40, 20, 0, 360, C.track, 4)
        local poll = arc(conn, 34, 40, 20, -90, -89, C.accent, 4)
        local secs = text_mid(conn, 31, "", "lbl", C.accent_text, 34 - 216)
        text_at(conn, 68, 6, "CONNECTION", "lbl", C.muted)
        local state = text_at(conn, 68, 24, "", "nm", C.none)
        local detail = text_at(conn, 68, 50, "", "sm", C.faint)
        button(conn, "REFRESH", { x = CW - IN - 112, y = 18, w = 110, h = 44 }, function(now)
            if app.inflight then app.set_notice("Already updating", C.muted, now) else app.refresh_requested = true end
        end)
        local problem
        if app.last_error then
            local _, n = wrapped(app.last_error, CW - 2 * IN, "md", 3)
            local p = card(36 + n * LINE_H.md + 10, nil, { border = C.crit_line, bg = C.crit_bg })
            text_at(p, IN, 9, "LAST PROBLEM", "lbl", C.crit_text)
            problem = text_at(p, IN, 32, "", "md", C.text)
        end
        local about = card(80)
        text_at(about, IN, 9, "SERVER", "lbl", C.muted)
        local host = app.cfg and app.cfg.server:gsub("^https?://", "") or "not configured"
        text_at(about, IN, 28, fit(host, 200, "md"), "md", app.cfg and C.text or C.crit)
        text_at(about, IN, 52, "CONSOLE v" .. APP_VERSION, "lbl", C.faint)
        button(about, "CLOSE APP", { x = CW - IN - 130, y = 18, w = 128, h = 44 }, function() app.running = false end)
        message("Acknowledging and re-checking from this board are recorded in Sentinel's audit trail. Which alerts "
            .. "are spoken is set on the Sentinel dashboard (Notifications).")
        bind(function(now_ms)
            local c = app.connection_state(now_ms)
            local level = c == "LIVE" and "ok" or (c == "WAITING" and "none" or "warn")
            upd(conn, { border = level == "ok" and C.line or LEVEL_LINE[level] })
            upd(state, { text = c == "NO_DATA" and "NO DATA" or c, color = level == "ok" and C.accent_text
                or LEVEL_COLOR[level] })
            local since = app.last_ok_ms and (now_ms - app.last_ok_ms) or nil
            local frac = since and math.min(1, since / app.poll_ms) or 0
            set_arc(poll, 34, 40, 20, -90, -90 + math.floor(frac * 360))
            upd(poll, { line = level == "ok" and C.accent or LEVEL_COLOR[level], hidden = since == nil })
            upd(track, { line = C.track })
            upd(secs, { text = since and (math.floor(since / 1000) .. "s") or "-" })
            upd(detail, { text = fit((since and ("updated " .. age_text(since) .. " ago - ") or "") .. "every "
                .. math.floor(app.poll_ms / 1000) .. " s - stale " .. math.floor(app.stale_ms / 1000) .. " s",
                CW - 200, "sm") })
            if problem then upd(problem, { text = (wrapped(app.last_error or "none", CW - 2 * IN, "md", 3)) }) end
        end)
    end
end
