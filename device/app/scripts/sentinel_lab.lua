-- Sentinel board console v3: Systems (hosts and services, worst first) and a host's or a service's page.
-- Each screen has a shape (what it lists) and a build (widgets plus binders); see main.lua. Home is sentinel_home.
return function(app, B, W, shape, build)
    local SYSTEMS_PATH = B.SYSTEMS_PATH
    local C = B.C
    local LEVEL_COLOR = B.LEVEL_COLOR
    local LEVEL_TEXT = B.LEVEL_TEXT
    local LEVEL_BG = B.LEVEL_BG
    local LEVEL_LINE = B.LEVEL_LINE
    local WORD = B.WORD
    local CW = B.CW
    local IN = B.IN
    local LINE_H = B.LINE_H
    local age_text = B.age_text
    local KNOWN_STATES = B.KNOWN_STATES
    local clean_text = B.clean_text
    local safe_id = B.safe_id
    local safe_level = B.safe_level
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
    local bar = W.bar
    local set_bar = W.set_bar
    local chip = W.chip
    local set_chip = W.set_chip
    local status_ring = W.status_ring
    local set_status_ring = W.set_status_ring
    local gauge = W.gauge
    local set_gauge = W.set_gauge
    local spark = W.spark
    local set_spark = W.set_spark
    local series_stats = W.series_stats
    local live_level = W.live_level
    local state_level = W.state_level
    local message = W.message
    local rows_card = W.rows_card
    local text_card = W.text_card
    local doc_shape = W.doc_shape
    local list_ids = W.list_ids
    local not_ready = W.not_ready
    local ROW_H = 46

    -- Systems -----------------------------------------------------------------------------------------

    local function split(doc)
        local hosts, services = {}, {}
        for _, it in ipairs(items_of(doc)) do
            if type(it) == "table" and safe_id(it.id) then
                if it.kind == "host" then hosts[#hosts + 1] = it else services[#services + 1] = it end
            end
        end
        return hosts, services
    end

    local function healthy_count(list)
        local n = 0
        for _, it in ipairs(list) do if it.state == "HEALTHY" then n = n + 1 end end
        return n
    end

    function shape.systems()
        local entry = app.entry_of(SYSTEMS_PATH)
        return doc_shape(entry) .. "|" .. list_ids(entry and entry.doc)
    end

    -- A panel of rows: a status ring, the name, its line, and when it reported (a host) or its latency (a service).
    local function list_panel(items)
        local n = math.min(#items, 15)
        local panel = card(n * ROW_H)
        for i = 1, n do
            local it = items[i]
            local id, kind = it.id, it.kind == "host" and "host" or "service"
            local row = W.card(ROW_H, function() app.set_view("system", { kind = kind, id = id }) end,
                { parent = panel, x = 0, y = (i - 1) * ROW_H, w = CW - 2, radius = 8, border = C.card, bg = C.card })
            local r = status_ring(row, 10, 12)
            local name = text_at(row, 42, 2, fit(it.name, 260, "md"), "md", C.text)
            local sub = text_at(row, 42, 23, "", "sm", C.muted)
            local right = text_right(row, 13, "", "sm", C.faint)
            bind(function(now_ms)
                local entry = app.entry_of(SYSTEMS_PATH)
                local item = find_item(entry and entry.doc, id)
                if not item then return end
                local st = KNOWN_STATES[item.state] and item.state or "UNKNOWN"
                local level = state_level(st, app.doc_live(entry, now_ms))
                local problem = level == "crit" or level == "warn"
                set_status_ring(r, level)
                upd(row, { bg = problem and LEVEL_BG[level] or C.card, border = problem and LEVEL_BG[level] or C.card })
                upd(name, { color = problem and LEVEL_TEXT[level] or C.text })
                upd(sub, { text = fit(item.line, CW - 140, "sm"), color = problem and LEVEL_TEXT[level] or C.muted })
                local word = clean_text(item.seen or "", 12)
                if kind == "service" then
                    word = (WORD[st] or st) .. (tonumber(item.lat) and ("  " .. math.floor(item.lat) .. " ms") or "")
                end
                upd(right, { text = word, color = problem and LEVEL_COLOR[level] or C.faint })
            end)
        end
    end

    function build.systems()
        local entry = app.entry_of(SYSTEMS_PATH)
        if not_ready(entry) then return end
        local hosts, services = split(entry.doc)
        if #hosts + #services == 0 then return message("No hosts or services monitored yet.") end
        if #hosts > 0 then
            section("HOSTS   " .. healthy_count(hosts) .. "/" .. #hosts .. " HEALTHY")
            list_panel(hosts)
        end
        if #services > 0 then
            section("SERVICES   " .. healthy_count(services) .. "/" .. #services .. " UP")
            list_panel(services)
        end
    end

    -- A host or a service ---------------------------------------------------------------------------------

    -- What a check observed, and what it expected.
    local function observed_text(doc)
        local exp = tostring(doc.exp or "")
        return tostring(doc.obs or "") .. (exp ~= "" and ("\nexpected: " .. exp) or "")
    end

    function shape.system()
        local entry = app.entry_of(app.view_path())
        local doc = entry and entry.doc
        if not doc then return doc_shape(entry) end
        local series = type(doc.series) == "table" and doc.series or {}
        local lines = doc.type == "jenkins" and list_len(doc.lines) or 0
        local _, obs = wrapped(observed_text(doc), CW - 2 * IN, "md", 5)
        return table.concat({ "doc", tostring(doc.kind), list_len(doc.reasons), list_len(doc.rows), list_len(doc.facts),
            list_len(doc.tiles), series.cpu and "c" or "", series.mem and "m" or "", series.lat and "l" or "", lines,
            obs }, "|")
    end

    local function fact(doc, label)
        for _, f in ipairs(type(doc.facts) == "table" and doc.facts or {}) do
            if type(f) == "table" and f[1] == label then return f[2] end
        end
        return nil
    end

    -- The state line under the title: a chip (state and for how long) and when the data was taken.
    local function state_row(path)
        local area = row_area(26)
        local state = chip(area, 0, 1, 210, 24)
        local when = text_at(area, 222, 2, "", "sm", C.faint)
        bind(function(now_ms)
            local entry = app.entry_of(path)
            local d = entry and entry.doc
            if not d then return end
            local live = app.doc_live(entry, now_ms)
            local st = KNOWN_STATES[d.state] and d.state or "UNKNOWN"
            local since = type(d.lines) == "table" and tostring(d.lines[1] or ""):match("since (.-) ago") or nil
            local word = d.kind == "service" and (WORD[st] or st) or st
            set_chip(state, word .. (since and ("  " .. since:upper()) or ""), state_level(st, live))
            local seen = d.kind == "service" and ("checked " .. clean_text(d.seen or "?", 12))
                or ("reported " .. clean_text(fact(d, "Last report") or "?", 12))
            upd(when, { text = live and seen or ("not live: as of " .. age_text(now_ms - (entry.at_ms or now_ms))
                .. " ago"), color = live and C.faint or C.warn })
        end)
    end

    -- Why a system is not healthy: one panel per reason in its level's colour; a percentage gets a bar with the line
    -- it must drop below to clear.
    local function reasons(doc, path)
        for i, r in ipairs(type(doc.reasons) == "table" and doc.reasons or {}) do
            if type(r) == "table" and i <= 3 then
                local value, clear, name = parse_metric(r.t)
                local level = safe_level(r.l)
                local c = card(value and 62 or 46, nil, { bg = LEVEL_BG[level], border = LEVEL_LINE[level] })
                if value then
                    text_at(c, IN, 6, fit((name or "VALUE"):upper(), 120, "lbl"), "lbl", LEVEL_TEXT[level])
                    text_at(c, IN, 24, clean_text(value, 8) .. "%", "n", LEVEL_COLOR[level])
                    text_right(c, 6, clear and ("clears below " .. math.floor(clear) .. "%") or "", "sm", LEVEL_TEXT[level])
                    local b = bar(c, 140, 38, CW - 140 - IN - 2, 6)
                    set_bar(b, value, level)
                    if clear then
                        box(c, 140 + math.floor((CW - 152) * clear / 100), 32, 2, 18, C.text)
                    end
                else
                    text_at(c, IN, 11, fit(r.t, CW - 2 * IN, "md"), "md", LEVEL_TEXT[level])
                end
                bind(function(now_ms)
                    upd(c, { border = app.doc_live(app.entry_of(path), now_ms) and LEVEL_LINE[level] or C.line })
                end)
            end
        end
    end

    -- Four arc gauges (CPU, RAM, disk, temperature or swap): the value inside, the detail below.
    local function gauges(path)
        local area = row_area(118)
        local widgets = {}
        for i = 1, 4 do
            local cx = 54 + (i - 1) * 108
            local entry = app.entry_of(path)
            local t = entry and entry.doc and type(entry.doc.tiles) == "table" and entry.doc.tiles[i] or {}
            local limit = type(t) == "table" and tonumber(tostring(t.s or ""):match("warns at (%d+)")) or nil
            widgets[i] = { g = gauge(area, cx, 46, 36, 6, limit),
                value = text_mid(area, 30, "", "h", C.text, cx - 216),
                label = text_mid(area, 52, "", "lbl", C.muted, cx - 216),
                sub = text_mid(area, 92, "", "sm", C.faint, cx - 216) }
        end
        bind(function(now_ms)
            local entry = app.entry_of(path)
            local d = entry and entry.doc
            if not d then return end
            local live = app.doc_live(entry, now_ms)
            local list = type(d.tiles) == "table" and d.tiles or {}
            for i, w in ipairs(widgets) do
                local t = type(list[i]) == "table" and list[i] or {}
                local level = live_level(t.l, live)
                set_gauge(w.g, t.v, level)
                upd(w.value, { text = clean_text(t.t or "-", 7), color = level == "ok" and C.text or LEVEL_TEXT[level] })
                upd(w.label, { text = clean_text(t.k or "", 6) })
                upd(w.sub, { text = fit(t.s or "", 104, "sm") })
            end
        end)
    end

    -- The last hour as one or two small line charts with their minimum, average and maximum.
    local function history_card(path, keys, top_of)
        local c = card(150)
        text_at(c, IN, 9, "LAST HOUR", "lbl", C.muted)
        text_right(c, 9, "min - max", "lbl", C.faint)
        box(c, IN, 112, CW - 2 * IN, 1, C.line)
        local lines, legends = {}, {}
        for i, k in ipairs(keys) do
            lines[i] = spark(c, IN, 34, k.color)
            legends[i] = i == 1 and text_at(c, IN, 120, "", "sm", k.color) or text_right(c, 120, "", "sm", k.color)
        end
        bind(function()
            local entry = app.entry_of(path)
            local d = entry and entry.doc
            local series = d and type(d.series) == "table" and d.series or {}
            for i, k in ipairs(keys) do
                local values = series[k.key]
                if type(values) == "table" and #values >= 2 then
                    local lo, avg, hi = series_stats(values)
                    local legend = k.label .. " avg " .. avg .. k.unit .. "  " .. lo .. " - " .. hi .. k.unit
                    upd(legends[i], { text = fit(legend, (CW - 2 * IN) / #keys - 8, "sm") })
                    set_spark(lines[i], values, CW - 2 * IN, 70, top_of(hi))
                end
            end
        end)
    end

    local function host_detail(doc, path)
        gauges(path)
        reasons(doc, path)
        local series = type(doc.series) == "table" and doc.series or {}
        if series.cpu or series.mem then
            history_card(path, { { key = "cpu", label = "CPU", unit = "%", color = C.accent },
                { key = "mem", label = "RAM", unit = "%", color = C.ice } }, function() return 100 end)
        end
        local rows = type(doc.rows) == "table" and doc.rows or {}
        if #rows > 0 then
            local widgets = rows_card("INVENTORY AND KERNEL", rows, true)
            bind(function(now_ms)
                local entry = app.entry_of(path)
                local d = entry and entry.doc
                local live = app.doc_live(entry, now_ms)
                for i, w in ipairs(widgets) do
                    local r = d and type(d.rows) == "table" and d.rows[i]
                    if type(r) == "table" then
                        local level = live_level(r.l, live)
                        upd(w.dot, { bg = level == "ok" and C.ice or LEVEL_COLOR[level] })
                        upd(w.name, { text = fit(r.t, 160, "md") })
                        upd(w.value, { text = fit(r.v, CW - 2 * IN - 190, "md"),
                            color = level == "ok" and C.text or LEVEL_TEXT[level] })
                    end
                end
            end)
        end
    end

    local function facts_card(path, title)
        local entry = app.entry_of(path)
        local facts = entry and entry.doc and type(entry.doc.facts) == "table" and entry.doc.facts or {}
        if #facts == 0 then return end
        local widgets = rows_card(title, facts, false)
        bind(function()
            local e = app.entry_of(path)
            local list = e and e.doc and type(e.doc.facts) == "table" and e.doc.facts or {}
            for i, w in ipairs(widgets) do
                local f = list[i]
                if type(f) == "table" then
                    upd(w.name, { text = fit(f[1], 150, "md") })
                    upd(w.value, { text = fit(f[2], CW - 2 * IN - 170, "md") })
                end
            end
        end)
    end

    local function service_detail(doc, path)
        local area = row_area(96)
        local half = math.floor((CW - 10) / 2)
        local status = card(96, nil, { parent = area, w = half, x = 0, y = 0 })
        text_at(status, IN, 9, "STATUS", "lbl", C.muted)
        local word = text_at(status, IN, 30, "", "nl", C.none)
        local checked = text_at(status, IN, 68, "", "sm", C.faint)
        local latency = card(96, nil, { parent = area, w = half, x = half + 10, y = 0 })
        text_at(latency, IN, 9, "LATENCY", "lbl", C.muted)
        local lat = text_at(latency, IN, 30, "", "nl", C.text)
        local stats = text_at(latency, IN, 68, "", "sm", C.faint)
        -- The share of recent runs that answered, with one cell per run (oldest first).
        local strip_card = card(92)
        text_at(strip_card, IN, 9, "ANSWERED", "lbl", C.muted)
        local share = text_right(strip_card, 7, "", "sm", C.text)
        local cells, n = {}, 24
        local cell_w = math.floor((CW - 2 * IN - (n - 1) * 3) / n)
        for i = 1, n do
            cells[i] = box(strip_card, IN + (i - 1) * (cell_w + 3), 38, cell_w, 38, C.track, { radius = 2 })
        end
        bind(function(now_ms)
            local entry = app.entry_of(path)
            local d = entry and entry.doc
            if not d then return end
            local live = app.doc_live(entry, now_ms)
            local st = KNOWN_STATES[d.state] and d.state or "UNKNOWN"
            local level = state_level(st, live)
            upd(word, { text = WORD[st] or st, color = level == "ok" and C.text or LEVEL_COLOR[level] })
            upd(checked, { text = "checked " .. clean_text(d.seen or "?", 12) })
            upd(lat, { text = tonumber(d.lat) and (math.floor(d.lat) .. " ms") or "-", color = live and C.text or C.muted })
            local max = math.floor(tonumber(d.max) or 0)
            upd(stats, { text = tonumber(d.avg) and ("avg " .. math.floor(d.avg) .. " ms, max " .. max .. " ms") or "" })
            local runs = math.floor(tonumber(d.runs) or 0)
            upd(share, { text = tonumber(d.pct) and (math.floor(d.pct) .. "% of the last " .. runs .. " runs")
                or "no runs yet" })
            local strip = type(d.strip) == "string" and d.strip or ""
            local offset = n - #strip
            for i = 1, n do
                local ch = i > offset and strip:sub(i - offset, i - offset) or ""
                local lv = ch == "P" and "ok" or ch == "W" and "warn" or ch == "F" and "crit" or nil
                local shown = lv and live_level(lv, live)
                upd(cells[i], { bg = shown and (shown == "ok" and C.steel or LEVEL_COLOR[shown]) or C.track })
            end
        end)
        local series = type(doc.series) == "table" and doc.series or {}
        if series.lat then
            history_card(path, { { key = "lat", label = "Latency", unit = " ms", color = C.accent } },
                function(hi) return math.max(10, math.floor(hi * 1.2 + 1)) end)
        end
        local _, _, observed = text_card("OBSERVED", observed_text(doc), C.text, 5)
        bind(function()
            local entry = app.entry_of(path)
            local d = entry and entry.doc
            if not d then return end
            upd(observed, { text = (wrapped(observed_text(d), CW - 2 * IN, "md", 5)) })
        end)
    end

    function build.system()
        local path = app.view_path()
        local entry = app.entry_of(path)
        if not_ready(entry) then return end
        local doc = entry.doc
        state_row(path)
        if doc.kind == "host" then
            host_detail(doc, path)
            facts_card(path, "HOST")
        else
            reasons(doc, path)
            service_detail(doc, path)
            facts_card(path, "CHECK")
            if doc.type == "jenkins" and type(doc.lines) == "table" then
                local lines = {}
                for i = 1, math.min(#doc.lines, 12) do lines[i] = clean_text(doc.lines[i], 100) end
                text_card("JENKINS", table.concat(lines, "\n"), C.text, 14)
            end
        end
    end
end
