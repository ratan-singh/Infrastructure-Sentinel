-- Sentinel board console v3: the spoken-alert takeover (ADR-0022). While the board speaks a critical alert, and for
-- a short while after, the whole screen shows it: what it is about, what was said, a voice waveform, hold to
-- acknowledge (when Sentinel named the incident and the data is live), and Later. Later or an acknowledgement puts the
-- screen back; a new critical alert brings it again. Built once, over everything, and hidden when not needed.
local lvgl, system = require("lvgl"), require("system")

return function(app, B, W)
    local C = B.C
    local INCIDENTS_PATH = B.INCIDENTS_PATH
    local fit = B.fit
    local wrapped = B.wrapped
    local upd = W.upd
    local box = W.box
    local text_at = W.text_at
    local text_mid = W.text_mid
    local arc = W.arc
    local ticks = W.ticks
    local hold_button = W.hold_button
    local T = {}
    local layer, title, subject, caption, state, hold, later, open
    local bars, heights = {}, {}
    local dismissed, alert_now
    local WAVE = { 8, 14, 24, 34, 46, 58, 66, 72, 66, 52, 60, 44, 30, 20, 12, 6 }
    local CY = 176

    local function dismiss()
        if alert_now then dismissed = alert_now.key end
        app.dirty = true
    end

    function T.build(screen)
        layer = lvgl.object(screen, { x = 0, y = 0, w = 480, h = 480, radius = 0, bg_color = "#07090b",
            border_width = 0, pad = 0 })
        layer:clear_flag("SCROLLABLE")
        box(layer, 0, 0, 480, 480, "#07090b", { radius = 56, border = C.crit, border_w = 2 })
        box(layer, 40, 33, 9, 9, C.crit, { radius = 5 })
        state = text_at(layer, 56, 27, "SENTINEL IS SPEAKING", "lbl", C.crit_pale)
        arc(layer, 240, CY, 122, 0, 360, C.crit, 1, 40)
        arc(layer, 240, CY, 104, 0, 360, C.crit, 1, 80)
        arc(layer, 240, CY, 86, 0, 360, C.crit, 14, 30)
        arc(layer, 240, CY, 86, 0, 360, C.crit, 3)
        ticks(layer, 240, CY, 70, 48, 4)
        for i = 1, #WAVE do
            bars[i] = box(layer, 176 + (i - 1) * 8, CY - 2, 4, 4, i == 8 and C.crit_text or C.accent_text, { radius = 2 })
        end
        title = text_mid(layer, 276, "", "lbl", C.crit_pale)
        subject = text_mid(layer, 296, "", "n", C.crit)
        caption = text_mid(layer, 326, "", "sm", C.muted)
        open = W.hotspot(layer, 40, 272, 400, 50, function()
            local id = alert_now and alert_now.incident
            dismiss()
            if id then app.set_view("incident", { id = id }) end
        end)
        hold = hold_button("HOLD TO ACKNOWLEDGE", "crit", function()
            local id = alert_now and alert_now.incident
            if id then
                app.queue_action(system.millis(), { kind = "action", method = "POST", body = "{}",
                    path = INCIDENTS_PATH .. "/" .. id .. "/ack", store = INCIDENTS_PATH .. "/" .. id,
                    label = "Acknowledge", busy = "Acknowledging...", done = "Acknowledged" })
            end
            dismiss()
        end, layer, { x = 56, y = 384, w = 268, h = 54 })
        later = W.button(layer, "LATER", { x = 334, y = 384, w = 90, h = 54 }, function() dismiss() end)
        layer:add_flag("HIDDEN")
    end

    -- Every frame: show or hide, and keep the waveform moving while the board speaks.
    function T.update(now_ms)
        if not layer then return end
        local alert = app.voice.alert(now_ms)
        local show = alert ~= nil and alert.key ~= dismissed
        upd(layer, { hidden = not show })
        if not show then
            alert_now = nil
            return
        end
        alert_now = alert
        upd(state, { text = alert.speaking and "SENTINEL IS SPEAKING" or "SENTINEL SAID" })
        -- Sentinel's screen line: "CRITICAL x", "CRITICAL x (escalated)", "CRITICAL x (again)" or
        -- "REMINDER x - still CRITICAL"; the kind becomes the heading and x the subject.
        local text = tostring(alert.text or "")
        local kind, rest = text:match("^(%u+)%s+(.+)$")
        local suffix = text:match("%((%a+)%)$")
        local heading = kind == "REMINDER" and "REMINDER - STILL CRITICAL" or suffix == "escalated"
            and "ESCALATED TO CRITICAL" or suffix == "again" and "CRITICAL AGAIN" or "CRITICAL ALERT"
        local subject_text = (rest or text):gsub("%s+%-%s+still%s+%u+$", ""):gsub("%s+%(%a+%)$", "")
        upd(title, { text = heading })
        upd(subject, { text = fit(subject_text:upper(), 420, "n") })
        upd(caption, { text = alert.said and (wrapped(alert.said, 400, "sm", 2)) or "" })
        local can_ack = alert.incident ~= nil and app.is_live(now_ms)
        upd(hold, { hidden = not can_ack })
        upd(later, { text = can_ack and "LATER" or "CLOSE" })
        upd(open, { hidden = alert.incident == nil })
        local phase = math.floor(now_ms / 120)
        for i, b in ipairs(bars) do
            local h = alert.speaking and WAVE[(i + phase) % #WAVE + 1] or 4
            if heights[i] ~= h then
                heights[i] = h
                upd(b, { w = 4, h = h })
                b:set_pos(176 + (i - 1) * 8, CY - math.floor(h / 2))
            end
        end
    end

    return T
end
