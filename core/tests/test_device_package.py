"""The Mosaico board app package (device/app), checked statically.

These checks are heuristics, not a parser (the app also runs for real under Lua 5.4 in test_board_runtime.py, and
on the hardware). What can be checked here is checked strictly: the package format, ASCII text, balanced Lua blocks,
the exact set of board APIs used (ones other apps already run on this firmware, plus the documented system.millis and
storage.rename), job names, cache paths, and the contract with the core's device summary.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import bearer
from infra_sentinel.api.device import DEVICE_SCHEMA_VERSION
from infra_sentinel.security.tokens import generate_token

APP = Path(__file__).resolve().parents[2] / "device" / "app"
MAIN = APP / "scripts" / "main.lua"
NET = APP / "scripts" / "net.lua"
VOICE = APP / "scripts" / "voice.lua"  # spoken alerts: the audio job (ADR-0021)
# Console v2 is split into modules beside main.lua (the board refuses a Lua script above its size limit); the
# runtime puts the script's folder on package.path, so main.lua loads them with require("sentinel_...").
MODULES = ["sentinel_base", "sentinel_widgets", "sentinel_home", "sentinel_lab", "sentinel_ops", "sentinel_voice",
           "sentinel_alert"]  # fmt: skip
LUA_FILES = [MAIN, NET, VOICE, *(APP / "scripts" / f"{m}.lua" for m in MODULES)]
LUA_NAMES = [f.name for f in LUA_FILES]
# Console v3 (ADR-0022): Sentinel Display (from Orbitron) and Rajdhani, ASCII subsets, SIL OFL (texts in ../fonts/).
FONTS = ["sentinel-display-bold.ttf", "rajdhani-semibold.ttf", "rajdhani-bold.ttf"]

# Board Lua APIs the app may use. Every lvgl/storage/thread/json/delay/capability call is one other board apps already
# run on this firmware, except documented ones (the ESP-Claw lua_module_*.md references) not exercised there:
# system.millis and storage.rename (first run on hardware with the first deploy); obj:set_size (console v2: bar fills
# follow their value); and lvgl.line with line:set_points (console v2 sparklines: only ever called inside pcall, so a
# firmware without the line widget shows the numbers alone). Spoken alerts (ADR-0021) use the board's documented audio
# calls (open_output, set_volume, player, play, poll, close) plus output:play_tone, which a speaker test on the board
# ran (2026-11-24), and table.remove from Lua's own library. Console v3 (ADR-0022) draws its rings,
# gauges and icons with lvgl.line (inside pcall, as v2's sparklines) and so needs Lua's math.pi, cos, sin and abs; it
# hides and shows widgets with obj:add_flag("HIDDEN") and moves the body with obj:set_pos (both documented common
# methods in lua_module_lvgl.md), and loads its own TTF faces with lvgl.font_load(path, opts), as the board's
# lvgl_ttf_font.lua test does.
ALLOWED_MODULE_CALLS = {
    "lvgl": {
        "init",
        "font_load",
        "set_default_font",
        "create_screen",
        "label",
        "button",
        "object",
        "line",  # console v2: optional sparklines, created and updated only inside pcall
        "process_events",
        "deinit",
    },
    "storage": {"join_path", "get_root_dir", "exists", "mkdir", "read_file", "write_file", "remove", "rename"},
    "thread": {"start", "get", "stop"},
    "json": {"encode", "decode"},
    "delay": {"delay_ms"},
    "system": {"millis"},
    "capability": {"call"},
    "audio": {"open_output", "player"},
    "math": {"floor", "max", "min", "pi", "cos", "sin", "abs"},
    "table": {"concat", "remove"},
    "debug": {"getinfo", "traceback"},
}
ALLOWED_REQUIRES = {"lvgl", "storage", "json", "thread", "delay", "system", "capability", "audio", *MODULES}
# Object methods: LVGL ones used by other apps on this firmware, and Lua string methods.
ALLOWED_METHODS = {
    "set_style",
    "clear_flag",
    "align",
    "on",
    "load",
    "set_flex",
    "set_text",
    "clean",  # S6: rebuild the screen body (used by other board apps)
    "set_scroll",  # S6: scrollable body (used by other board apps)
    "set_size",  # console v2: a bar's fill follows its value (documented common method)
    "add_flag",  # console v3: HIDDEN for the takeover, the strip on Home and the callout (documented common method)
    "set_pos",  # console v3: the body moves between Home (full width) and the other screens (documented common method)
    "set_points",  # console v2: sparkline update, only inside pcall
    "set_volume",  # spoken alerts (ADR-0021): output volume
    "play_tone",  # the chime (speaker test 2026-11-24)
    "play",  # stream a clip
    "poll",
    "close",
    "match",
    "gsub",
    "upper",
    "sub",
    "find",
    "gmatch",
    "lower",
}


def strip_comments(src: str) -> str:
    """Lua source without comments (string literals kept)."""
    out, i, n = [], 0, len(src)
    while i < n:
        if src.startswith("--", i):
            long = re.match(r"--\[(=*)\[", src[i:])
            if long:
                end = src.find("]" + long.group(1) + "]", i)
                i = n if end < 0 else end + len(long.group(1)) + 2
            else:
                j = src.find("\n", i)
                i = n if j < 0 else j
            continue
        if src[i] in "\"'":
            quote, j = src[i], i + 1
            while j < n and src[j] != quote:
                j += 2 if src[j] == "\\" else 1
            out.append(src[i : j + 1])
            i = j + 1
            continue
        out.append(src[i])
        i += 1
    return "".join(out)


def strip_strings(code: str) -> str:
    """Comment-free Lua code with every string literal replaced by an empty one."""
    return re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', '""', code)


@pytest.fixture(scope="module")
def code() -> dict[str, str]:
    """For each Lua file: 'src' (raw), 'code' (no comments), 'bare' (no comments, no strings)."""
    out = {}
    for f in LUA_FILES:
        src = f.read_text(encoding="utf-8")
        no_comments = strip_comments(src)
        out[f.name] = src
        out[f.name + ":code"] = no_comments
        out[f.name + ":bare"] = strip_strings(no_comments)
    # The whole app (entry and modules, not the network job), for checks about what the app does as a whole.
    out["app:code"] = "\n".join(out[n + ":code"] for n in LUA_NAMES if n != "net.lua")
    return out


# --- Package ------------------------------------------------------------------------------------------------------


def test_package_contents_and_manifest() -> None:
    files = sorted(p.relative_to(APP).as_posix() for p in APP.rglob("*") if p.is_file())
    expected = ["launcher.json", *(f"scripts/{n}" for n in LUA_NAMES), *(f"fonts/{f}" for f in FONTS)]
    assert files == sorted(expected)  # never a config.json
    for font in FONTS:
        raw = (APP / "fonts" / font).read_bytes()
        assert raw[:4] == b"\x00\x01\x00\x00" and len(raw) <= 32 * 1024  # a TrueType file the deploy tool accepts
    licences = APP.parent / "fonts"
    assert (licences / "OFL-Orbitron.txt").is_file() and (licences / "OFL-Rajdhani.txt").is_file()
    raw = (APP / "launcher.json").read_bytes()
    manifest = json.loads(raw)
    assert len(raw) <= 4096
    assert manifest == {
        "schema_version": 1,
        "id": "sentinel",
        "display_name": "Sentinel",
        "entry": "scripts/main.lua",
        "args": {},
        "order": 2,
        "visible": True,
    }


def test_all_package_files_are_ascii() -> None:
    for f in APP.rglob("*"):
        if f.is_file() and f.suffix != ".ttf":  # the faces are binary; their glyphs are ASCII only (see FONTS)
            f.read_bytes().decode("ascii")  # the board font is an ASCII subset


# --- Lua structure ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", LUA_NAMES)
def test_blocks_and_brackets_balance(code: dict[str, str], name: str) -> None:
    bare = code[name + ":bare"]
    depth = 0
    for word in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", bare):
        if word in ("function", "if", "do", "repeat"):  # `for`/`while` open their block with `do`
            depth += 1
        elif word in ("end", "until"):
            depth -= 1
        assert depth >= 0, f"{name}: 'end' without an open block"
    assert depth == 0, f"{name}: {depth} block(s) never closed"
    for opening, closing in ("()", "{}", "[]"):
        assert bare.count(opening) == bare.count(closing), f"{name}: unbalanced {opening}{closing}"


@pytest.mark.parametrize("name", LUA_NAMES)
def test_only_allowed_board_apis(code: dict[str, str], name: str) -> None:
    bare, with_strings = code[name + ":bare"], code[name + ":code"]
    for module, func in re.findall(r"\b(" + "|".join(ALLOWED_MODULE_CALLS) + r")\.([A-Za-z_]\w*)", bare):
        assert func in ALLOWED_MODULE_CALLS[module], f"{name}: {module}.{func} is not on the allowed list"
    assert set(re.findall(r'require\("(\w+)"\)', with_strings)) <= ALLOWED_REQUIRES
    methods = set(re.findall(r":([A-Za-z_]\w*)\(", bare))
    assert methods <= ALLOWED_METHODS, f"{name}: methods not on the allowed list: {methods - ALLOWED_METHODS}"


def test_only_the_http_request_capability(code: dict[str, str]) -> None:
    others = "".join(code[f"{n}:code"] for n in LUA_NAMES if n not in ("net.lua", "voice.lua"))
    calls = re.findall(r"capability\.call\(\s*([^,)]*)", code["main.lua:code"] + code["net.lua:code"] + others)
    assert calls == ['"http_request"']


def test_the_voice_job_only_plays_and_buzzes(code: dict[str, str]) -> None:
    """ADR-0021: the audio job opens the speaker and may buzz the vibration motor, nothing else; it never needs the
    token (clip names are their own credential) and only streams clips from the Sentinel core's clip path."""
    voice = code["voice.lua:code"]
    assert re.findall(r"capability\.call,?\s*\(?\s*([^,)]*)", voice) == ['"system_control"']
    assert '{ operation = "vibrate", duration_ms = 250 }' in voice
    assert "token" not in code["voice.lua:bare"] and "config" not in code["voice.lua:bare"]
    assert '"^/api/v1/device/voice/clips/[%w_%-]+%.mp3$"' in voice
    assert "player:close()" in voice and voice.index("player:close()") < voice.index("output:close()")


