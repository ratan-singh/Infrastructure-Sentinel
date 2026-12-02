-- Sentinel board console: spoken alerts (ADR-0021).
-- After each summary the app asks Sentinel what to say (GET /api/v1/device/voice), plays it with the voice job
-- (scripts/voice.lua, async job "sentinel_voice") and confirms what was played (POST .../voice/played). Sentinel
-- decides what is announced and when (severity, quiet hours, reminders, relevance); the board only says it. Voice can
-- be turned off and its volume set on the More tab; both are kept in this app's cache folder.
local storage, json, thread = require("storage"), require("json"), require("thread")

return function(app, B, paths)
    local VOICE_PATH = B.VOICE_PATH
    local JOB = "sentinel_voice"
    local JOB_TIMEOUT_MS = 200000
    local RESULT = paths.cache .. "/voice_result.json"
    local SETTINGS = paths.cache .. "/voice.json"
    local VOLUMES = { 60, 80, 100 }
    local CHIME_RANK = { test = 1, resolved = 2, warning = 3, critical = 4 }
    local PLAYED_MAX = 64
    local LINGER_MS = 45000 -- the takeover stays this long after a critical alert was spoken

    local V = {}
    local settings = { on = true, volume = 100 }
    local playing -- the batch being spoken: { ids, again, started, text, said, incident, level, key }
    local report -- confirmation to send: { ids, ok, error }
    local test_wanted = false
    local next_ms = 0
    local played, played_order = {}, {} -- ids spoken on this board, so a repeat is confirmed, not replayed
    local last -- { text, said, incident, level, key, at_ms, ok, problem } of the last batch (More tab, takeover)
    local heard_ms -- when Sentinel last answered a voice request
    local problem -- why the last voice request failed

    local function load_settings()
        local ok, saved = pcall(function() return json.decode(storage.read_file(SETTINGS)) end)
        if ok and type(saved) == "table" then
            if type(saved.on) == "boolean" then settings.on = saved.on end
            local v = B.clamp_int(saved.volume, 60, 100, 100)
            for _, allowed in ipairs(VOLUMES) do
                if v == allowed then settings.volume = v end
            end
        end
    end

    local function save_settings()
        pcall(function()
            local tmp = SETTINGS .. ".tmp"
            storage.write_file(tmp, json.encode({ on = settings.on, volume = settings.volume }))
            if storage.exists(SETTINGS) then storage.remove(SETTINGS) end
            storage.rename(tmp, SETTINGS)
        end)
    end

    local function job_active()
        local ok, info = thread.get(JOB)
        local state = ok and type(info) == "string" and info:match("\nstatus=(%w+)")
        return state == "running" or state == "queued"
    end

    local function remember(id)
        if played[id] then return end
        played[id] = true
        played_order[#played_order + 1] = id
        if #played_order > PLAYED_MAX then played[table.remove(played_order, 1)] = nil end
    end

    local function merge(a, b)
        local out = {}
        for _, id in ipairs(a) do out[#out + 1] = id end
        for _, id in ipairs(b) do out[#out + 1] = id end
        return out
    end

    local function level_of(severity, chime)
        if chime == "resolved" or chime == "test" then return "ok" end
        return severity == "CRITICAL" and "crit" or "warn"
    end

    -- Requests ------------------------------------------------------------------------------------------------------

    -- Sent before anything else: a confirmation, then a test someone asked for.
    function V.urgent()
        if report then
            local r = report
            report = nil
            local body = json.encode({ ids = r.ids, ok = r.ok, error = r.error })
            return { kind = "voice_report", path = VOICE_PATH .. "/played", method = "POST", body = body }
        end
        if test_wanted then
            test_wanted = false
            return { kind = "voice_test", path = VOICE_PATH .. "/test", method = "POST" }
        end
        return nil
    end

    -- The voice request, when it is due: voice on, nothing playing, and Sentinel answering.
    function V.poll(now_ms)
        if not settings.on or playing or now_ms < next_ms then return nil end
        next_ms = now_ms + app.poll_ms -- also when it fails: asked again on the next poll
        return { kind = "voice", path = VOICE_PATH }
    end

    local function start(now_ms, batch)
        if storage.exists(RESULT) then pcall(storage.remove, RESULT) end
        local ok, err = thread.start(paths.scripts .. "/voice.lua", {
            server = app.cfg.server, clips = batch.clips, chime = batch.chime, volume = settings.volume,
            buzz = batch.chime == "critical", out = RESULT,
        }, { name = JOB, exclusive = JOB, replace = true, timeout_ms = JOB_TIMEOUT_MS })
        if not ok then
            report = { ids = merge(batch.ids, batch.again), ok = false,
                error = "voice job did not start: " .. tostring(err):sub(1, 60) }
            return
        end
        playing = { ids = batch.ids, again = batch.again, started = now_ms, text = batch.text, said = batch.said,
            incident = batch.incident, key = batch.key, level = batch.level }
        app.set_notice("Saying: " .. batch.text, B.LEVEL_COLOR[batch.level], now_ms)
    end

    local function finish_voice(now_ms, res)
        if not (res and res.ok) then
            problem = res and res.problem or "No answer"
            return
        end
        local ok, data = pcall(json.decode, res.body)
        if not ok or type(data) ~= "table" or type(data.items) ~= "table" then
            problem = "Unreadable answer from Sentinel"
            return
        end
        problem, heard_ms = nil, now_ms
        local retry = B.clamp_int(data.retry_in_s, 0, 60, 0)
        if retry > 0 then next_ms = now_ms + retry * 1000 end
        local batch = { ids = {}, again = {}, clips = {}, chime = nil, text = nil, said = nil, incident = nil,
            level = "warn" }
        for _, it in ipairs(data.items) do
            local id = type(it) == "table" and B.clamp_int(it.id, 1, 2147483647, nil)
            if id and played[id] then
                batch.again[#batch.again + 1] = id -- spoken already; its confirmation was lost
            elseif id then
                batch.ids[#batch.ids + 1] = id
                local clip = type(it.clip) == "string" and it.clip:match("^/api/v1/device/voice/clips/[%w_%-]+%.mp3$")
                if clip then batch.clips[#batch.clips + 1] = clip end
                local chime = CHIME_RANK[it.chime] and it.chime or "warning"
                if not batch.chime or CHIME_RANK[chime] > CHIME_RANK[batch.chime] then
                    batch.chime = chime
                    batch.text = B.clean_text(it.text, 80)
                    batch.said = type(it.said) == "string" and B.clean_text(it.said, 200) or nil
                    batch.incident = B.safe_id(it.incident)
                    batch.level = level_of(it.severity, chime)
                end
            end
        end
        if #batch.ids == 0 then
            if #batch.again > 0 then report = { ids = batch.again, ok = true } end
            return
        end
        if #batch.ids > 1 then batch.text = batch.text .. " (+" .. (#batch.ids - 1) .. " more)" end
        batch.key = table.concat(batch.ids, ",")
        start(now_ms, batch)
    end

    function V.finish(now_ms, req, res)
        if req.kind == "voice" then return finish_voice(now_ms, res) end
        if req.kind == "voice_test" then
            if res and res.ok then
                app.set_notice("Test queued - listen", B.C.ok, now_ms)
                next_ms = now_ms -- ask for it at once
            elseif res and res.status == 409 then
                app.set_notice("Voice alerts are off on Sentinel (dashboard: Notifications)", B.C.warn, now_ms)
            else
                app.set_notice("Test failed: " .. tostring(res and res.problem), B.C.crit, now_ms)
            end
        end
        -- A lost confirmation needs nothing here: Sentinel offers the item again and it is confirmed, not replayed.
    end

    -- Every loop: has the voice job finished? Then confirm what it played.
    function V.check(now_ms)
        if not playing then return end
        local outcome
        if storage.exists(RESULT) then
            local ok, result = pcall(function() return json.decode(storage.read_file(RESULT)) end)
            pcall(storage.remove, RESULT)
            outcome = ok and type(result) == "table" and result or { ok = false, error = "unreadable voice result" }
        elseif job_active() and now_ms - playing.started < JOB_TIMEOUT_MS then
            return
        else
            outcome = { ok = false, error = "the voice job ended without a result" }
        end
        local good = outcome.ok == true
        local why = not good and B.clean_text(outcome.error or "unknown problem", 100) or nil
        if good then
            for _, id in ipairs(playing.ids) do remember(id) end
        end
        report = { ids = merge(playing.ids, playing.again), ok = good, error = why }
        last = { text = playing.text, said = playing.said, incident = playing.incident, key = playing.key,
            at_ms = now_ms, ok = good, problem = why, level = playing.level }
        playing = nil
        next_ms = now_ms -- there may be more to say
        app.dirty = true
    end

    -- Controls (More tab) -------------------------------------------------------------------------------------------

    function V.toggle(now_ms)
        settings.on = not settings.on
        save_settings()
        if not settings.on and playing then
            pcall(thread.stop, JOB, 200)
            report = { ids = merge(playing.ids, playing.again), ok = false, error = "voice turned off on the board" }
            playing = nil
        end
        next_ms = now_ms
        app.set_notice(settings.on and "Voice alerts on" or "Voice alerts off", B.C.muted, now_ms)
    end

    function V.set_volume(volume, now_ms)
        for _, allowed in ipairs(VOLUMES) do
            if allowed == volume then
                settings.volume = volume
                save_settings()
                app.set_notice("Voice volume " .. volume .. "%", B.C.muted, now_ms)
            end
        end
    end

    function V.test(now_ms)
        if not settings.on then
            return app.set_notice("Turn voice alerts on first", B.C.warn, now_ms)
        end
        test_wanted = true
        app.set_notice("Asking Sentinel for a test...", B.C.muted, now_ms)
    end

    function V.info(now_ms)
        local listening = settings.on and heard_ms ~= nil and now_ms - heard_ms <= 2 * app.stale_ms
        return { on = settings.on, volume = settings.volume, speaking = playing ~= nil, listening = listening,
            problem = settings.on and problem or nil, last = last }
    end

    -- The critical alert being spoken, or spoken in the last LINGER_MS (console v3: the takeover screen).
    function V.alert(now_ms)
        if playing and playing.level == "crit" then
            return { key = playing.key, text = playing.text, said = playing.said, incident = playing.incident,
                speaking = true }
        end
        if last and last.level == "crit" and last.ok and now_ms - last.at_ms < LINGER_MS then
            return { key = last.key, text = last.text, said = last.said, incident = last.incident, speaking = false }
        end
        return nil
    end

    function V.stop()
        if playing or job_active() then pcall(thread.stop, JOB, 200) end
    end

    load_settings()
    return V
end
