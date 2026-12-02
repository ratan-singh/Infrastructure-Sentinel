"""The board console running for real: main.lua and net.lua under Lua 5.4 (lupa), with the board's modules mocked
and HTTP answered by the real API on a temporary database (S6, ADR-0014).

The board's LVGL, storage, thread, delay, system, capability and audio modules are replaced by small fakes;
everything else is the app's own code. The fake speaker (ADR-0021) records tones, volumes and streamed clips, fetching
each clip from the real API as the board's player would. The script runs in a coroutine: every `delay.delay_ms` yields
to the test, which advances the board's clock, taps buttons (through the handlers the app registered) and inspects
what is drawn.

Needs `lupa` (not a project dependency; scripts/check.sh runs this file with `uv run --with lupa`). Skipped without.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

lupa = pytest.importorskip("lupa.lua54")

from infra_sentinel.app import create_app  # noqa: E402
from infra_sentinel.checks import CheckOutcome, normalize_params  # noqa: E402
from infra_sentinel.clock import FixedClock  # noqa: E402
from infra_sentinel.config import Settings  # noqa: E402
from infra_sentinel.db.connection import Database  # noqa: E402
from infra_sentinel.db.repositories.checks import CheckRepository  # noqa: E402
from infra_sentinel.db.repositories.hosts import HostRepository  # noqa: E402
from infra_sentinel.db.repositories.incidents import IncidentRepository  # noqa: E402
from infra_sentinel.db.repositories.notifications import NotificationRepository  # noqa: E402
from infra_sentinel.db.repositories.readiness import ReadinessRepository  # noqa: E402
from infra_sentinel.db.repositories.tokens import TokenRepository  # noqa: E402
from infra_sentinel.domain.incidents import IncidentPolicy  # noqa: E402
from infra_sentinel.domain.states import CheckState, Severity  # noqa: E402
from infra_sentinel.incidents import evaluate_incidents  # noqa: E402
from infra_sentinel.notifier import Notifier, NotifyPolicy  # noqa: E402
from infra_sentinel.readiness import parse_profile, run_profile  # noqa: E402
from infra_sentinel.security.tokens import Scope  # noqa: E402

APP = Path(__file__).resolve().parents[2] / "device" / "app" / "scripts"
APP_DIR = "/nand/apps/sentinel"
MUTED = "#9e9e9e"

FAKES = r"""
local sim = { now = 0, files = {}, dirs = {}, requests = {}, thread_args = {}, deinited = false, stopped = false,
    audio = { tones = {}, played = {}, volumes = {}, buzz = 0, open = false, busy = false } }
local Obj = {}
Obj.__index = Obj
-- Like the firmware (found on the board, 2026-11-25): a widget size must be positive.
local function check_size(w, h)
    if sim.fail_size_once and (w ~= nil or h ~= nil) then  -- a test can make the next sized call fail
        sim.fail_size_once = false
        error("bad argument #1 to 'set_size' (width and height must be positive)", 3)
    end
    if (w ~= nil and w <= 0) or (h ~= nil and h <= 0) then
        error("bad argument #1 to 'set_size' (width and height must be positive)", 3)
    end
