-- Sentinel network job: one request to the Sentinel core (GET, or a POST for an acknowledgement or a re-check); the
-- result is written atomically to a file.
-- Started by main.lua as async job "sentinel_net", so the UI loop never blocks on the network.
-- A common board-app worker pattern, kept here because board apps may not use each other's files.
-- The device token is read from this app's own config.json; it is never passed in job arguments or printed.
local capability = require("capability")
local json = require("json")
local storage = require("storage")

local a = type(args) == "table" and args or {}

-- Write to a temporary file, then rename, so main.lua never reads a half-written result.
local function finish(result)
    if type(a.out) ~= "string" or a.out == "" then return end
    local tmp = a.out .. ".tmp"
    storage.write_file(tmp, json.encode(result))
    if storage.exists(a.out) then pcall(storage.remove, a.out) end
    storage.rename(tmp, a.out)
end

local function fail(message, status)
    finish({ ok = false, status = status or 0, error = message })
end

local function run()
    if type(a.path) ~= "string" or not a.path:match("^/api/v1/device/[%w_/%-%.]+$") or a.path:find("..", 1, true) then
        return fail("bad request path")
    end
    local method = a.method or "GET"
    if method ~= "GET" and method ~= "POST" then return fail("bad request method") end
    local body = a.body
    if body ~= nil and (type(body) ~= "string" or #body > 1024 or method ~= "POST") then
        return fail("bad request body")
    end
    local ok_cfg, cfg = pcall(function() return json.decode(storage.read_file(a.config)) end)
    if not ok_cfg or type(cfg) ~= "table" or type(cfg.server) ~= "string" or type(cfg.token) ~= "string" then
        return fail("config.json unreadable")
    end
    local headers = { Authorization = "Bearer " .. cfg.token, Accept = "application/json" }
    if body then headers["Content-Type"] = "application/json" end
    local ok, out, err = capability.call("http_request", {
        url = cfg.server .. a.path,
        method = method,
        timeout_ms = math.floor(tonumber(a.timeout_ms) or 10000),
        max_body_bytes = 16384,
        headers = headers,
        body = body,
    })
    if not ok then return fail(tostring(err or out or "http_request failed")) end
    local first = out:match("^[^\n]*") or ""
    local status = tonumber(first:match("^HTTP (%d+)")) or 0
    local body = out:match("^[^\n]*\n(.*)$") or ""
    if first:find("truncated", 1, true) then return fail("reply too large", status) end
    if status >= 200 and status < 300 then
        finish({ ok = true, status = status, body = body })
    else
        fail("HTTP " .. status, status)
    end
end

local ok, err = pcall(run)
if not ok then pcall(fail, "network job error: " .. tostring(err):sub(1, 120)) end