@pytest.mark.parametrize(("name", "job"), [("main.lua", "sentinel_net"), ("sentinel_voice.lua", "sentinel_voice")])
def test_job_names_belong_to_sentinel(code: dict[str, str], name: str, job: str) -> None:
    constants = dict(re.findall(r'local\s+([A-Z_]+)\s*=\s*"([^"]*)"', code[f"{name}:code"]))
    assert constants["JOB"] == job
    for key, value in re.findall(r'\b(name|exclusive)\s*=\s*([A-Z_]+|"[^"]*")', code[f"{name}:code"]):
        resolved = constants.get(value, value.strip('"'))
        assert resolved.startswith("sentinel_"), f"{key} = {resolved}"
    for value in re.findall(r"thread\.(?:get|stop),?\s*\(?\s*([A-Z_]+)", code[f"{name}:code"]):
        assert constants[value].startswith("sentinel_")


def test_storage_stays_in_sentinel_paths(code: dict[str, str]) -> None:
    main = code["main.lua:code"]
    assert 'storage.join_path(storage.get_root_dir(), "cache", "sentinel")' in main
    voice = code["sentinel_voice.lua:code"] + code["voice.lua:code"]
    assert 'paths.cache .. "/voice.json"' in voice and 'paths.cache .. "/voice_result.json"' in voice
    literals = re.findall(r'"((?:\\.|[^"\\])*)"', main + code["net.lua:code"] + voice)
    forbidden = ("/apps/", "router_rules", "/api/config", "/api/restart", "works", "/system/", "/nand/")
    for literal in literals:
        assert not any(f in literal.lower() for f in forbidden), f"suspicious path literal {literal!r}"


