-- Sentinel voice job: plays one batch of spoken alerts on the board's speaker (ADR-0021).
-- Started by sentinel_voice.lua as async job "sentinel_voice", so the screen never waits for the speaker.
-- A chime first (output:play_tone: no network needed, so it sounds even without a clip), a short buzz for critical
-- alerts, then each clip streamed from the Sentinel core: MP3, because the board's player has no WAV/PCM decoder
-- (speaker test, 2026-11-24). The player is polled, not waited on, so stopping the job ends the sound at once.
-- The outcome is written atomically to a file that the app reads and confirms to Sentinel. Nothing is printed: job
-- logs must not carry what was said. The device token is not needed here: clip names are their own credential.
local audio = require("audio")
local capability = require("capability")
local delay = require("delay")
local json = require("json")
local storage = require("storage")

local a = type(args) == "table" and args or {}

-- { frequency in Hz, duration in ms }: integers, as play_tone requires.
local CHIMES = {
    critical = { { 988, 150 }, { 1319, 150 }, { 988, 150 }, { 1319, 150 }, { 988, 150 }, { 1319, 260 } },
    warning = { { 880, 220 }, { 660, 300 } },
    resolved = { { 784, 160 }, { 1047, 280 } },
    test = { { 523, 150 }, { 659, 150 }, { 784, 260 } },
}
local GAP_MS = 60
local CLIP_MAX_POLLS = 600 -- 100 ms each: one clip plays for at most a minute

local function finish(result)
    if type(a.out) ~= "string" or a.out == "" then return end
    local tmp = a.out .. ".tmp"
    storage.write_file(tmp, json.encode(result))
    if storage.exists(a.out) then pcall(storage.remove, a.out) end
    storage.rename(tmp, a.out)
end

local function chime(output, name)
    for _, tone in ipairs(CHIMES[name] or CHIMES.warning) do
        output:play_tone(tone[1], tone[2])
        delay.delay_ms(tone[2] + GAP_MS)
    end
end

-- Play one clip to its end. Returns nil when it played, or what went wrong.
local function play_clip(player, url)
    local ok, err = player:play(url)
    if not ok then return "the clip could not start: " .. tostring(err):sub(1, 60) end
    local started, state = false, nil
    for _ = 1, CLIP_MAX_POLLS do
        delay.delay_ms(100)
        state = (player:poll() or {}).state
        if state == "playing" then started = true end
        if state == "finished" or state == "error" or state == "stopped" or (started and state == "idle") then break end
    end
    if state == "error" then return "the clip could not be played" end
    return nil
end

local function run()
    local server = a.server
    if type(server) ~= "string" or not server:match("^https?://[%w%.%-:%[%]]+$") then
        return finish({ ok = false, played = 0, error = "no valid server address" })
    end
    local clips = {}
    for _, path in ipairs(type(a.clips) == "table" and a.clips or {}) do
        if type(path) == "string" and path:match("^/api/v1/device/voice/clips/[%w_%-]+%.mp3$") then
            clips[#clips + 1] = server .. path
        end
    end
    local output, err = audio.open_output()
    if not output then
        return finish({ ok = false, played = 0, error = "speaker busy or unavailable: " .. tostring(err):sub(1, 50) })
    end
    local played, problem, player = 0, nil, nil
    local ok, run_err = pcall(function()
        output:set_volume(math.floor(tonumber(a.volume) or 100))
        if a.buzz then
            pcall(capability.call, "system_control", { operation = "vibrate", duration_ms = 250 })
        end
        chime(output, a.chime)
        if #clips == 0 then return end
        delay.delay_ms(200)
        local perr
        player, perr = audio.player({ output = output })
        if not player then
            problem = "no audio player: " .. tostring(perr):sub(1, 50)
            return
        end
        for i, url in ipairs(clips) do
            if i > 1 then delay.delay_ms(400) end
            problem = play_clip(player, url) or problem
            played = played + 1
        end
    end)
    if player then pcall(function() player:close() end) end -- a player closes before its output
    pcall(function() output:close() end)
    if not ok then problem = "voice job error: " .. tostring(run_err):sub(1, 80) end
    finish({ ok = problem == nil, played = played, error = problem })
end

local ok, err = pcall(run)
if not ok then pcall(finish, { ok = false, played = 0, error = "voice job error: " .. tostring(err):sub(1, 80) }) end