end
local function new(kind, parent, opts)
    check_size(opts and opts.w, opts and opts.h)
    local o = setmetatable({ kind = kind, parent = parent, opts = opts or {}, children = {}, handlers = {},
        text = (opts and opts.text) or "", style = {}, alive = true, flags = {} }, Obj)
    for _, k in ipairs({ "text_color", "bg_color", "border_color" }) do
        if opts and opts[k] then o.style[k] = opts[k] end
    end
    if parent then parent.children[#parent.children + 1] = o end
    return o
end
function Obj:set_text(t) self.text = t end
function Obj:set_style(s) for k, v in pairs(s) do self.style[k] = v end end
function Obj:clear_flag(f) self.flags[f] = false; return true end
function Obj:add_flag(f) self.flags[f] = true; return true end
function Obj:set_pos(x, y) self.opts.x, self.opts.y = x, y; return true end
function Obj:align(name, x, y) self.align_to = { name = name, x = x or 0, y = y or 0 }; return true end
function Obj:on(ev, cb) self.handlers[ev] = cb; return 1 end
function Obj:load() sim.screen = self end
function Obj:set_flex(f) self.flex = f; return true end
function Obj:set_scroll() return true end
function Obj:set_size(w, h) check_size(w, h); self.size = { w = w, h = h }; return true end
function Obj:set_points(p) self.points = p; return true end
function Obj:clean()
    local function kill(o) o.alive = false; for _, c in ipairs(o.children) do kill(c) end end
    for _, c in ipairs(self.children) do kill(c) end
    self.children = {}
end
local lvgl = {
    init = function() end, set_default_font = function() end, deinit = function() sim.deinited = true end,
    -- lvgl.font_load([path][, opts]): a face from a file the board has, or the board's own font.
    font_load = function(a, b)
        local o = type(a) == "table" and a or b or {}
        if type(a) == "string" and sim.files[a] == nil then error("font file not found: " .. a) end
        return { size = o.size, family = type(a) == "string" and a:match("([%w%-]+)%.ttf$") or nil }
    end,
    create_screen = function() return new("screen", nil, {}) end,
    label = function(p, o) return new("label", p, o) end,
    button = function(p, o) return new("button", p, o) end,
    object = function(p, o) return new("object", p, o) end,
    process_events = function() if sim.pending then local f = sim.pending; sim.pending = nil; f() end; return 0 end,
}
-- The line widget is optional on the board (the app calls it inside pcall); a test can take it away.
function sim.with_lines(on)
    lvgl.line = on and function(p, o) local l = new("line", p, o); l.points = o.points; return l end or nil
end
sim.with_lines(true)
local storage = {
    join_path = function(...) return table.concat({ ... }, "/") end,
    get_root_dir = function() return "/nand" end,
    exists = function(p) return sim.files[p] ~= nil or sim.dirs[p] == true end,
    mkdir = function(p) sim.dirs[p] = true; return true end,
    read_file = function(p) return sim.files[p] end,
    write_file = function(p, d) sim.files[p] = d; return true end,
    remove = function(p) sim.files[p] = nil; return true end,
    rename = function(a, b) sim.files[b] = sim.files[a]; sim.files[a] = nil; return true end,
}
local system = { millis = function() return sim.now end }
local delay = { delay_ms = function(ms) sim.now = sim.now + ms; coroutine.yield(ms) end }
local capability = { call = function(name, req)
    if name == "system_control" then -- the vibration motor
        assert(req.operation == "vibrate" and math.type(req.duration_ms) == "integer", "bad system_control request")
        sim.audio.buzz = sim.audio.buzz + 1
        return true, "ok"
    end
    return sim.http(name, req)
end }
-- The speaker, with the firmware's rules: one output at a time, integer volume and tone arguments, and a player
-- closes before its output ("audio device: busy" otherwise).
local audio = {
    open_output = function()
        if sim.audio.busy or sim.audio.open then return nil, "audio device: busy" end
        sim.audio.open = true
        local out = { players = 0 }
        function out:set_volume(v)
            assert(math.type(v) == "integer" and v >= 0 and v <= 100, "volume must be an integer from 0 to 100")
            sim.audio.volumes[#sim.audio.volumes + 1] = v
            return true
        end
        function out:play_tone(f, ms)
            assert(math.type(f) == "integer" and f > 0 and f < 8000, "tone frequency must be a positive integer")
            assert(math.type(ms) == "integer" and ms > 0, "tone duration must be a positive integer")
            sim.audio.tones[#sim.audio.tones + 1] = f
            return true
        end
        function out:close()
            if self.players > 0 then return nil, "audio device: busy" end
            sim.audio.open = false
            return true
        end
        return out
    end,
    player = function(opts)
        local out = assert(opts.output, "player needs an output")
        out.players = out.players + 1
        local p = { state = "idle", polls = 0 }
        function p:play(url)
            sim.audio.played[#sim.audio.played + 1] = url
            self.state, self.polls = sim.fetch(url) and "playing" or "error", 0
            return true
        end
        function p:poll()
            self.polls = self.polls + 1
            if self.state == "playing" and self.polls > 20 then self.state = "finished" end -- about 2 s of speech
            return { state = self.state }
        end
        function p:close() out.players = out.players - 1; return true end
        return p
    end,
}
local modules = { lvgl = lvgl, storage = storage, system = system, delay = delay, capability = capability,
    audio = audio }
local loaded = {}
local fake_require
-- Globals as the board gives them, but strict: reading or assigning an undefined global is an error (it would be a nil
-- on the board, failing later and further away).
function sim.env(extra)
    local env = { require = fake_require }
    for k, v in pairs(extra or {}) do env[k] = v end
    return setmetatable(env, {
        __index = function(_, k)
            local v = _G[k]
            if v == nil then error("undefined global: " .. tostring(k), 2) end
            return v
        end,
        __newindex = function(_, k) error("assignment to undefined global: " .. tostring(k), 2) end,
    })
end
-- Board modules, then the app's own modules beside main.lua (the runtime puts the script's folder on package.path).
fake_require = function(name)
    if modules[name] then return modules[name] end
    if loaded[name] ~= nil then return loaded[name] end
    local path = "/nand/apps/sentinel/scripts/" .. name .. ".lua"
    if sim.sources[path] then
        local value = assert(load(sim.sources[path], "@" .. path, "t", sim.env()))()
        loaded[name] = value == nil and true or value
        return loaded[name]
    end
    return require(name)
end
local thread = {
    start = function(path, args, opts)
        sim.thread_args[#sim.thread_args + 1] = args
        local chunk = assert(load(sim.sources[path], "@" .. path, "t", sim.env({ args = args })))
        chunk()
        return true
    end,
    get = function(name) return true, "job " .. name .. "\nstatus=done" end,
    stop = function() sim.stopped = true; return true end,
}
modules.thread = thread
function sim.start(main_source)
    local chunk = assert(load(main_source, "@/nand/apps/sentinel/scripts/main.lua", "t", sim.env()))
    sim.co = coroutine.create(chunk)
end
function sim.resume()
    local ok, err = coroutine.resume(sim.co)
    return ok, err, coroutine.status(sim.co)
end
-- Tap a widget: queued, and run by the app's own event loop (lvgl.process_events), like LVGL would.
function sim.tap(obj, ev) sim.pending = function() obj.handlers[ev]() end end
-- What is on screen: hidden widgets (and what they hold) are skipped, as the board does not draw them.
function sim.walk(fn)
    local function go(o)
        if o.alive and not o.flags.HIDDEN then fn(o); for _, c in ipairs(o.children) do go(c) end end
    end
    go(sim.screen)
end
return { sim = sim, modules = modules }
"""


class Board:
    """The fake board around the real app."""

    def __init__(self, client: TestClient, token: str) -> None:
        self.lua = lupa.LuaRuntime(unpack_returned_tuples=True)
        handle = self.lua.execute(FAKES)
        self.sim, self.modules = handle["sim"], handle["modules"]
        self.client, self.offline, self.requests = client, False, []
        self.modules["json"] = self.lua.table_from({"decode": self._decode, "encode": self._encode})
        self.sim["http"] = self._http
        self.sim["fetch"] = self._fetch
        # Every script of the package, as the board has it (main.lua requires the modules beside it).
        self.sim["sources"] = self.lua.table_from(
            {f"{APP_DIR}/scripts/{f.name}": f.read_text() for f in APP.glob("*.lua") if f.name != "main.lua"}
        )
        config = json.dumps({"server": "http://sentinel.test:8710", "token": token})
        self.sim["files"][f"{APP_DIR}/config.json"] = config
        for font in (APP.parent / "fonts").glob("*.ttf"):  # console v3: the package's faces, as the board has them
            self.sim["files"][f"{APP_DIR}/fonts/{font.name}"] = "ttf"
        self.sim["start"]((APP / "main.lua").read_text())
        self.done, self.error = False, None

    # json, as the board provides it
    def _to_lua(self, value: Any) -> Any:
        if isinstance(value, dict):
            return self.lua.table_from({k: self._to_lua(v) for k, v in value.items() if v is not None})
        if isinstance(value, list):
            return self.lua.table_from([self._to_lua(v) for v in value])
        return value

    def _to_py(self, value: Any) -> Any:
        if lupa.lua_type(value) != "table":
            return value
        keys = list(value.keys())
        if keys and all(isinstance(k, int) for k in keys):
            return [self._to_py(value[i]) for i in range(1, len(keys) + 1)]
        return {k: self._to_py(value[k]) for k in keys}

    def _decode(self, text: Any) -> Any:
        if text is None:
            raise ValueError("nothing to decode")
        return self._to_lua(json.loads(text))

    def _encode(self, table: Any) -> str:
        return json.dumps(self._to_py(table))

    def _http(self, name: str, req: Any) -> tuple[Any, ...]:
        assert name == "http_request"
        url, method = req["url"], req["method"]
        headers = dict(self._to_py(req["headers"]))
        body = req["body"]
        self.requests.append((method, url, body))
        if self.offline:
            return False, None, "connection refused"
        path = url.removeprefix("http://sentinel.test:8710")
        response = self.client.request(method, path, headers=headers, content=body)
        assert len(response.content) <= 16384, f"{path} answered {len(response.content)} bytes"
        return True, f"HTTP {response.status_code}\n{response.text}"

    def _fetch(self, url: str) -> bool:
        """The board's audio player streaming a clip: no Authorization header, as on the board."""
        response = self.client.get(url.removeprefix("http://sentinel.test:8710"))
        self.requests.append(("PLAY", url, None))
        return response.status_code == 200 and response.headers["content-type"] == "audio/mpeg"

    # driving
    def run(self, ms: int) -> None:
        """Let the app run for `ms` milliseconds of board time."""
        end = self.sim["now"] + ms
        while not self.done and self.sim["now"] < end:
            ok, err, status = self.sim["resume"]()
            if not ok:
                self.done, self.error = True, err
                raise AssertionError(f"the app crashed: {err}")
            if status == "dead":
                self.done = True

    def widgets(self, kind: str | None = None) -> list[Any]:
        found: list[Any] = []
        self.sim["walk"](lambda o: found.append(o) if kind is None or o["kind"] == kind else None)
        return found

    def texts(self) -> list[str]:
        return [str(o["text"]) for o in self.widgets() if o["text"]]

    def screen_text(self) -> str:
        return "\n".join(self.texts())

    def find(self, pattern: str, kind: str = "button") -> Any:
        for o in self.widgets(kind):
            if re.search(pattern, str(o["text"])):
                return o
        raise AssertionError(f"no {kind} matching {pattern!r} in:\n{self.screen_text()}")

    def tap(self, pattern: str, event: str = "clicked") -> None:
        widget = self.find(pattern)
        assert widget["handlers"][event] is not None, f"{pattern!r} does not react to {event}"
        self.sim["tap"](widget, event)
        self.run(300)

    def label_color(self, pattern: str) -> str:
        return str(self.find(pattern, "label")["style"]["text_color"])

    def tap_text(self, pattern: str, event: str = "clicked") -> None:
        """Tap what shows `pattern`: the widget itself or the card around it that reacts to `event`."""
        node = None
        for o in self.widgets():
            if o["text"] and re.search(pattern, str(o["text"])):
                node = o
                break
        assert node is not None, f"nothing shows {pattern!r} in:\n{self.screen_text()}"
        while node is not None and node["handlers"][event] is None:
            node = node["parent"]
        assert node is not None, f"{pattern!r} is not inside anything that reacts to {event}"
        self.sim["tap"](node, event)
        self.run(300)

    def tab(self, name: str) -> None:
        """Console v3: the tabs are icon buttons with a label under the icon (the same word may also be on screen)."""
        for o in self.widgets("label"):
            parent = o["parent"]
            if str(o["text"]) == name.upper() and parent["kind"] == "button" and parent["handlers"]["clicked"]:
                self.sim["tap"](parent, "clicked")
                self.run(300)
                return
        raise AssertionError(f"no tab {name!r} in:\n{self.screen_text()}")

    def line_colors(self) -> list[str]:
        """The colour of every line drawn on screen (rings, gauges, icons): its style, else its creation colour."""
        return [str(o["style"]["line_color"] or o["opts"]["line_color"]) for o in self.widgets("line")]

    def wait_for(self, pattern: str, ms: int = 5000) -> None:
        for _ in range(ms // 100):
            if re.search(pattern, self.screen_text(), re.M):
                return
            self.run(100)
        raise AssertionError(f"{pattern!r} never appeared in:\n{self.screen_text()}")

    def dump(self) -> dict[str, Any]:
        """The live widget tree with what a renderer needs (position, size, colours, text, font), for previews."""

        def node(o: Any) -> dict[str, Any]:
            opts = self._to_py(o["opts"]) or {}
            font = opts.pop("font", None)
            out = {
                "kind": o["kind"],
                "opts": {k: v for k, v in opts.items() if not isinstance(v, (dict, list)) or k == "points"},
                "font": font["size"] if isinstance(font, dict) else None,
                "family": font.get("family") if isinstance(font, dict) else None,
                "text": str(o["text"] or ""),
                "style": self._to_py(o["style"]) or {},
                "size": self._to_py(o["size"]) if o["size"] is not None else None,
                "align": self._to_py(o["align_to"]) if o["align_to"] is not None else None,
                "flex": o["flex"] is not None,
                "points": self._to_py(o["points"]) if o["points"] is not None else None,
                "children": [node(c) for c in self._children(o)],
            }
            return out

        return node(self.sim["screen"])

    def _children(self, o: Any) -> list[Any]:
        kids = o["children"]
        return [kids[i] for i in range(1, len(kids) + 1) if kids[i]["alive"] and not kids[i]["flags"]["HIDDEN"]]

    def preview(self, name: str) -> None:
        """With BOARD_PREVIEW_DIR=<dir>, save this screen as an HTML preview (tests/board_preview.py)."""
        folder = os.environ.get("BOARD_PREVIEW_DIR")
        if not folder:
            return
        from board_preview import write_preview

        write_preview(Path(folder), name, self.dump())


@pytest.fixture
def lab(settings: Settings, db: Database, clock: FixedClock) -> Iterator[tuple[TestClient, str, dict[str, str]]]:
    """A lab with a host, a healthy and a failing service, an open critical incident and a readiness profile."""
    ids: dict[str, str] = {}
    with db.connect() as conn:
        _, token = TokenRepository(conn, clock).create("board", Scope.DEVICE, "test")
        host, _ = HostRepository(conn, clock).create("lab-pi-1", "Test harness", "test")
        checks = CheckRepository(conn, clock)
        for name, target in (("web", "http://127.0.0.1:1/"), ("dead", "http://127.0.0.1:9/")):
            c = checks.create(name=name, kind="http", target=target, params=normalize_params("http", {}),
                              interval_s=60, timeout_s=5, host_id=None, actor="test")  # fmt: skip
            ids[name] = c.id
        ids["host"] = host.id
    policy = IncidentPolicy(critical_after=dt.timedelta(0))
    for _ in range(2):
        with db.connect() as conn:
            checks = CheckRepository(conn, clock)
            checks.record(checks.get(ids["web"]), CheckOutcome(CheckState.PASS, "HTTP 200 in 3 ms", "HTTP 200", 3.0),  # type: ignore[arg-type]
                          clock.now())  # fmt: skip
            checks.record(checks.get(ids["dead"]), CheckOutcome(CheckState.FAIL, "no response", "HTTP 200"),  # type: ignore[arg-type]
                          clock.now())  # fmt: skip
        evaluate_incidents(db, clock, policy)
        clock.advance(dt.timedelta(seconds=10))
    profile = {"name": "bench", "title": "Bench run", "requirements": [
        {"name": "web-up", "check": "web", "remediation": "start the web service"},
        {"name": "pi", "host": "lab-pi-1", "mandatory": False, "max_disk_pct": 90}]}  # fmt: skip
    with db.connect() as conn:
        ReadinessRepository(conn, clock).save_profile(parse_profile(profile), "test")
    run_profile(db, clock, settings, "bench", "cli", "test")
    with TestClient(create_app(settings, clock=clock, run_scheduler=False)) as client:
        yield client, token, ids


def test_console_end_to_end(lab: tuple[TestClient, str, dict[str, str]], db: Database, clock: FixedClock) -> None:
    client, token, _ids = lab
    board = Board(client, token)
    board.run(500)

    # Home, the HUD (ADR-0022): a ring segment per host and per service, how many of the 3 systems are healthy, a chip
    # for the open critical incident, the worst system called out, voice, and hosts / services / readiness below.
    board.wait_for("1 CRITICAL - NOT ACK")
    board.wait_for("OF 3 HEALTHY")
    text = board.screen_text()
    assert "VOICE ALERTS" in text and board.find("^1$", "label")  # 1 of 3 systems healthy
    assert board.find("1 CRITICAL - NOT ACK", "label")["style"]["text_color"] == "#ff5a48"
    assert board.find("^DEAD$", "label")["style"]["text_color"] == "#ff8a7c"  # the callout: the worst system
    assert "no response" in text
    assert board.find("^0/1$", "label")["style"]["text_color"] == "#8193a0"  # the host never reported: grey
    assert board.find("^1/2$", "label")["style"]["text_color"] == "#ff8a7c"  # a service is down
    assert board.find("^LIVE$", "label")["style"]["text_color"] == "#8cc8dc"
    colors = board.line_colors()
    assert "#ff5a48" in colors and "#6f808c" in colors  # the dead service's segment red, the healthy one steel
    assert "CRITICAL, not acknowledged" not in text  # Home has no strip: its centre says it
    board.preview("home")

    # The screen is updated in place, not rebuilt: the same widgets stay while new data arrives.
    count = board.find("^1$", "label")
    requests = len(board.requests)
    board.run(20_000)
    assert len(board.requests) > requests and count["alive"]

    # Systems, worst first, under the strip; a service's page; back returns one level.
    board.tab("Systems")
    board.wait_for("dead")
    texts = board.texts()
    assert texts.index("dead") < texts.index("web")
    assert "! 1 CRITICAL, not acknowledged - tap" in texts
    assert board.find("CRITICAL, not acknowledged", "button")["style"]["bg_color"] == "#3a1410"
    board.preview("systems")
    board.tap_text("^dead$")
    board.wait_for("ANSWERED")
    assert "0% of the last 2 runs" in board.screen_text() and "no response" in board.screen_text()
    assert board.find("^DEAD$", "label")  # the title is the system's name
    board.preview("service")
    board.tap("^<$")
    board.wait_for("^web$")
    board.tap_text("^lab-pi-1$")
    board.wait_for("CPU")
    board.preview("host")
    board.tap("^<$")
    board.tap("^<$")
    board.wait_for("VOICE ALERTS")

    # The centre chip leads to the incidents; holding acknowledges (a plain tap does nothing).
    board.tap_text("1 CRITICAL - NOT ACK")
    board.wait_for("dead failing")
    board.preview("alerts")
    board.tap_text("dead failing")
    board.wait_for("HOLD TO ACKNOWLEDGE")
    board.preview("incident")
    hold = board.find("HOLD TO ACKNOWLEDGE")
    assert hold["handlers"]["clicked"] is None
    # While a finger is on the hold button the screen is not rebuilt under it, even when its shape changes.
    clock.advance(dt.timedelta(seconds=30))
    board.sim["tap"](hold, "pressed")
    board.run(2500)
    assert hold["alive"], "the hold button was rebuilt while pressed"
    board.sim["tap"](hold, "released")
    board.run(1000)
    posts_before = [r for r in board.requests if r[0] == "POST"]
    board.tap("HOLD TO ACKNOWLEDGE", "long_pressed")
    board.wait_for("Acknowledged")
    posts = [r for r in board.requests if r[0] == "POST"]
    assert len(posts) == len(posts_before) + 1 and posts[-1][1].endswith("/ack")
    with db.connect() as conn:
        [incident] = IncidentRepository(conn, clock).active()
    assert incident.acknowledged_by == "device:board" and incident.ack_note == "acknowledged on the board"
    board.wait_for("acknowledged by device:board")
    board.run(1000)
    assert "HOLD TO ACKNOWLEDGE" not in board.screen_text() and "ACKNOWLEDGED" in board.texts()
    assert "1 open incident - tap to see" in board.texts()  # the strip calms down: nothing waits on you

    # Readiness: segmented rings; a profile's breakdown, and holding re-checks (its checks run, then the verdict).
    board.tab("Ready")
    board.wait_for("Bench run")
    board.preview("readiness")
    board.tap_text("Bench run")
    board.wait_for("REQUIREMENTS")
    assert "fix: " in board.screen_text()  # the optional host requirement explains itself
    board.preview("profile")
    board.tap("HOLD TO RE-CHECK NOW", "long_pressed")
    board.wait_for("Re-checked", 8000)
    assert any(r[0] == "POST" and r[1].endswith("/readiness/bench/run") for r in board.requests)

    # More: the connection and server.
    board.tab("More")
    board.wait_for("sentinel.test:8710")
    assert board.find("^LIVE$", "label")
    board.preview("settings")

    # Sentinel stops answering: STALE after the stale window, the HUD grey and labelled, no actions offered.
    board.tab("Home")
    board.offline = True
    board.run(70_000)
    assert board.find("^STALE$", "label")
    assert board.find("^STALE 1 MIN$", "label")
    assert "OF 3 - LAST KNOWN" in board.screen_text()
    assert "#ff5a48" not in board.line_colors()  # nothing red while the data is not live
    board.preview("home-stale")
    board.tab("Ready")
    board.tap_text("Bench run")
    board.run(500)
    assert "HOLD TO RE-CHECK NOW" not in board.screen_text()
    assert "NOT LIVE" in board.screen_text()

    # Back from Home closes the app cleanly.
    board.offline = False
    for _ in range(3):
        board.tap("^<$")
        if board.done:
            break
    assert board.done and board.sim["deinited"] and board.sim["stopped"]

    # Never the token in a job's arguments; everything drawn is ASCII.
    assert all("token" not in dict(board._to_py(a)) for a in board.sim["thread_args"].values())
    assert all(t.isascii() for t in board.texts())


def test_host_page_tiles_history_and_without_the_line_widget(
    lab: tuple[TestClient, str, dict[str, str]], db: Database, clock: FixedClock, settings: Settings
) -> None:
    """A reporting host: tiles with values, bars and levels, the last hour, inventory; and the same page on firmware
    without the line widget (numbers only)."""
    client, token, ids = lab
    with db.connect() as conn:
        hosts = HostRepository(conn, clock)
        host = hosts.get(ids["host"])
    from infra_sentinel.db.repositories.hosts import ReportData, SampleData
    from infra_sentinel.monitor import evaluate_hosts, host_policy

    metrics = {"cpu_used_pct": 12.0, "cpu_count": 4, "mem_used_pct": 91.0, "mem_total_bytes": 8 * 2**30,
               "mem_available_bytes": 2**30, "disks": {"/": {"used_pct": 40.0, "total_bytes": 100 * 2**30,
               "free_bytes": 60 * 2**30, "inodes_used_pct": 5.0, "read_only": False}}, "temp_c": 55.0,
               "load_1m": 0.5, "load_5m": 0.4, "load_15m": 0.3, "uptime_s": 90000, "units": {"docker": "running"},
               "time_synced": True, "containers": {"a": {"state": "running"}}, "containers_required": []}  # fmt: skip
    with db.connect() as conn:
        repo = HostRepository(conn, clock)
        for i in range(6):
            at = clock.now() - dt.timedelta(minutes=50 - i * 10)
            sample = SampleData(at, metrics | {"cpu_used_pct": 10.0 + i})
            repo.ingest(host.id, ReportData("pi", "0.3.0", at, 0, [sample]))  # type: ignore[union-attr]
    evaluate_hosts(db, clock, host_policy(settings))
    for lines in (True, False):
        board = Board(client, token)
        board.sim["with_lines"](lines)
        board.run(500)
        board.tab("Systems")
        board.wait_for("lab-pi-1")
        board.tap_text("^lab-pi-1$")
        board.wait_for("LAST HOUR")
        text = board.screen_text()
        assert "91%" in text and "7.0/8.0 GiB" in text and "40/100 GiB" in text and "55 C" in text
        assert board.find("^91%$", "label")["style"]["text_color"] == "#ffd28a"  # the memory rule fired: amber
        assert "CPU avg 13%  10 - 15%" in text and "Containers" in text and "1/1 running" in text
        assert bool(board.widgets("line")) is lines
        if lines:
            board.preview("host-reporting")
            gauges = [o for o in board.widgets("line") if o["style"]["line_color"] == "#f0a830"]
            assert gauges and max(len(board._to_py(g["points"])) for g in gauges) > 50  # RAM's arc: 91% of 270 deg


def test_unconfigured_and_rejected(lab: tuple[TestClient, str, dict[str, str]], db: Database,
                                   clock: FixedClock) -> None:  # fmt: skip
    client, token, _ = lab
    board = Board(client, "sntl_" + "x" * 43)  # well formed, but not a token Sentinel issued
    board.run(2000)
    assert "Device token rejected (HTTP 401)" in board.screen_text()
    assert board.find("^NO DATA$", "label")  # the connection pill and the HUD's chip
    empty = Board(client, token)
    empty.sim["files"][f"{APP_DIR}/config.json"] = None
    empty.run(500)
    assert "NOT CONFIGURED" in empty.screen_text() and "config.json is missing" in empty.screen_text()
    assert [r for r in empty.requests] == []


def test_a_failing_frame_does_not_stop_the_app(lab: tuple[TestClient, str, dict[str, str]]) -> None:
    """On the board, one widget call the firmware refused ended the app (2026-11-25). Now the frame's error is shown
    in the notice line, the screen is built again on the next frame, and polling carries on."""
    client, token, _ = lab
    board = Board(client, token)
    board.run(500)
    board.wait_for("OF 3 HEALTHY")
    board.sim["fail_size_once"] = True  # the next widget with a size is refused, as the firmware did
    board.tab("Systems")
    board.run(1500)
    assert "Screen error: bad argument #1 to 'set_size'" in board.screen_text()  # the message, not the file name
    board.wait_for("dead")  # the Systems screen was built on the next frame
    before = len(board.requests)
    board.run(30000)
    assert len(board.requests) > before  # still polling
    assert "Screen error" not in board.screen_text()  # the notice went, the screen stays


def test_spoken_alerts(lab: tuple[TestClient, str, dict[str, str]], db: Database, clock: FixedClock,
                       settings: Settings, tmp_path: Path) -> None:  # fmt: skip
    """ADR-0021: a new critical alert is chimed, buzzed and spoken, and the board confirms it; voice can be turned off,
    its volume changed and a test asked for on the More tab; a busy speaker is reported, not hidden."""
    client, token, _ids = lab
    voice = client.app.state.runtime.voice  # type: ignore[attr-defined]
    key = tmp_path / "openai.key"
    key.write_text("sk-test\n")
    key.chmod(0o600)
    voice.settings = settings.model_copy(update={"ai_enabled": True, "ai_key_file": key})
    voice.synthesize = lambda text: b"\xff\xf3\x84\xc4" + bytes(300)
    voice.background = False
    with db.connect() as conn:
        NotificationRepository(conn, clock).add_channel("board-voice", "board", {"speech": True}, Severity.CRITICAL,
                                                        "test")  # fmt: skip
    board = Board(client, token)
    board.run(500)
    board.wait_for("1 CRITICAL - NOT ACK")
    board.run(1000)
    voice_asks = [r for r in board.requests if r[1].endswith("/api/v1/device/voice")]
    assert voice_asks and not board._to_py(board.sim["audio"]["tones"])  # asked after the summary; nothing to say

    # A new critical incident is routed to the board, which chimes, buzzes and speaks it, then confirms it.
    with db.connect() as conn:
        checks = CheckRepository(conn, clock)
        api = checks.create(name="api", kind="http", target="http://127.0.0.1:2/", params=normalize_params("http", {}),
                            interval_s=60, timeout_s=5, host_id=None, actor="test")  # fmt: skip
        checks.record(api, CheckOutcome(CheckState.FAIL, "connection failed: Connection refused", "HTTP 200"),
                      clock.now())  # fmt: skip
    notifier = Notifier(db, clock, NotifyPolicy(tz=dt.UTC))
    notifier.tick(evaluate_incidents(db, clock, IncidentPolicy(critical_after=dt.timedelta(0))))
    notifier.shutdown()
    board.run(20_000)
    audio = board._to_py(board.sim["audio"])
    assert audio["tones"][:6] == [988, 1319, 988, 1319, 988, 1319] and audio["buzz"] == 1
    assert audio["volumes"] == [100] and len(audio["played"]) == 1
    assert audio["played"][0].startswith("http://sentinel.test:8710/api/v1/device/voice/clips/")
    assert ("PLAY", audio["played"][0], None) in board.requests
    with db.connect() as conn:
        (opened,) = [n for n in NotificationRepository(conn, clock).history(50) if n.event == "opened"]
    assert opened.status == "SENT" and (opened.message or "").startswith("Pardon the interruption. Api is failing.")
    assert not audio["open"]  # the speaker is released after each batch

    # Console v3 (ADR-0022): while it was said, and for a while after, the takeover shows it, with what was said and
    # hold to acknowledge (Sentinel named the incident); Later puts the screen back.
    board.wait_for("CRITICAL ALERT")
    assert board.find("^API FAILING$", "label") and "Pardon the interruption. Api is failing." in board.screen_text()
    assert board.find("HOLD TO ACKNOWLEDGE")
    board.preview("takeover")
    board.tap("^LATER$")
    assert "CRITICAL ALERT" not in board.screen_text()

    # More tab: voice on and listening, what was said last; turn it off (kept on the board), and nothing is asked.
    board.tab("More")
    board.wait_for("VOICE ALERTS")
    board.wait_for("On - listening")
    assert "CRITICAL api failing" in board.screen_text()
    board.preview("voice")
    board.tap("^ON$")
    board.wait_for("^Off$")
    saved = [v for k, v in board._to_py(board.sim["files"]).items() if k.endswith("/cache/sentinel/voice.json")]
    assert [json.loads(v) for v in saved] == [{"on": False, "volume": 100}]
    asks = len([r for r in board.requests if r[1].endswith("/voice")])
    board.run(40_000)
    assert len([r for r in board.requests if r[1].endswith("/voice")]) == asks

    # On again, a quieter volume, and a test: Sentinel queues it, the board says it at once with the test chime.
    board.tap("^OFF$")
    board.tap("^60$")
    board.wait_for("Voice volume 60%")
    assert board.find("^60$")["style"]["border_color"] == "#8cc8dc"  # the chosen volume is marked
    tones = len(board._to_py(board.sim["audio"])["tones"])
    board.tap("^TEST$")
    board.run(8000)
    audio = board._to_py(board.sim["audio"])
    assert audio["tones"][tones : tones + 3] == [523, 659, 784] and audio["volumes"][-1] == 60
    assert ("POST", "http://sentinel.test:8710/api/v1/device/voice/test", None) in board.requests
    with db.connect() as conn:
        (test,) = [n for n in NotificationRepository(conn, clock).history(50) if n.event == "test"]
    assert test.status == "SENT"

    # A busy speaker (another app speaking, say): the board says why, and Sentinel retries the announcement.
    board.sim["audio"]["busy"] = True
    board.tap("^TEST$")
    board.run(8000)
    board.wait_for("Could not say")
    with db.connect() as conn:
        busy = next(n for n in NotificationRepository(conn, clock).history(50) if n.event == "test")
    assert busy.status == "PENDING" and busy.attempts == 1
    assert busy.error == "the board could not play it: speaker busy or unavailable: audio device: busy"