@pytest.mark.parametrize("name", LUA_NAMES)
def test_no_secrets_addresses_or_prints(code: dict[str, str], name: str) -> None:
    src = code[name]
    assert not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", src), "hard-coded IP address"
    assert not re.search(r"sntl_[A-Za-z0-9_-]{20,}", src), "token-like literal"
    assert "print(" not in code[name + ":bare"], "printing could leak the token or reply into job logs"


def test_network_job_never_receives_the_token(code: dict[str, str]) -> None:
    start = re.search(r"thread\.start\((.*?)\}\s*,\s*\{", code["main.lua:code"], re.S)
    assert start is not None
    assert "token" not in start.group(1), "the token must not travel in job arguments"
    voice = re.search(r"thread\.start\((.*?)\}\s*,\s*\{", code["sentinel_voice.lua:code"], re.S)
    assert voice is not None and "token" not in voice.group(1)
    assert "cfg.token" in code["net.lua:code"]  # net.lua reads it from config.json itself


def test_server_numbers_are_floored_before_use(code: dict[str, str]) -> None:
    main = code["app:code"]
    assert "n = math.floor(n)" in main  # clamp_int: JSON numbers arrive as floats
    for field in ("poll_after_s", "stale_after_s"):
        assert main.count(f"data.{field}") == main.count(f"clamp_int(data.{field}") == 1


def test_staleness_uses_the_monotonic_clock(code: dict[str, str]) -> None:
    main = code["main.lua:bare"]
    assert "system.millis()" in main
    assert "system.time()" not in main  # wall-clock time can jump; uptime cannot


# --- Contract with the core ---------------------------------------------------------------------------------------


