-- Sentinel board console v3: widgets (panels, chips, bars, sparklines), the HUD drawing (rings, gauges and icons,
-- drawn with the line widget, whose colour the board sets) and the per-frame updates that keep them current. Touches
-- LVGL only for what changed. Loaded by main.lua with the shared app state.
local lvgl, system = require("lvgl"), require("system")

return function(app, B)
    local HOLD_GUARD_MS = B.HOLD_GUARD_MS
    local C = B.C
    local LEVEL_COLOR = B.LEVEL_COLOR
    local LEVEL_BG = B.LEVEL_BG
    local LEVEL_LINE = B.LEVEL_LINE
    local STATE_LEVEL = B.STATE_LEVEL
    local CW = B.CW
    local IN = B.IN
    local LINE_H = B.LINE_H
    local safe_name = B.safe_name
    local safe_level = B.safe_level
    local wrapped = B.wrapped
    local items_of = B.items_of
    local fonts, ui = app.fonts, app.ui
    local seen = app.seen
    local binders = {} -- per-frame updates of the current body
    local RAD = math.pi / 180

    -- Update a widget, touching LVGL only for what changed: text, text colour, background, border, line colour, size.
    local function upd(o, p)
        if not o then return end
        local last = seen[o]
        if not last then last = {}; seen[o] = last end
        if p.text ~= nil and last.text ~= p.text then o:set_text(p.text); last.text = p.text end
        local style
        if p.color and last.color ~= p.color then style = { text_color = p.color }; last.color = p.color end
        if p.bg and last.bg ~= p.bg then style = style or {}; style.bg_color = p.bg; last.bg = p.bg end
        if p.border and last.border ~= p.border then
            style = style or {}; style.border_color = p.border; last.border = p.border
        end
        if p.line and last.line ~= p.line then style = style or {}; style.line_color = p.line; last.line = p.line end
        if style then o:set_style(style) end
        if p.w and (last.w ~= p.w or last.h ~= p.h) then
            -- This firmware refuses a zero size ("width and height must be positive"): never ask for one.
            o:set_size(math.max(1, p.w), math.max(1, p.h or last.h or 1))
            last.w, last.h = p.w, p.h
        end
        if p.hidden ~= nil and last.hidden ~= p.hidden then
            if p.hidden then o:add_flag("HIDDEN") else o:clear_flag("HIDDEN") end
            last.hidden = p.hidden
        end
    end

    local function bind(fn)
        binders[#binders + 1] = fn
    end

    local function reset()
        binders = {}
    end

    local function run_binders(now_ms)
        for _, fn in ipairs(binders) do fn(now_ms) end
    end

    -- A plain rectangle that never takes touches or scrolls (decorations, bars, dots, chips).
    local function box(parent, x, y, w, h, bg, opts)
        opts = opts or {}
        local o = lvgl.object(parent, { x = x, y = y, w = w, h = h, radius = opts.radius or 0, bg_color = bg,
            border_width = opts.border and (opts.border_w or 1) or 0, border_color = opts.border or bg, pad = 0,
            bg_opa = opts.bg_opa })
        o:clear_flag("SCROLLABLE")
        o:clear_flag("CLICKABLE")
        return o
    end

    local function text_at(parent, x, y, value, role, color)
        return lvgl.label(parent, { text = value or "", x = x, y = y, text_color = color or C.text,
            font = fonts[role] })
    end

    -- A label aligned to its parent's top right (its width follows its text).
    local function text_right(parent, y, value, role, color, inset)
        local o = lvgl.label(parent, { text = value or "", text_color = color or C.text, font = fonts[role] })
        o:align("top_right", -(inset or IN), y)
        return o
    end

    -- A label centred on its parent at a height.
    local function text_mid(parent, y, value, role, color, dx)
        local o = lvgl.label(parent, { text = value or "", text_color = color or C.text, font = fonts[role] })
        o:align("top_mid", dx or 0, y)
        return o
    end

    -- A panel in the body: a plain one, or a button when it opens something.
    local function card(h, on_tap, opts)
        opts = opts or {}
        local spec = { x = opts.x, y = opts.y, w = opts.w or CW, h = h, radius = opts.radius or 10,
            bg_color = opts.bg or C.card, border_width = 1, border_color = opts.border or C.line, pad = 0 }
        local o
        if on_tap then
            spec.text = "" -- the board's buttons are always given a text (its content is drawn by child labels)
            o = lvgl.button(opts.parent or ui.body, spec)
            o:on("clicked", on_tap)
        else
            o = lvgl.object(opts.parent or ui.body, spec)
            o:clear_flag("CLICKABLE")
        end
        o:clear_flag("SCROLLABLE")
        return o
    end

    -- A transparent area of a given size in the body, for widgets placed by coordinates.
    local function row_area(h, w)
        local o = lvgl.object(ui.body, { w = w or CW, h = h, bg_opa = 0, border_width = 0, pad = 0 })
        o:clear_flag("SCROLLABLE")
        o:clear_flag("CLICKABLE")
        return o
    end

    -- A transparent button over an area (tap targets on the HUD).
    local function hotspot(parent, x, y, w, h, on_tap)
        local b = lvgl.button(parent, { text = "", x = x, y = y, w = w, h = h, bg_opa = 0, border_width = 0, pad = 0 })
        b:on("clicked", on_tap)
        return b
    end

    local function section(title, color)
        return lvgl.label(ui.body, { text = title, text_color = color or C.muted, font = fonts.lbl })
    end

    -- A thin bar: a track and a fill whose width and colour follow a 0-100 value and a level. Without a value (a host
    -- with no current data) the fill keeps its smallest width in the track's colour, so it does not show.
    local function bar(parent, x, y, w, h)
        h = h or 6
        box(parent, x, y, w, h, C.track, { radius = 3 })
        return { fill = box(parent, x, y, 2, h, C.none, { radius = 3 }), w = w, h = h }
    end

    local function set_bar(b, value, level)
        local v = tonumber(value)
        if not v then
            upd(b.fill, { bg = C.track, w = 2, h = b.h })
            return
        end
        local width = math.max(2, math.floor(math.min(100, math.max(0, v)) * b.w / 100))
        upd(b.fill, { bg = LEVEL_COLOR[level] or C.none, w = width, h = b.h })
    end

    -- A chip: a small box with a word, tinted by level (states, verdicts, "1 CRITICAL - ACK").
    local function chip(parent, x, y, w, h)
        local b = box(parent, x, y, w, h or 24, C.none_bg, { radius = 4, border = C.line })
        local l = lvgl.label(b, { text = "", text_color = C.none, font = fonts.lbl })
        l:align("center", 0, 0)
        return { box = b, label = l }
    end

    local function set_chip(p, value, level)
        upd(p.box, { bg = LEVEL_BG[level], border = level == "ok" and C.accent_line or LEVEL_LINE[level] })
        upd(p.label, { text = value, color = level == "ok" and C.accent_text or LEVEL_COLOR[level] })
    end

    -- HUD drawing: arcs, rings and icons are polylines (the line widget). Angles are degrees, clockwise from three
    -- o'clock; points are whole pixels in the parent's coordinates. Without the line widget nothing is drawn and the
    -- numbers carry the screen alone.

    local function arc_points(cx, cy, r, a0, a1)
        local n = math.max(2, math.floor(math.abs(a1 - a0) / 4) + 2) -- a point at least every 4 degrees
        local pts = {}
        for i = 0, n - 1 do
            local a = (a0 + (a1 - a0) * i / (n - 1)) * RAD
            pts[#pts + 1] = { x = math.floor(cx + r * math.cos(a) + 0.5), y = math.floor(cy + r * math.sin(a) + 0.5) }
        end
        return pts
    end

    local function line(parent, pts, color, width, opa)
        local spec = { points = pts, x = 0, y = 0, line_color = color, line_width = width or 2 }
        if opa then spec.opa = opa end
        local ok, l = pcall(lvgl.line, parent, spec)
        if not ok then return nil end
        pcall(function() l:clear_flag("CLICKABLE") end)
        return l
    end

    local function arc(parent, cx, cy, r, a0, a1, color, width, opa)
        return line(parent, arc_points(cx, cy, r, a0, a1), color, width, opa)
    end

    -- Move an arc (a gauge's value, the turning accent); only when its span changed.
    local function set_arc(l, cx, cy, r, a0, a1)
        if not l then return end
        local key = math.floor(a0) .. ":" .. math.floor(a1)
        if seen[l] and seen[l].span == key then return end
        local s = seen[l] or {}
        seen[l] = s
        if pcall(function() l:set_points(arc_points(cx, cy, r, a0, math.max(a1, a0 + 1))) end) then s.span = key end
    end

    -- A ring cut into n equal segments with a gap between them; the first is centred on angle `at`.
    local function ring(parent, cx, cy, r, n, gap, width, at)
        local out, step = {}, 360 / math.max(1, n)
        for i = 1, n do
            local mid = at + (i - 1) * step
            local half = math.max(1, step / 2 - gap / 2)
            out[i] = { glow = nil, l = arc(parent, cx, cy, r, mid - half, mid + half, C.track, width), mid = mid,
                half = half }
        end
        return out
    end

    -- Short radial strokes around a circle (the tick ring of the HUD).
    local function ticks(parent, cx, cy, r, count, major_every)
        for i = 0, count - 1 do
            local major = i % major_every == 0
            local a = (i * 360 / count - 90) * RAD
            local r0, r1 = major and r - 6 or r - 3, major and r + 6 or r + 3
            line(parent, { { x = math.floor(cx + r0 * math.cos(a) + 0.5), y = math.floor(cy + r0 * math.sin(a) + 0.5) },
                { x = math.floor(cx + r1 * math.cos(a) + 0.5), y = math.floor(cy + r1 * math.sin(a) + 0.5) } },
                major and C.faint or C.tick, major and 2 or 1)
        end
    end

    -- A small status ring for list rows: healthy is an open ice ring, a problem a full ring in its level's colour
    -- with a dot, no data a grey ring.
    local function status_ring(parent, x, y)
        local cx, cy = x + 11, y + 11
        local r = { open = arc(parent, cx, cy, 8, -80, 250, C.ice, 2), full = arc(parent, cx, cy, 8, 0, 360, C.crit, 2),
            dot = box(parent, cx - 3, cy - 3, 7, 7, C.crit, { radius = 4 }) }
        return r
    end

    local function set_status_ring(r, level)
        local problem = level == "crit" or level == "warn"
        upd(r.open, { hidden = problem, line = level == "none" and C.faint or C.ice })
        upd(r.full, { hidden = not problem, line = LEVEL_COLOR[level] })
        upd(r.dot, { hidden = not problem, bg = LEVEL_COLOR[level] })
    end

    -- A 270-degree gauge (host tiles): a track, a value arc and an amber tick at the limit, if one is given.
    local function gauge(parent, cx, cy, r, width, limit)
        local g = { cx = cx, cy = cy, r = r }
        arc(parent, cx, cy, r, 135, 405, C.track, width)
        g.value = arc(parent, cx, cy, r, 135, 136, C.ice, width)
        if limit then
            local a = (135 + limit * 2.7) * RAD
            line(parent, { { x = math.floor(cx + (r - width) * math.cos(a) + 0.5),
                y = math.floor(cy + (r - width) * math.sin(a) + 0.5) },
                { x = math.floor(cx + (r + width) * math.cos(a) + 0.5),
                    y = math.floor(cy + (r + width) * math.sin(a) + 0.5) } }, C.warn, 2)
        end
        return g
    end

    local function set_gauge(g, value, level)
        local v = tonumber(value)
        if not g.value then return end
        if not v then
            upd(g.value, { line = C.track })
            return
        end
        set_arc(g.value, g.cx, g.cy, g.r, 135, 135 + math.min(100, math.max(0, v)) * 2.7)
        upd(g.value, { line = level == "ok" and C.ice or LEVEL_COLOR[level] })
    end

    -- Icons for the navigation, drawn in a 22 x 22 box.
    local ICONS = {
        home = { { 3, 11, 11, 4, 19, 11 }, { 5, 10, 5, 19, 17, 19, 17, 10 } },
        systems = { { 3, 4, 19, 4, 19, 9, 3, 9, 3, 4 }, { 3, 13, 19, 13, 19, 18, 3, 18, 3, 13 } },
        incidents = { { 11, 3, 2, 19, 20, 19, 11, 3 }, { 11, 9, 11, 13 }, { 11, 15, 11, 17 } },
        readiness = { { 11, 2, 4, 5, 4, 11, 7, 16, 11, 20, 15, 16, 18, 11, 18, 5, 11, 2 }, { 7, 11, 10, 14, 15, 8 } },
        settings = { { 5, 10, 5, 12 }, { 11, 10, 11, 12 }, { 17, 10, 17, 12 } },
    }

    local function icon(parent, name, x, y, color)
        local out = {}
        for _, flat in ipairs(ICONS[name] or {}) do
            local pts = {}
            for i = 1, #flat, 2 do pts[#pts + 1] = { x = x + flat[i], y = y + flat[i + 1] } end
            out[#out + 1] = line(parent, pts, color, name == "settings" and 3 or 2)
        end
        return out
    end

    local function set_icon(parts, color)
        for _, l in ipairs(parts) do upd(l, { line = color }) end
    end

    -- A small line chart for a list of 0-100 (or 0-top) values. Optional: if the firmware has no line widget, the
    -- panel shows its numbers only.
    local function spark(parent, x, y, color)
        local ok, l = pcall(lvgl.line, parent, { points = { { x = 0, y = 0 }, { x = 1, y = 0 } }, x = x, y = y,
            line_color = color, line_width = 2 })
        if not ok then return nil end
        pcall(function() l:clear_flag("CLICKABLE") end)
        return l
    end

    local function set_spark(l, values, w, h, top)
        if not l or type(values) ~= "table" or #values < 2 then return end
        local pts, n = {}, #values
        for i = 1, n do
            local v = math.max(0, math.min(tonumber(values[i]) or 0, top))
            pts[i] = { x = math.floor((i - 1) * (w - 1) / (n - 1)), y = h - math.floor(v * h / top) }
        end
        local key = table.concat({ n, top, pts[1].y, pts[n].y, tostring(values[math.floor(n / 2)]) }, ",")
        if seen[l] == key then return end
        if pcall(function() l:set_points(pts) end) then seen[l] = key end
    end

    local function series_stats(values)
        local lo, hi, sum = nil, nil, 0
        for _, v in ipairs(values) do
            local n = tonumber(v) or 0
            lo, hi, sum = (lo and math.min(lo, n) or n), (hi and math.max(hi, n) or n), sum + n
        end
        return lo or 0, math.floor(sum / math.max(1, #values) + 0.5), hi or 0
    end

    -- Levels are shown only while the data is live; otherwise everything is grey.
    local function live_level(level, live)
        if not live then return "none" end
        return safe_level(level)
    end

    local function state_level(state, live)
        if not live then return "none" end
        return STATE_LEVEL[state] or "none"
    end

    -- Hold buttons: a long press acts; while the finger is down the screen is not rebuilt under it.
    local function hold_button(text, level, on_hold, parent, spec)
        spec = spec or {}
        local color = level == "crit" and C.crit or C.accent
        local b = lvgl.button(parent or ui.body, { text = text, x = spec.x, y = spec.y, w = spec.w or CW,
            h = spec.h or 48, radius = 10, bg_color = level == "crit" and C.crit_bg or C.accent_bg,
            text_color = level == "crit" and C.alert_text or C.accent_text, border_width = 1, border_color = color,
            font = fonts.nm })
        b:on("long_pressed", on_hold)
        b:on("pressed", function() app.holding_until_ms = system.millis() + HOLD_GUARD_MS end)
        b:on("released", function() app.holding_until_ms = 0 end)
        return b
    end

    -- A plain button in the instrument style (outlined, dark).
    local function button(parent, text, spec, on_click)
        local b = lvgl.button(parent, { text = text, x = spec.x, y = spec.y, w = spec.w, h = spec.h or 44,
            radius = 9, bg_color = spec.on and C.accent_bg or C.card2, text_color = spec.on and C.accent_text or C.ice,
            border_width = 1, border_color = spec.on and C.accent or C.line, font = fonts.nm })
        b:on("clicked", function()
            on_click(system.millis())
            app.dirty = true
        end)
        return b
    end

    local function message(text, color)
        local s, n = wrapped(text, CW - 2 * IN, "md")
        local c = card(n * LINE_H.md + 2 * IN)
        text_at(c, IN, IN, s, "md", color or C.muted)
    end

    -- A panel with a title and rows of name / value (facts), or name / value with a status dot (status rows).
    local function rows_card(title, rows, with_dot)
        local h = 34 + #rows * 30 + 6
        local c = card(h)
        text_at(c, IN, 9, title, "lbl", C.muted)
        local out = {}
        for i, r in ipairs(rows) do
            local y = 34 + (i - 1) * 30
            local dot = with_dot and box(c, IN, y + 7, 7, 7, C.none, { radius = 4 }) or nil
            local name = text_at(c, with_dot and IN + 15 or IN, y, "", "md", C.muted)
            local value = text_right(c, y, "", "md", C.text)
            out[i] = { dot = dot, name = name, value = value }
        end
        return out
    end

    -- A panel with a title and a block of wrapped text.
    local function text_card(title, value, color, max_lines)
        local s, n = wrapped(value, CW - 2 * IN, "md", max_lines)
        local c = card(36 + n * LINE_H.md + 10)
        local t = text_at(c, IN, 9, title, "lbl", C.muted)
        local body = text_at(c, IN, 32, s, "md", color or C.text)
        return c, t, body
    end

    -- Each screen has a shape (what it lists; the body is rebuilt when it changes) and a build (widgets, plus binders
    -- that keep them current).

    local function doc_shape(entry)
        if not entry then return "loading" end
        if not entry.doc then return entry.error and "error" or "loading" end
        return "doc"
    end

    local function list_ids(doc, pick)
        local ids = {}
        for _, it in ipairs(items_of(doc)) do
            if type(it) == "table" and (not pick or pick(it)) then
                ids[#ids + 1] = tostring(it.id or safe_name(it.name))
            end
        end
        return table.concat(ids, ",")
    end

    local function not_ready(entry)
        local status = doc_shape(entry)
        if status == "doc" then return false end
        message(status == "error" and entry.error or "Loading...", status == "error" and C.crit or C.muted)
        return true
    end

    return { upd = upd, bind = bind, reset = reset, run_binders = run_binders, box = box, text_at = text_at,
        text_right = text_right, text_mid = text_mid, card = card, row_area = row_area, hotspot = hotspot,
        section = section, bar = bar, set_bar = set_bar, chip = chip, set_chip = set_chip, arc = arc,
        set_arc = set_arc, line = line, ring = ring, ticks = ticks, status_ring = status_ring,
        set_status_ring = set_status_ring, gauge = gauge, set_gauge = set_gauge, icon = icon, set_icon = set_icon,
        spark = spark, set_spark = set_spark, series_stats = series_stats, live_level = live_level,
        state_level = state_level, hold_button = hold_button, button = button, message = message,
        rows_card = rows_card, text_card = text_card, doc_shape = doc_shape, list_ids = list_ids,
        not_ready = not_ready }
end
