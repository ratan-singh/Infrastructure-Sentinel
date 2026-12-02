-- Sentinel board console v3: Home, the "Arc Reactor" HUD (ADR-0022). An outer ring with one segment per host and an
-- inner ring with one per service (worst first, starting at two o'clock), a tick ring and an accent arc that turns
-- while the data is live; in the centre how many systems are healthy and a chip for open incidents; the worst system
-- called out at two o'clock; voice alerts at the top left; hosts, services and readiness at the bottom. Normal is
-- ice white and steel; amber and red appear only for a problem. Each part opens the screen behind it.
return function(app, B, W, shape, build)
    local SYSTEMS_PATH = B.SYSTEMS_PATH
    local C = B.C
    local LEVEL_COLOR = B.LEVEL_COLOR
    local LEVEL_TEXT = B.LEVEL_TEXT
    local KNOWN_STATES = B.KNOWN_STATES
    local HOME_H = B.HOME_H
    local age_text = B.age_text
    local counts_level = B.counts_level
    local safe_id = B.safe_id
    local fit = B.fit
    local items_of = B.items_of
    local upd = W.upd
    local bind = W.bind
    local box = W.box
    local text_at = W.text_at
    local text_right = W.text_right
    local text_mid = W.text_mid
    local row_area = W.row_area
    local hotspot = W.hotspot
    local arc = W.arc
    local set_arc = W.set_arc
    local line = W.line
    local ticks = W.ticks
    local chip = W.chip
    local set_chip = W.set_chip
    local live_level = W.live_level
    local state_level = W.state_level
    local doc_shape = W.doc_shape

    local CX, CY = 240, 158 -- the rings' centre in the Home area (480 x 326)
    local R_HOST, R_SVC, R_TICK, R_IN = 116, 98, 84, 69
    local AT = -30 -- the first (worst) system sits at two o'clock, where the callout points
    local RING_MAX = 24

    local function ring_items(doc)
        local hosts, services = {}, {}
        for _, it in ipairs(items_of(doc)) do
            if type(it) == "table" and safe_id(it.id) then
                if it.kind == "host" then
                    if #hosts < RING_MAX then hosts[#hosts + 1] = it end
                elseif #services < RING_MAX then
                    services[#services + 1] = it
                end
            end
        end
        return hosts, services -- the server's order: worst first
    end

    function shape.home()
        local entry = app.entry_of(SYSTEMS_PATH)
        local hosts, services = ring_items(entry and entry.doc)
        return table.concat({ doc_shape(entry), #hosts, #services, app.current and "s" or "-" }, "|")
    end

    -- Segments of a ring, each with a wide faint glow underneath that shows only for a problem.
    local function segments(area, r, n, width, gap)
        local out, step = {}, 360 / math.max(1, n)
        for i = 1, math.max(1, n) do
            local mid = AT + (i - 1) * step
            local half = n > 1 and math.max(1, step / 2 - gap / 2) or 180
            local a0, a1 = mid - half, mid + half
            out[i] = { glow = arc(area, CX, CY, r, a0, a1, C.crit, width + 14, 46),
                seg = arc(area, CX, CY, r, a0, a1, C.track, width) }
        end
        return out
    end

    local function paint(segs, items, live, ok_color)
        for i, s in ipairs(segs) do
            local it = items[i]
            local level = "none"
            if it then level = state_level(KNOWN_STATES[it.state] and it.state or "UNKNOWN", live) end
            local problem = level == "crit" or level == "warn"
            upd(s.seg, { line = level == "ok" and ok_color or (level == "none" and C.tick or LEVEL_COLOR[level]) })
            upd(s.glow, { hidden = not problem, line = LEVEL_COLOR[level] })
        end
    end

    local function worst_item(doc)
        for _, it in ipairs(items_of(doc)) do
            if type(it) == "table" and safe_id(it.id) and it.state ~= "HEALTHY" then return it end
        end
        return nil
    end

    -- The centre chip: open incidents, or the connection when it is not live.
    local function chip_state(now_ms, live)
        if not app.cfg then return "NOT CONFIGURED", "crit" end
        local conn = app.connection_state(now_ms)
        if conn == "WAITING" then return "CONNECTING", "none" end
        if conn == "NO_DATA" then return "NO DATA", "crit" end
        if conn == "STALE" then return "STALE " .. age_text(now_ms - app.last_ok_ms):upper(), "warn" end
        local inc = app.current and app.current.lab and app.current.lab.incidents
        if not inc then return "NO INCIDENT DATA", "none" end
        if inc.critical > 0 then
            return inc.critical .. " CRITICAL - " .. (inc.critical_unacked > 0 and "NOT ACK" or "ACK"), "crit"
        end
        if inc.active > 0 then return inc.active .. " OPEN", "warn" end
        return live and "ALL CLEAR" or "NOT LIVE", live and "ok" or "none"
    end

    local function ready_readout(live)
        local cur = app.current
        local r = cur and cur.ready
        if not r then
            if not cur or #cur.readiness == 0 then return "-", "none" end
            local ready = 0
            for _, p in ipairs(cur.readiness) do if p.verdict == "READY" then ready = ready + 1 end end
            return ready .. "/" .. #cur.readiness, live_level(ready == #cur.readiness and "ok" or "warn", live)
        end
        if r.total == 0 then return "-", "none" end
        local level = r.not_ready > 0 and "crit" or (r.warnings > 0 and "warn") or (r.unknown > 0 and "none") or "ok"
        return r.ready .. "/" .. r.total, live_level(level, live)
    end

    function build.home()
        local area = row_area(HOME_H, 480)
        local entry = app.entry_of(SYSTEMS_PATH)
        local hosts, services = ring_items(entry and entry.doc)

        hotspot(area, CX - 128, CY - 120, 256, 236, function() app.set_view("systems") end)
        local hseg = segments(area, R_HOST, #hosts, 10, 4)
        local sseg = segments(area, R_SVC, #services, 4, 3)
        ticks(area, CX, CY, R_TICK, 60, 5)
        arc(area, CX, CY, R_IN, 0, 360, C.tick, 1)
        local turning = arc(area, CX, CY, R_IN, 200, 310, C.accent, 3)

        text_mid(area, CY - 60, "SYSTEMS", "lbl", C.muted)
        local big = text_mid(area, CY - 45, "-", "hg", C.text)
        local of = text_mid(area, CY + 17, "", "lbl", C.ice)
        local state_hot = hotspot(area, CX - 80, CY + 34, 160, 32, function() app.set_view("incidents") end)
        local state = chip(state_hot, 2, 4, 156, 24)

        -- The callout: the worst system, at two o'clock.
        local a = AT * math.pi / 180
        local px, py = math.floor(CX + (R_HOST + 9) * math.cos(a) + 0.5), math.floor(CY + (R_HOST + 9) * math.sin(a) + 0.5)
        local leader = line(area, { { x = px, y = py }, { x = px + 24, y = 54 }, { x = 456, y = 54 } }, C.crit, 2)
        local pin = box(area, px - 4, py - 4, 8, 8, C.crit, { radius = 4 })
        local target
        local callout = hotspot(area, 196, 0, 260, 56, function()
            if target then app.set_view("system", target) end
        end)
        local name = text_right(callout, 0, "", "nm", C.crit_text, 0)
        local detail = text_right(callout, 26, "", "sm", C.crit_pale, 0)

        text_at(area, 36, 2, "VOICE ALERTS", "lbl", C.muted)
        local voice = text_at(area, 36, 20, "", "lbl", C.accent)

        local readouts = {}
        for i, spec in ipairs({ { "HOSTS", "systems" }, { "SERVICES", "systems" }, { "READY", "readiness" } }) do
            local hot = hotspot(area, CX + (i - 2) * 140 - 60, 276, 120, 50, function() app.set_view(spec[2]) end)
            text_mid(hot, 4, spec[1], "lbl", C.muted)
            readouts[i] = text_mid(hot, 22, "-", "n", C.none)
        end

        bind(function(now_ms)
            local live = app.is_live(now_ms)
            local e = app.entry_of(SYSTEMS_PATH)
            local doc_live = app.doc_live(e, now_ms)
            local h_now, s_now = ring_items(e and e.doc)
            paint(hseg, h_now, doc_live, C.ice)
            paint(sseg, s_now, doc_live, C.steel)
            if live then
                local turn = math.floor(now_ms / 40) % 360
                set_arc(turning, CX, CY, R_IN, turn, turn + 110)
            end
            upd(turning, { line = live and C.accent or C.faint })

            local lab = app.current and app.current.lab
            local hc, sc = lab and lab.hosts, lab and lab.services
            local total = (hc and hc.total or 0) + (sc and sc.total or 0)
            local healthy = (hc and hc.healthy or 0) + (sc and sc.healthy or 0)
            upd(big, { text = total > 0 and tostring(healthy) or "-", color = live and C.text or C.muted })
            upd(of, { text = total > 0 and ("OF " .. total .. (live and " HEALTHY" or " - LAST KNOWN")) or "",
                color = live and C.ice or C.muted })
            local word, level = chip_state(now_ms, live)
            set_chip(state, word, level)

            local worst = e and doc_live and worst_item(e.doc)
            if not app.cfg then
                upd(name, { text = "NOT CONFIGURED", color = C.crit_text, hidden = false })
                upd(detail, { text = fit(app.cfg_error, 400, "sm"), hidden = false })
                upd(leader, { hidden = true })
                upd(pin, { hidden = true })
                target = nil
            elseif worst then
                local st = KNOWN_STATES[worst.state] and worst.state or "UNKNOWN"
                local lv = state_level(st, true)
                local color = lv == "none" and C.faint or LEVEL_COLOR[lv]
                upd(name, { text = fit(tostring(worst.name):upper(), 200, "nm"), color = LEVEL_TEXT[lv], hidden = false })
                upd(detail, { text = fit(worst.line or st, 156, "sm"), hidden = false })
                upd(leader, { line = color, hidden = false })
                upd(pin, { bg = color, hidden = false })
                target = { kind = worst.kind == "host" and "host" or "service", id = worst.id }
            else
                for _, o in ipairs({ name, detail, leader, pin }) do upd(o, { hidden = true }) end
                target = nil
            end

            local v = app.voice.info(now_ms)
            upd(voice, { text = not v.on and "OFF" or v.speaking and "SPEAKING" or v.listening and "ON - LISTENING"
                or "ON - WAITING", color = v.on and C.accent or C.faint })

            for i, counts in ipairs({ hc or false, sc or false }) do
                local c = counts or nil
                local lv = live_level(counts_level(c), live)
                upd(readouts[i], { text = c and (c.healthy .. "/" .. c.total) or "-",
                    color = lv == "ok" and C.text or LEVEL_TEXT[lv] })
            end
            local rtext, rlevel = ready_readout(live)
            upd(readouts[3], { text = rtext, color = rlevel == "ok" and C.text or LEVEL_TEXT[rlevel] })
        end)
    end
end