def test_app_reads_exactly_what_the_device_summary_provides(
    code: dict[str, str], app_client: TestClient, device_token: str
) -> None:
    main = "\n".join(code[f"{n}:code"] for n in LUA_NAMES if n not in ("net.lua", "voice.lua", "sentinel_voice.lua"))
    summary_path = re.search(r'local SUMMARY_PATH = "([^"]+)"', code["main.lua:code"])
    assert summary_path is not None
    response = app_client.get(summary_path.group(1), headers=bearer(device_token))
    assert response.status_code == 200
    provided = set(response.json())
    read = set(re.findall(r"\bdata\.(\w+)", main))
    assert read == {
        "v",
        "core_state",
        "poll_after_s",
        "stale_after_s",
        "hosts",
        "services",
        "incidents",
        "readiness",
        "readiness_counts",  # console v3: Home's READY x/y
    }
    assert read <= provided
    assert f"local SCHEMA_VERSION = {DEVICE_SCHEMA_VERSION}" in main
    assert response.json()["v"] == DEVICE_SCHEMA_VERSION
    assert response.json()["core_state"] in re.search(r"KNOWN_STATES = \{(.*?)\}", main).group(1)  # type: ignore[union-attr]


def test_voice_module_reads_what_the_voice_endpoint_provides(
    code: dict[str, str], app_client: TestClient, device_token: str, admin_token: str
) -> None:
    """ADR-0021: what sentinel_voice.lua reads from GET /api/v1/device/voice and from each announcement is there."""
    voice = code["sentinel_voice.lua:code"]
    assert set(re.findall(r"\bdata\.(\w+)", voice)) == {"items", "retry_in_s"}
    read_items = set(re.findall(r"\bit\.(\w+)", voice))
    assert read_items == {"id", "clip", "chime", "text", "severity", "said", "incident"}
    added = app_client.post("/api/v1/notifications/channels", headers=bearer(admin_token),
                            json={"name": "board-voice", "kind": "board", "min_severity": "CRITICAL"})  # fmt: skip
    assert added.status_code == 200, added.text
    queued = app_client.post("/api/v1/device/voice/test", headers=bearer(device_token))
    assert queued.status_code == 200 and queued.json()["queued"] == 1
    body = app_client.get("/api/v1/device/voice", headers=bearer(device_token)).json()
    assert {"items", "retry_in_s"} <= set(body) and body["v"] == DEVICE_SCHEMA_VERSION
    (item,) = body["items"]
    # No clip here (speech needs the AI provider, off in tests) and no incident (a test announcement has none).
    assert read_items - {"clip", "incident"} <= set(item)
    assert item["chime"] in re.search(r"CHIME_RANK = \{(.*?)\}", voice).group(1)  # type: ignore[union-attr]


def test_app_token_check_matches_the_core_token_format(code: dict[str, str]) -> None:
    assert len(generate_token()) == 48
    assert "#c.token ~= 48" in code["main.lua:code"]
    assert 'c.token:match("^sntl_[%w_%-]+$")' in code["main.lua:code"]


def test_lab_summary_is_honest_about_missing_data(code: dict[str, str]) -> None:
    main = code["app:code"]
    # No lab fields (an older server) and nothing enrolled each say so; nothing defaults to an all-clear.
    assert '"Lab monitoring: not set up yet"' in main and '"Lab monitoring: nothing added yet"' in main
    # Host and service counts are clamped integers and names are re-filtered on the device before reaching the
    # ASCII-only font.
    assert "out[key] = clamp_int(counts[key], 0, 9999, 0)" in main
    assert "parse_counts(data.hosts)" in main and "parse_counts(data.services)" in main
    # Open incidents (S3); their names are filtered the same way.
    assert "parse_incidents(data.incidents)" in main and "name = safe_name(item.name), ack = item.ack == true" in main
    assert 'gsub("[^%w%._%-]", "")' in main
    # Levels are shown only while the data is live (grey otherwise), on every screen; the board never judges, it only
    # shows the level the server's rules gave (unknown levels are grey).
    assert main.count('if not live then return "none" end') == 2
    assert 'return KNOWN_LEVELS[value] and value or "none"' in main


def test_modules_are_wired_and_small(code: dict[str, str]) -> None:
    """main.lua requires each module once; every module is one chunk that returns its table or constructor, and no
    file comes near the board's script size limit (a 76 KB main.lua was refused; 35.7 KB ran)."""
    main = code["main.lua:code"]
    for module in MODULES:
        assert main.count(f'require("{module}")') == 1, module
        body = code[f"{module}.lua:code"].rstrip()
        assert re.search(r"^return (function\(|\{)", body, re.M), f"{module} must return its table or constructor"
    for f in LUA_FILES:
        assert f.stat().st_size <= 32 * 1024, f"{f.name} is {f.stat().st_size} bytes"
