#!/usr/bin/env python3
"""Capture 480x480 screenshots of the running native console in the GSP simulator.

Each scenario builds nothing new: it starts sim_host with the application backend
(the same portable C controller as the device) and the JSON-RPC API channel,
feeds a fixture directory through the Host fixture player, waits, and saves a
PNG with the API `screenshot` method. Spoken alerts run the device's voice state
machine with a stub player (`host/sim_link.c`). Taps, holds and drags, before or
after the screenshot, check what reached the controller: the backend logs
`navigate <screen> [id]` when a screen is shown, and `ack <id>`, `recheck <name>`,
`voice ...`, `refresh` for actions; a step may expect nothing at all. A tour takes
several screenshots in one run, navigating between them (name-<shot>.png).

    python tools/sim/capture.py                       # every committed scenario
    python tools/sim/capture.py --only critical stale
    python tools/sim/capture.py --fixtures /path/to/replies --name lab   # local data
    SENTINEL_CAPTURE_LOGS=DIR SENTINEL_TRACE=1 python tools/sim/capture.py --only nav   # keep the logs

Run from this application's directory after `idf.py reconfigure` (it installs
ESP-GSP and cJSON). GSPC and the simulator are resolved by the workspace's
mosaico-tools exactly as `mosaico.py project sim` does; nothing is downloaded
here that that command would not download. Output: build-sim/captures/*.png.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

APP = Path(__file__).resolve().parents[2]
WORKSPACE = APP.parents[1]
GSP_SIM_TOOLS = WORKSPACE / "submodule/esp-mosaico-utils/mosaico-tools/tools/gsp-sim"
GSP_ROOT = APP / "managed_components/espressif__esp-gsp"
BRIDGE = GSP_ROOT / "tools/sim_bridge"
HOST = APP / "components/app_sentinel/host"
BUILD = APP / "build-sim"
FIXTURES = APP / "fixtures"
SIZE = 480
TAP_S = 0.5  # time allowed for one tap to reach the backend
HOLD_S = 0.8  # a press held past GSP's 500 ms long-press threshold
NAV_S = 2.5  # a new screen: its document, then its first paint (each simulator setter costs a frame)
VOICE = FIXTURES / "voice"
INCIDENT = "inc_7e8f9a01"  # the critical fixture's open incident
LATER = (379, 411)  # LATER / CLOSE on the takeover
HOLD = (190, 411)  # HOLD TO ACKNOWLEDGE
SUBJECT = (240, 306)
# The chrome: back, the strip and the tabs (main.lua build_ui).
BACK = (50, 44)
STRIP = (240, 87)
TAB = {"home": (96, 442), "systems": (168, 442), "alerts": (240, 442), "ready": (312, 442), "more": (384, 442)}
# The body's first block starts at y 106; rows and cards of the screens (gen_pages.py geometry).
FIRST_ROW = (240, 160)  # Systems: the first host; Ready: the first profile; Alerts: the first open card
RESOLVED_FIRST = (240, 282)  # Alerts with one open card: the first resolved incident
MORE_SWITCH = (406, 139)
MORE_VOLUME = {60: (140, 193), 80: (206, 193), 100: (272, 193)}
MORE_TEST = (394, 193)
MORE_REFRESH = (388, 313)


@dataclass
class Step:
    """A tap, hold or drag and what it must do: expect is a screen ("systems" checks
    `navigate systems`), "" (nothing may navigate or act), "log:<text>" (a backend line
    containing it), or None (not checked). then: a tap afterwards (unchecked), to go back."""

    x: int
    y: int
    expect: str | None = ""
    kind: str = "tap"
    y1: int = 0
    then: tuple[int, int] | None = None
    wait_s: float = 0.0  # extra time after it (a new screen to paint)


def tap(xy, expect: str | None = "", then=None, wait_s=0.0) -> Step:
    return Step(xy[0], xy[1], expect, then=then, wait_s=wait_s)


def go(xy, expect: str | None) -> Step:
    """A tap that shows a screen: allow it to paint."""
    return Step(xy[0], xy[1], expect, wait_s=NAV_S)


def hold(xy, expect: str | None = "", wait_s=0.0) -> Step:
    return Step(xy[0], xy[1], expect, kind="hold", wait_s=wait_s)


def drag(x: int, y0: int, y1: int, expect: str | None = "") -> Step:
    """A vertical drag in the body: the column scrolls, nothing is tapped."""
    return Step(x, y0, expect, kind="drag", y1=y1, wait_s=0.6)


def home(xy, expect: str | None) -> Step:
    """A Home control that shows another screen, then the HOME tab back."""
    return Step(xy[0], xy[1], expect, then=TAB["home"], wait_s=0.6)


@dataclass
class Shot:
    name: str
    steps: list[Step]
    settle_s: float = 0.5


@dataclass
class Scenario:
    name: str
    fixtures: Path
    wait_s: float
    env: dict[str, str] = field(default_factory=dict)
    taps: list[Step] = field(default_factory=list)  # after the screenshot
    about: str = ""
    pre: list[Step] = field(default_factory=list)  # before the screenshot
    settle_s: float = 0.0  # after `pre`, before the screenshot
    shots: list[Shot] = field(default_factory=list)  # a tour: more screenshots after the taps
    shot: bool = True  # take the first screenshot (a tour may skip it)


def voice(name: str, speak_s: int, **env: str) -> dict[str, str]:
    """Play fixtures/voice/<name>.json; the stub player speaks each batch for speak_s."""
    return {"SENTINEL_VOICE_FIXTURE": str(VOICE / f"{name}.json"), "SENTINEL_SPEAK_S": str(speak_s), **env}


# The first rows of each fixture (worst first), for the tours.
FIRSTS = {
    "healthy": {
        "host": "host_1a2b0005",
        "service": "chk_5c6d000a",
        "incident": "inc_5a6b7c01",
        "profile": "lab-server-1",
        "incident_at": FIRST_ROW,
    },
    "warnings": {
        "host": "host_1a2b0005",
        "service": "chk_5c6d0009",
        "incident": "inc_0b1c2d01",
        "profile": "lab-pi-2",
        "incident_at": FIRST_ROW,
    },
    "critical": {
        "host": "host_1a2b0002",
        "service": "chk_5c6d000a",
        "incident": INCIDENT,
        "profile": "lab-server-2",
        "incident_at": FIRST_ROW,
    },
}
SERVICES_AT = (240, 265)  # the first service row once the hosts are scrolled past (a 260 px drag)


def tour(variant: str, settle_s: float = 0.5) -> list[Shot]:
    """Every screen behind Home, from the tabs and the rows (each a screenshot)."""
    f = FIRSTS[variant]
    return [
        Shot("systems", [go(TAB["systems"], "systems")], settle_s),
        Shot("host", [go(FIRST_ROW, f"system {f['host']}")], settle_s),
        Shot("systems-scrolled", [go(BACK, "systems"), drag(240, 380, 120)], settle_s),
        Shot("service", [go(SERVICES_AT, f"system {f['service']}")], settle_s),
        Shot("alerts", [go(TAB["alerts"], "incidents")], settle_s),
        Shot("incident", [go(f["incident_at"], f"incident {f['incident']}")], settle_s),
        Shot("ready", [go(TAB["ready"], "readiness")], settle_s),
        Shot("profile", [go(FIRST_ROW, f"profile {f['profile']}")], settle_s),
        Shot("more", [go(TAB["more"], "settings")], settle_s),
    ]


SCENARIOS = [
    Scenario("healthy", FIXTURES / "healthy", 3.0, about="every system up, no incidents"),
    Scenario("warnings", FIXTURES / "warnings", 3.0, about="two hosts and a service degraded, 3 open"),
    Scenario(
        "critical",
        FIXTURES / "critical",
        6.5,
        about="the data behind 01-home.png; every Home control opens its screen",
        taps=[
            home((240, 150), "systems"),
            home((240, 278), "incidents"),
            home((161, 263), "incidents"),
            home((400, 90), "system host_1a2b0002"),
            home((350, 164), "systems"),
            home((100, 370), "systems"),
            home((240, 370), "systems"),
            home((380, 370), "readiness"),
            home((412, 43), "settings"),
            home((386, 43), "settings"),
            home(TAB["alerts"], "incidents"),
            home((257, 430), "incidents"),
            tap(TAB["home"], "home"),
            home(TAB["systems"], "systems"),
            home(TAB["ready"], "readiness"),
            home(TAB["more"], "settings"),
            tap(BACK, "back"),
        ],
    ),
    Scenario(
        "stale",
        FIXTURES / "warnings",
        14.0,
        {"SENTINEL_LINK": "drop:2"},
        about="link lost after 2 s; grey once the 10 s stale window passes",
    ),
    Scenario("no-data", FIXTURES / "critical", 3.0, {"SENTINEL_LINK": "down"}, about="Sentinel never answered"),
    # Setup states of the device link (app_sentinel_link), as SENTINEL_SETUP fakes them.
    # The guide sits inside the inner ring; a tap on the centre still opens Systems.
    Scenario(
        "not-configured",
        FIXTURES / "critical",
        2.0,
        {"SENTINEL_SETUP": "missing"},
        taps=[tap((240, 228), "systems")],
        about="no sentinel_server in shared information",
    ),
    Scenario(
        "bad-server",
        FIXTURES / "critical",
        2.0,
        {"SENTINEL_SETUP": "bad-server"},
        about="sentinel_server is not http://host[:port]",
    ),
    Scenario(
        "no-code",
        FIXTURES / "critical",
        2.0,
        {"SENTINEL_SETUP": "no-code"},
        about="server set, no token and no unused sentinel_code",
    ),
    Scenario("no-wifi", FIXTURES / "critical", 2.0, {"SENTINEL_SETUP": "no-wifi"}, about="no Wi-Fi saved in Vibe Mode"),
    Scenario(
        "wifi-joining", FIXTURES / "critical", 2.0, {"SENTINEL_SETUP": "wifi-joining"}, about="joining the saved Wi-Fi"
    ),
    Scenario(
        "wifi-failed",
        FIXTURES / "critical",
        2.0,
        {"SENTINEL_SETUP": "wifi-failed"},
        about="Wi-Fi password rejected, retry counting down",
    ),
    Scenario(
        "pairing",
        FIXTURES / "critical",
        2.0,
        {"SENTINEL_SETUP": "pairing"},
        about="sending sentinel_code to the server",
    ),
    Scenario(
        "pair-retry",
        FIXTURES / "critical",
        2.0,
        {"SENTINEL_SETUP": "pair-retry"},
        about="pairing throttled (HTTP 429), retry counting down",
    ),
    Scenario(
        "code-rejected",
        FIXTURES / "critical",
        2.0,
        {"SENTINEL_SETUP": "code-rejected"},
        about="the server refused the code (401)",
    ),
    Scenario(
        "token-rejected",
        FIXTURES / "critical",
        2.0,
        {"SENTINEL_SETUP": "token-rejected"},
        about="the server refuses the stored token (401): pair again",
    ),
    Scenario(
        "paired-waiting",
        FIXTURES / "critical",
        2.0,
        {"SENTINEL_SETUP": "paired"},
        about="paired, waiting for the first summary",
    ),
    # Spoken alerts (ADR-0021) and the takeover (ADR-0022). While it shows, Home's controls do nothing.
    Scenario(
        "takeover-speaking",
        FIXTURES / "critical",
        3.0,
        voice("opened", 60),
        taps=[
            tap((240, 150), ""),
            tap((100, 370), ""),
            tap((412, 43), ""),
            tap((240, 442), ""),
            go(SUBJECT, f"incident {INCIDENT}"),
            tap(BACK, "incidents"),
        ],
        about="a critical alert being spoken; the subject opens its incident",
    ),
    Scenario(
        "takeover-said",
        FIXTURES / "critical",
        4.0,
        voice("opened", 1),
        taps=[tap((240, 150), ""), tap(LATER, ""), tap((240, 442), "incidents")],
        about="after speaking: lingers 45 s; LATER puts Home back",
    ),
    Scenario(
        "takeover-close",
        FIXTURES / "critical",
        4.0,
        voice("no-incident", 1),
        taps=[tap(SUBJECT, ""), hold(HOLD, ""), tap(LATER, ""), tap((240, 150), "systems")],
        about="no incident named: CLOSE only, the subject opens nothing",
    ),
    Scenario(
        "takeover-stale",
        FIXTURES / "warnings",
        14.0,
        voice("opened", 1, SENTINEL_LINK="drop:3"),
        taps=[hold(HOLD, ""), tap(SUBJECT, f"incident {INCIDENT}")],
        about="data no longer live: CLOSE, no acknowledging",
    ),
    Scenario("takeover-escalated", FIXTURES / "critical", 3.0, voice("escalated", 60), about="escalated to critical"),
    Scenario(
        "takeover-reminder",
        FIXTURES / "critical",
        3.0,
        voice("reminder", 60),
        about="hourly reminder, as 09-takeover.png",
    ),
    Scenario(
        "ack-busy",
        FIXTURES / "critical",
        3.0,
        voice("opened", 1, SENTINEL_ACK="slow"),
        pre=[hold(HOLD, f"log:ack {INCIDENT}")],
        settle_s=0.5,
        taps=[tap((240, 442), "incidents")],
        about="held to acknowledge: Home back, Acknowledging... until Sentinel answers",
    ),
    Scenario(
        "ack-done",
        FIXTURES / "critical",
        3.0,
        voice("opened", 1),
        pre=[hold(HOLD, f"log:ack {INCIDENT}")],
        settle_s=2.0,
        about="acknowledged",
    ),
    Scenario(
        "ack-failed",
        FIXTURES / "critical",
        3.0,
        voice("opened", 1, SENTINEL_ACK="fail:409"),
        pre=[hold(HOLD, f"log:ack {INCIDENT}")],
        settle_s=2.0,
        about="Sentinel refused: already resolved (409)",
    ),
    # The screens behind Home (sentinel_lab.lua, sentinel_ops.lua): a tour of each in every state.
    Scenario(
        "pages-healthy",
        FIXTURES / "healthy",
        3.0,
        shot=False,
        shots=tour("healthy"),
        about="every screen, everything healthy",
    ),
    Scenario(
        "pages-warnings",
        FIXTURES / "warnings",
        3.0,
        shot=False,
        shots=tour("warnings"),
        about="every screen, warnings and open incidents",
    ),
    Scenario(
        "pages-critical",
        FIXTURES / "critical",
        3.0,
        shot=False,
        shots=tour("critical"),
        about="every screen, the data of the approved renders",
    ),
    Scenario(
        "pages-stale",
        FIXTURES / "warnings",
        3.0,
        {"SENTINEL_LINK": "drop:45"},
        # Fetch every screen's document while the link answers (about 40 s), then let it go
        # stale (the warnings fixture's 10 s window after the last summary).
        pre=[step for shot in tour("warnings", 0.0) for step in shot.steps] + [go(TAB["home"], "home")],
        settle_s=20.0,
        shot=False,
        shots=tour("warnings"),
        about="every screen once the data is no longer live: grey, and what failed",
    ),
    # Navigation: every tab and back from every screen, and the strip.
    Scenario(
        "nav",
        FIXTURES / "critical",
        3.0,
        shot=False,
        taps=[
            go(TAB["systems"], "systems"),
            go(TAB["alerts"], "incidents"),
            go(TAB["ready"], "readiness"),
            go(TAB["more"], "settings"),
            go(TAB["home"], "home"),
            go(TAB["more"], "settings"),
            go(BACK, "home"),
            go(TAB["systems"], "systems"),
            go(BACK, "home"),
            go(TAB["alerts"], "incidents"),
            go(BACK, "home"),
            go(TAB["ready"], "readiness"),
            go(BACK, "home"),
            go(TAB["systems"], "systems"),
            go(FIRST_ROW, "system host_1a2b0002"),
            go(BACK, "systems"),
            go(STRIP, "incidents"),
            go(FIRST_ROW, f"incident {INCIDENT}"),
            go(BACK, "incidents"),
            go(TAB["ready"], "readiness"),
            go(FIRST_ROW, "profile lab-server-2"),
            go(BACK, "readiness"),
            go(TAB["more"], "settings"),
            go(STRIP, "incidents"),
            tap(BACK, "home"),
            tap(BACK, "back"),
        ],
        about="tabs, back and the strip from every screen",
    ),
    Scenario(
        "nav-healthy",
        FIXTURES / "healthy",
        3.0,
        shot=False,
        taps=[go(TAB["systems"], "systems"), go(STRIP, "home"), go(TAB["ready"], "readiness"), go(STRIP, "home")],
        about="the strip opens Home when nothing is open",
    ),
    # Actions from the screens: acknowledge an incident, re-check a profile, More's controls.
    Scenario(
        "incident-hold",
        FIXTURES / "warnings",
        3.0,
        pre=[go(TAB["alerts"], "incidents"), go(FIRST_ROW, "incident inc_0b1c2d01"), drag(240, 380, 60)],
        settle_s=0.5,
        taps=[hold((240, 251), "log:ack inc_0b1c2d01", wait_s=NAV_S)],
        shots=[Shot("acked", [], 0.5)],
        about="an open incident: hold to acknowledge, then acknowledged by this board",
    ),
    Scenario(
        "profile-hold",
        FIXTURES / "critical",
        3.0,
        pre=[go(TAB["ready"], "readiness"), go(FIRST_ROW, "profile lab-server-2"), drag(240, 380, 40)],
        settle_s=0.5,
        taps=[hold((240, 372), "log:recheck lab-server-2", wait_s=NAV_S)],
        shots=[Shot("rechecked", [], 0.5)],
        about="a profile, scrolled to its end: hold to re-check now",
    ),
    Scenario(
        "more-actions",
        FIXTURES / "critical",
        3.0,
        pre=[go(TAB["more"], "settings")],
        settle_s=0.5,
        taps=[
            tap(MORE_VOLUME[60], "log:voice set on=1 volume=60", wait_s=0.6),
            tap(MORE_TEST, "log:voice test asked"),
            tap(MORE_REFRESH, "log:refresh"),
            tap(MORE_SWITCH, "log:voice set on=0 volume=60", wait_s=0.6),
            tap(MORE_TEST, ""),
            drag(240, 380, 200),
            tap((379, 231), "", wait_s=1.5),
        ],
        shots=[
            Shot("pair-guide", [], 0.5),
            Shot("voice-on", [drag(240, 150, 390), tap(MORE_SWITCH, "log:voice set on=1")]),
        ],
        about="voice on/off, volume, test, refresh, how to pair again",
    ),
]


def tools() -> tuple[Path, Path]:
    sys.path.insert(0, str(GSP_SIM_TOOLS))
    from fetch_gspc import resolve_gspc, resolve_sim  # noqa: PLC0415 (workspace tooling)

    return resolve_gspc(gsp_root=GSP_ROOT), resolve_sim(gsp_root=GSP_ROOT)


def build(gspc: Path) -> dict:
    subprocess.run(
        [
            sys.executable,
            str(BRIDGE / "build.py"),
            "--project",
            str(HOST),
            "--build-dir",
            str(BUILD),
            "--gspc",
            str(gspc),
            "--component-dir",
            str(GSP_ROOT),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return json.loads((BUILD / "sentinel_backend-Release.json").read_text(encoding="utf-8"))


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def wait_ready(proc: subprocess.Popen, ready: Path, timeout_s: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"sim_host exited early ({proc.returncode})")
        try:
            return json.loads(ready.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            time.sleep(0.05)
    raise RuntimeError("sim_host did not become ready")


def stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(timeout=6)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def press(api, step: Step) -> None:
    if step.kind == "hold":
        api.call("feed_pointer", {"x": step.x, "y": step.y, "pressed": True})
        api.call("wait", {"frames": 2})
        time.sleep(HOLD_S)
        api.call("feed_pointer", {"x": step.x, "y": step.y, "pressed": False})
    elif step.kind == "drag":
        api.call("feed_pointer", {"x": step.x, "y": step.y, "pressed": True})
        api.call("wait", {"frames": 2})
        moves = 10
        for i in range(1, moves + 1):
            y = step.y + (step.y1 - step.y) * i // moves
            api.call("feed_pointer", {"x": step.x, "y": y, "pressed": True})
            api.call("wait", {"frames": 2})
        api.call("feed_pointer", {"x": step.x, "y": step.y1, "pressed": False})
    else:
        api.call("tap", {"x": step.x, "y": step.y})


def act(api, log_path: Path, step: Step) -> str | None:
    """Do a step and check what reached the backend; a problem, or None."""
    seen = len(log_path.read_text(encoding="utf-8").splitlines())
    press(api, step)
    api.call("wait", {"frames": 10})
    time.sleep(TAP_S - 0.2)
    new = log_path.read_text(encoding="utf-8").splitlines()[seen:]
    problem = None
    where = f"{step.kind} ({step.x},{step.y}{'->' + str(step.y1) if step.kind == 'drag' else ''})"
    if step.expect is None:
        pass
    elif step.expect == "":
        acted = [
            line
            for line in new
            if any(w in line for w in (" navigate ", " ack ", " recheck ", " voice set", " voice test", " refresh"))
        ]
        problem = f"{where} should do nothing: {acted}" if acted else None
    elif step.expect.startswith("log:"):
        wanted = "sentinel_backend: " + step.expect[4:]
        problem = None if any(wanted in line for line in new) else f"{where} did not log {wanted!r}: {new}"
    elif f"sentinel_backend: navigate {step.expect}" not in new:
        problem = f"{where} did not navigate to {step.expect}: {new}"
    if step.then is not None:
        api.call("tap", {"x": step.then[0], "y": step.then[1]})
        api.call("wait", {"frames": 10})
        time.sleep(TAP_S)
    if step.wait_s:
        time.sleep(step.wait_s)
    return problem


def run(scenario: Scenario, manifest: dict, sim: Path, out_dir: Path) -> tuple[list[Path], list[str]]:
    sys.path.insert(0, str(BRIDGE))
    from rpc_client import connect  # noqa: PLC0415 (component tooling)

    problems = []
    shots = []
    api_port = free_port()
    with tempfile.TemporaryDirectory(prefix="sentinel-capture-") as temp:
        ready = Path(temp) / "ready.json"
        log_path = Path(temp) / "backend.log"
        host = subprocess.Popen(
            [
                str(sim),
                "--bundle",
                manifest["bundle"],
                "--frames",
                "0",
                "--headless",
                "--backend-listen",
                "tcp://127.0.0.1:0",
                "--backend-required",
                "--backend-idle-timeout",
                "30",
                "--api-listen",
                f"tcp://127.0.0.1:{api_port}",
                "--ready-file",
                str(ready),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        backend = None
        try:
            info = wait_ready(host, ready)
            env = {**os.environ, "SENTINEL_FIXTURES": str(scenario.fixtures), **scenario.env}
            # The backend ends by itself after the screenshots and steps, so its deinit
            # and final report run while sim_host still answers.
            steps = scenario.taps + scenario.pre + [s for shot in scenario.shots for s in shot.steps]
            budget_s = (
                scenario.wait_s
                + scenario.settle_s
                + 3.0
                + sum(s.wait_s for s in steps)
                + (TAP_S + HOLD_S + 1.0) * len(steps)
                + sum(shot.settle_s + 1.0 for shot in scenario.shots)
            )
            duration_ms = int(budget_s * 1000)
            with open(log_path, "w", encoding="utf-8") as log:
                backend = subprocess.Popen(
                    [manifest["executable"], "--endpoint", info["backend"], "--duration-ms", str(duration_ms)],
                    env=env,
                    stdout=log,
                    stderr=log,
                )
                time.sleep(scenario.wait_s)
                with connect(port=api_port) as api:

                    def screenshot(path: Path) -> None:
                        api.call("wait", {"frames": 6})
                        reply = api.call("screenshot", {"path": str(path), "format": "png"})
                        if "error" in reply:
                            problems.append(f"screenshot {path.name} failed: {reply['error']}")
                        shots.append(path)

                    for step in scenario.pre:
                        problems.append(act(api, log_path, step))
                    time.sleep(scenario.settle_s)
                    if scenario.shot:
                        screenshot(out_dir / f"{scenario.name}.png")
                    for step in scenario.taps:
                        problems.append(act(api, log_path, step))
                    for shot in scenario.shots:
                        for step in shot.steps:
                            problems.append(act(api, log_path, step))
                        time.sleep(shot.settle_s)
                        screenshot(out_dir / f"{scenario.name}-{shot.name}.png")
                    backend.wait(timeout=duration_ms / 1000 + 10)
                    api.call("quit")
        finally:
            if backend is not None:
                stop(backend)
            stop(host)
            output = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
            if os.environ.get("SENTINEL_CAPTURE_LOGS"):  # keep the backend's log for a look
                keep = Path(os.environ["SENTINEL_CAPTURE_LOGS"])
                keep.mkdir(parents=True, exist_ok=True)
                (keep / f"{scenario.name}.log").write_text(output, encoding="utf-8")
        report = re.search(r"pending=(\d+) last_error=(-?\d+)", output)
        if report is None or report.group(2) != "0":
            problems.append("backend did not report a clean finish: " + (report.group(0) if report else "no report"))
        # The backend's own failure lines (not its configuration echo, which may name a state,
        # nor an action Sentinel was scripted to refuse).
        problems.extend(
            line
            for line in output.splitlines()
            if "failed" in line.lower()
            and not line.startswith("sentinel_backend: fixtures ")
            and " answered " not in line
        )
    return shots, [problem for problem in problems if problem]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=BUILD / "captures")
    parser.add_argument("--only", nargs="*", help="scenario names to run")
    parser.add_argument("--fixtures", type=Path, help="capture one extra fixture directory (local data)")
    parser.add_argument("--name", default="local", help="name of the --fixtures capture")
    parser.add_argument("--wait", type=float, default=6.5, help="seconds before the --fixtures capture")
    args = parser.parse_args()

    scenarios = [s for s in SCENARIOS if not args.only or s.name in args.only]
    if args.fixtures is not None:
        scenarios.append(Scenario(args.name, args.fixtures.resolve(), args.wait, about="local fixture directory"))
        scenarios.append(
            Scenario(
                f"{args.name}-pages",
                args.fixtures.resolve(),
                args.wait,
                shot=False,
                shots=[
                    Shot(
                        s.name,
                        [
                            st if st.expect is None else Step(st.x, st.y, None, st.kind, st.y1, st.then, st.wait_s)
                            for st in s.steps
                        ],
                        0.5,
                    )
                    for s in tour("critical")
                ],
                about="local fixture directory, every screen (taps not checked)",
            )
        )
    if not scenarios:
        parser.error("no scenario selected")
    gspc, sim = tools()
    manifest = build(gspc)
    args.out.mkdir(parents=True, exist_ok=True)
    failed = False
    for scenario in scenarios:
        shots, problems = run(scenario, manifest, sim, args.out.resolve())
        status = "ok" if not problems and all(p.is_file() for p in shots) else "FAILED"
        failed = failed or status != "ok"
        where = shots[0] if len(shots) == 1 else f"{len(shots)} screenshots" if shots else "no screenshot"
        print(f"{status:6} {scenario.name:18} {where}  ({scenario.about})")
        for problem in problems:
            print(f"       {problem}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
