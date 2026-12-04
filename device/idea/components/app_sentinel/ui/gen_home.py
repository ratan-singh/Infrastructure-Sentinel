#!/usr/bin/env python3
"""Author ui/main.json, the console v3 Home HUD (ADR-0022), as a GSP scene.

Geometry mirrors the Lua board console (sentinel_base.lua, sentinel_home.lua,
sentinel_widgets.lua, main.lua); colours come from ../private/sentinel_palette.h.
The ring, glow and tick counts are too repetitive to keep by hand, so the scene
is generated. Run after editing this file and commit both:

    python ui/gen_home.py          # rewrite ui/main.json, private/caption_font.h and private/page_scene.h
    python ui/gen_home.py --check  # fail if one is stale

Names here are the C API: GSPC turns object `foo` into gsp_home_foo_*(), and
theme `foo` into gsp_home_theme_set_foo_rgb888(). home_view.c relies on them.
private/caption_font.h holds the advance widths of the takeover caption's face, read
from its TTF, so the binder can centre the wrapped sentence as one left-aligned block
(as the board's LVGL label does).
"""

from __future__ import annotations

import argparse
import json
import math
import struct
import sys
from pathlib import Path

import gen_pages
from scene_kit import BORDER, DIGITS, FONT, LEVEL_TEXT, SCREEN, UPPER, C, Scene

UI_DIR = Path(__file__).resolve().parent
SCENE = UI_DIR / "main.json"
CAPTION_FONT = UI_DIR.parent / "private" / "caption_font.h"
PAGE_SCENE = UI_DIR.parent / "private" / "page_scene.h"

RING_MAX = 24  # SENTINEL_RING_MAX: segments per ring

# Layout (sentinel_base.lua): Home draws on the full width from HOME_Y.
HOME_Y = 70
CX, CY = 240, HOME_Y + 158  # the rings' centre (sentinel_home.lua CX, CY)
R_HOST, R_SVC, R_TICK, R_IN = 116, 98, 84, 69
HOST_W, SVC_W, GLOW_EXTRA = 10, 4, 14
AT = -30  # first (worst) segment at two o'clock, in Lua degrees (clockwise from 3 o'clock)
RING_START = (AT + 90) % 360  # the same in GSP degrees (clockwise from 12 o'clock)

# AUTHORED DEFAULTS: home_view.c and page_view.c start from these instead of sending
# every property once (each simulator update costs a host frame). Keep them in step:
# every runtime text is empty (the SYSTEMS caption, the title and the line under it too:
# the binder writes them); every ring arc has value 0 at RING_START, except segment slot
# 0 of each ring (value 360, the tick grey); the leader and the badge are hidden; the
# accent arc is not turning; the takeover is hidden with its hold button and subject
# hotspot shown and its waveform bars flat (WAVE_FLAT high at TK_CY - WAVE_FLAT / 2);
# Home is shown and the page layer hidden, the HOME tab selected; on the page layer
# (gen_pages.py) every screen, block, row and group is hidden, every block at y 0, every
# panel body above its clip (y = -maxh), every arc that the binder drives at value 0,
# the bars empty and the scroll at 0.
FOOT_Y = 399

# The setup guide (not part of the approved v3 render; ADR-0023): a title and
# SETUP_LINES short lines centred inside the inner ring, above the chip. Every
# line keeps its ink within GUIDE_R of the centre, clear of the thin inner circle
# and the accent arc (R_IN + 1, 3 px wide). At these baselines Rajdhani Bold has
# room for about 105 px of title (14 px) and 113..131 px per line (12 px), which
# the fixed texts in sentinel_setup.c respect (at most 20 characters).
GUIDE_R = 66
SETUP_LINES = 4
SETUP_TITLE_Y = CY - 40
SETUP_LINE_Y, SETUP_LINE_PITCH = CY - 23, 14
SETUP_W = 2 * GUIDE_R
NAV_Y, NAV_H, NAV_W, NAV_GAP = 420, 44, 64, 8
TABS = [("home", "HOME"), ("systems", "SYSTEMS"), ("alerts", "ALERTS"), ("ready", "READY"), ("more", "MORE")]
LEVELS = ("ok", "warn", "crit", "none")


def chrome(s: Scene) -> None:
    """Top bar (main.lua build_ui): back, title and the LIVE pill."""
    s.add(
        {
            "type": "button",
            "name": "back",
            "x": 28,
            "y": 22,
            "w": 44,
            "h": 44,
            "radius": 12,
            "bg_color": C["card"],
            "border_color": C["line"],
            "border_width": 1,
            "callback": "tap_back",
        }
    )
    s.label(0, 7, 44, "nm", "<", C["ice"], align="center", parent="back")  # as the board centres it
    # The title and the line under it (heading()): SENTINEL / LAB OPS on Home, written by the binder.
    s.label(86, 24, 280, "h", "", C["text"], name="title")
    s.label(87, 46, 280, "lbl", "", C["muted"], name="sub")
    s.add(
        {
            "type": "container",
            "name": "pill",
            "x": 370,
            "y": 28,
            "w": 86,
            "h": 30,
            "radius": 15,
            "bg_color": s.theme("pill_bg", C["none_bg"]),
            "border_color": s.theme("pill_line", C["line"]),
            "border_width": 1,
            "callback": "tap_pill",
        }
    )
    s.add(
        {
            "type": "shape",
            "shape": "circle",
            "x": 12 + BORDER,
            "y": 11 + BORDER,
            "w": 8,
            "h": 8,
            "bg_color": s.theme("pill_dot", C["faint"]),
        },
        "pill",
    )
    s.variants(
        "pill",
        26 + BORDER,
        5 + BORDER,
        58,
        "lbl",
        {"accent": C["accent"], "warn": C["warn"], "crit": C["crit"], "faint": C["faint"]},
        charset=UPPER,
        parent="pill",
    )


def arc(s: Scene, r_outer, thickness, colour, **kw):
    """An arc centred on the rings (CX, CY) unless told otherwise."""
    kw.setdefault("cx", CX)
    kw.setdefault("cy", CY)
    return s.arc(r_outer, thickness, colour, **kw)


def ring_slots(s: Scene, prefix: str, r: int, width: int) -> None:
    """Segments (sentinel_home.lua segments()): each with a faint, wider glow under it
    that shows only for a problem. Unused slots have value 0, which draws nothing;
    slot 0 starts as the full grey ring of a ring without data."""
    for i in range(RING_MAX):
        start = RING_START
        arc(
            s,
            r + (width + GLOW_EXTRA) // 2,
            width + GLOW_EXTRA,
            s.theme(f"{prefix}g{i}", C["crit"]),
            name=f"{prefix}g{i}",
            start=start,
            value=0,
            opacity=46,
        )
        arc(
            s,
            r + width // 2,
            width,
            s.theme(f"{prefix}s{i}", C["tick"]),
            name=f"{prefix}s{i}",
            start=start,
            value=360 if i == 0 else 0,
        )


def ticks(s: Scene) -> None:
    """60 radial strokes around R_TICK, every fifth longer (sentinel_widgets.lua ticks()).
    A 1-degree arc slice of the stroke's length draws each one."""
    for i in range(60):
        major = i % 5 == 0
        half = 6 if major else 3
        arc(s, R_TICK + half, 2 * half, C["faint"] if major else C["tick"], start=i * 6, value=1, sweep=1)


def centre(s: Scene) -> None:
    arc(s, R_IN + 1, 1, C["tick"])
    # The accent arc that turns while the data is live: 110 degrees, starting at 200 (Lua).
    arc(s, R_IN + 1, 3, s.theme("accent", C["faint"]), name="accent", start=(200 + 90) % 360, value=110, sweep=110)
    # SYSTEMS, written by the binder: the setup guide needs the space.
    s.label(140, CY - 60, 200, "lbl", "", C["muted"], name="caption", align="center", charset=UPPER)
    s.variants("big", 90, CY - 45, 300, "hg", {"live": C["text"], "dim": C["muted"]}, align="center", charset=DIGITS)
    s.variants("of", 90, CY + 17, 300, "lbl", {"live": C["ice"], "dim": C["muted"]}, align="center", charset=UPPER)
    # The chip paints over the rings; a styled container wins taps over the earlier
    # ring hotspot, so it carries the chip's callback too (chip_hot keeps the margin).
    s.add(
        {
            "type": "container",
            "name": "chip",
            "x": CX - 78,
            "y": CY + 38,
            "w": 156,
            "h": 24,
            "radius": 4,
            "bg_color": s.theme("chip_bg", C["none_bg"]),
            "border_color": s.theme("chip_line", C["line"]),
            "border_width": 1,
            "callback": "tap_chip",
        }
    )
    chip_colours = {"ok": C["accent_text"], "warn": C["warn"], "crit": C["crit"], "none": C["none"]}
    s.variants(
        "chip", 0, (24 - FONT["lbl"][2]) // 2, 156, "lbl", chip_colours, align="center", charset=UPPER, parent="chip"
    )


def setup_guide(s: Scene) -> None:
    """What to do while the board is set up (sentinel_setup.c): a title, then lines in
    the muted grey or, for a setting's name or the server, the accent."""
    left = CX - SETUP_W // 2
    s.label(left, SETUP_TITLE_Y, SETUP_W, "lbl", "", C["text"], name="setup_title", align="center", charset=UPPER)
    for i in range(SETUP_LINES):
        s.variants(
            f"setup{i}",
            left,
            SETUP_LINE_Y + i * SETUP_LINE_PITCH,
            SETUP_W,
            "xs",
            {"muted": C["muted"], "accent": C["accent"]},
            align="center",
        )


def leader(s: Scene) -> None:
    """The leader from the host ring to the callout. GSP containers take the taps over
    them, and shapes cannot be hidden, so this hideable group is painted before the
    ring hotspot (which stays on top for taps) rather than after the rings as in Lua."""
    a = math.radians(AT)
    px = math.floor(CX + (R_HOST + 9) * math.cos(a) + 0.5)
    py = math.floor(CY + (R_HOST + 9) * math.sin(a) + 0.5)
    top = HOME_Y + 54
    lead = s.theme("lead", C["crit"])
    s.add(
        {
            "type": "container",
            "name": "leader",
            "x": px - 4,
            "y": top - 2,
            "w": 456 - (px - 4) + 1,
            "h": py + 4 - (top - 2),
            "bind": "leader",
            "bind_target": "visible",
            "hidden": True,
        }
    )
    s.add(
        {
            "type": "shape",
            "shape": "line",
            "line_direction": "bl_tr",
            "x": 4,
            "y": 2,
            "w": 24,
            "h": py - top,
            "border_color": lead,
            "border_width": 2,
        },
        "leader",
    )
    s.add(
        {
            "type": "shape",
            "shape": "line",
            "line_direction": "horizontal",
            "x": 28,
            "y": 0,
            "w": 456 - px - 24 + 1,
            "h": 4,
            "border_color": lead,
            "border_width": 2,
        },
        "leader",
    )
    s.add(
        {"type": "shape", "shape": "circle", "x": 0, "y": py - 4 - (top - 2), "w": 8, "h": 8, "bg_color": lead},
        "leader",
    )


def callout(s: Scene) -> None:
    """The worst system at two o'clock, its name and reason."""
    s.hotspot("callout_hot", 196, HOME_Y, 260, 56, "tap_callout")
    s.variants(
        "name",
        0,
        0,
        260,
        "nm",
        {"crit": LEVEL_TEXT["crit"], "warn": LEVEL_TEXT["warn"], "none": LEVEL_TEXT["none"]},
        align="right",
        parent="callout_hot",
    )
    # fit(cfg_error, 400, "sm"): the reason may run left of the hotspot (no clipping).
    s.label(260 - 400, 26, 400, "sm", "", C["crit_pale"], name="detail", align="right", parent="callout_hot")


def readouts(s: Scene) -> None:
    s.label(36, HOME_Y + 2, 200, "lbl", "VOICE ALERTS", C["muted"])
    s.variants("voice", 36, HOME_Y + 20, 200, "lbl", {"on": C["accent"], "off": C["faint"]}, charset=UPPER)
    for i, (key, title, callback) in enumerate(
        [("hosts", "HOSTS", "tap_hosts"), ("services", "SERVICES", "tap_services"), ("ready", "READY", "tap_ready")]
    ):
        hot = f"{key}_hot"
        s.hotspot(hot, CX + (i - 1) * 140 - 60, HOME_Y + 276, 120, 50, callback)
        s.label(0, 4, 120, "lbl", title, C["muted"], align="center", parent=hot)
        s.variants(key, 0, 22, 120, "n", LEVEL_TEXT, align="center", charset=DIGITS, parent=hot)


def footer_and_nav(s: Scene) -> None:
    # Notices (main.lua set_notice) add the muted grey (an action under way) and ok ("Acknowledged").
    s.variants(
        "foot",
        30,
        FOOT_Y,
        420,
        "xs",
        {"faint": C["faint"], "warn": C["warn"], "crit": C["crit"], "muted": C["muted"], "ok": C["ok"]},
    )
    left = (SCREEN - (len(TABS) * NAV_W + (len(TABS) - 1) * NAV_GAP)) // 2
    for i, (key, title) in enumerate(TABS):
        # The selected tab (TAB_OF) is drawn in the accent; the binder moves the selection.
        on = key == "home"
        tint = C["accent_text"] if on else C["steel"]
        tab = f"nav_{key}"
        s.add(
            {
                "type": "button",
                "name": tab,
                "x": left + i * (NAV_W + NAV_GAP),
                "y": NAV_Y,
                "w": NAV_W,
                "h": NAV_H,
                "radius": 10,
                "bg_color": C["accent_bg"] if on else C["card"],
                "bind": tab,
                "bind_target": "color",
                "callback": f"tap_{tab}",
            }
        )
        # The border: the accent when selected, else the line (overlays: a theme each is too dear).
        for look, colour in (("on", C["accent"]), ("off", C["line"])):
            s.add(
                {
                    "type": "container",
                    "name": f"{tab}_b{look}",
                    "x": 0,
                    "y": 0,
                    "w": NAV_W,
                    "h": NAV_H,
                    "radius": 10,
                    "bg_color": "#00000000",
                    "border_color": colour,
                    "border_width": 1,
                    "bind": f"{tab}_b{look}",
                    "bind_target": "visible",
                    **({} if (look == "on") == on else {"hidden": True}),
                },
                tab,
            )
        s.add(
            {
                "type": "image",
                "name": f"{tab}_icon",
                "x": 20 + BORDER,
                "y": 2 + BORDER,
                "w": 22,
                "h": 22,
                "image": f"icons/{key}.svg",
                "tint": tint,
            },
            tab,
        )
        ink = s.label(0, 26 + BORDER, NAV_W, "xs", title, tint, align="center", parent=tab)
        ink.update({"name": f"{tab}_ink", "bind": f"{tab}_ink", "bind_target": "color", "font_charset": title})
        if key == "alerts":
            # The badge takes the taps over it, so it opens Alerts like its tab.
            s.add(
                {
                    "type": "container",
                    "name": "badge",
                    "x": 40 + BORDER,
                    "y": 2 + BORDER,
                    "w": 18,
                    "h": 16,
                    "radius": 8,
                    "bg_color": s.theme("badge", C["crit"]),
                    "bind": "badge",
                    "bind_target": "visible",
                    "hidden": True,
                    "callback": f"tap_{tab}",
                },
                tab,
            )
            s.label(
                0,
                (16 - FONT["xs"][2]) // 2 + 1,
                18,
                "xs",
                "",
                C["white"],
                name="badge_n",
                align="center",
                charset=DIGITS,
                parent="badge",
            )


# The takeover (sentinel_alert.lua T.build): while a critical alert is spoken, and
# for 45 s after, it covers Home. Coordinates are the Lua ones (the layer is the
# whole screen). Its root takes every tap that its controls do not (GSP 1.5.1 lets a
# tap through a styled container without a callback), so Home cannot be reached
# under it; its controls are styled (a transparent one for the subject) because a
# style-less hotspot loses taps to Home's earlier ones.
TK_CY = 176
TK_CAPTION_PITCH = 24  # the caption's second line (09-takeover.png)
TK_CAPTION_X = 20  # authored left edge of the caption lines
WAVE_BARS, WAVE_X, WAVE_PITCH, WAVE_W, WAVE_FLAT, WAVE_MAX = 16, 176, 8, 4, 4, 72
WAVE_RED = 7  # the eighth bar is red (i == 8 in Lua)
HOLD = (56, 384, 268, 54)
LATER = (334, 384, 90, 54)


def button_text(s: Scene, parent: str, w: int, h: int, text: str, colour: str, *, name=None, charset=None) -> None:
    """Text centred in a button as LVGL centres a button's label."""
    s.label(
        0, (h - FONT["nm"][2]) // 2, w, "nm", text, colour, name=name, align="center", charset=charset, parent=parent
    )


def takeover(s: Scene) -> None:
    s.add(
        {
            "type": "container",
            "name": "takeover",
            "x": 0,
            "y": 0,
            "w": SCREEN,
            "h": SCREEN,
            "bg_color": C["bg"],
            "bind": "takeover",
            "bind_target": "visible",
            "hidden": True,
            "callback": "tap_takeover",
        }
    )
    s.add(
        {
            "type": "container",
            "x": 0,
            "y": 0,
            "w": SCREEN,
            "h": SCREEN,
            "radius": 56,
            "bg_color": C["bg"],
            "border_color": C["crit"],
            "border_width": 2,
            "callback": "tap_takeover",
        },
        "takeover",
    )
    s.add({"type": "shape", "shape": "circle", "x": 40, "y": 33, "w": 9, "h": 9, "bg_color": C["crit"]}, "takeover")
    s.label(56, 27, 300, "lbl", "", C["crit_pale"], name="tk_state", charset=UPPER, parent="takeover")
    # Rings: two faint outer circles, the glow band and the ring itself.
    for r, width, opacity in ((122, 1, 40), (104, 1, 80), (86, 14, 30), (86, 3, None)):
        arc(s, r + width // 2, width, C["crit"], opacity=opacity, cx=CX, cy=TK_CY, parent="takeover")
    # 48 ticks around r = 70, every fourth longer (W.ticks(layer, 240, CY, 70, 48, 4)).
    for i in range(48):
        major = i % 4 == 0
        half = 6 if major else 3
        angle = i * 360 / 48
        start, sweep = (int(angle) - 1, 2) if major else (int(angle), 1)
        arc(
            s,
            70 + half,
            2 * half,
            C["faint"] if major else C["tick"],
            start=start % 360,
            value=sweep,
            sweep=sweep,
            cx=CX,
            cy=TK_CY,
            parent="takeover",
        )
    # The waveform: bars whose height and top the binder animates while Sentinel speaks.
    for i in range(WAVE_BARS):
        s.add(
            {
                "type": "container",
                "name": f"wave{i}",
                "x": WAVE_X + i * WAVE_PITCH,
                "y": {"default": TK_CY - WAVE_FLAT // 2, "min": TK_CY - WAVE_MAX // 2, "max": TK_CY - WAVE_FLAT // 2},
                "w": WAVE_W,
                "h": {"default": WAVE_FLAT, "min": WAVE_FLAT, "max": WAVE_MAX},
                "radius": 2,
                "bg_color": C["crit_text"] if i == WAVE_RED else C["accent_text"],
            },
            "takeover",
        )
    # The subject opens the incident: a transparent, styled hotspot under the texts.
    s.add(
        {
            "type": "container",
            "name": "tk_open",
            "x": 40,
            "y": 272,
            "w": 400,
            "h": 50,
            "bg_color": C["bg"],
            "bg_opacity": 0,
            "bind": "tk_open",
            "bind_target": "visible",
            "callback": "tap_subject",
        },
        "takeover",
    )
    s.label(
        40, 276, 400, "lbl", "", C["crit_pale"], name="tk_heading", align="center", charset=UPPER, parent="takeover"
    )
    s.label(20, 296, 440, "n", "", C["crit"], name="tk_subject", align="center", parent="takeover")
    # The sentence: lines left-aligned in a block centred as a whole (an LVGL label sized to its
    # text); the binder moves both lines to the block's left edge (x, from caption_font.h).
    for i in range(2):
        obj = s.label(
            TK_CAPTION_X,
            326 + i * TK_CAPTION_PITCH,
            SCREEN - 2 * TK_CAPTION_X,
            "sm",
            "",
            C["muted"],
            name=f"tk_caption{i}",
            parent="takeover",
        )
        obj["x"] = {"default": TK_CAPTION_X, "min": 0, "max": SCREEN // 2}
    x, y, w, h = HOLD
    s.add(
        {
            "type": "container",
            "name": "tk_hold",
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "radius": 10,
            "bg_color": C["crit_bg"],
            "border_color": C["crit"],
            "border_width": 1,
            "bind": "tk_hold",
            "bind_target": "visible",
            "events": [{"event": "long", "action": "call", "target_name": "hold_ack"}],
        },
        "takeover",
    )
    button_text(s, "tk_hold", w, h, "HOLD TO ACKNOWLEDGE", C["alert_text"])
    x, y, w, h = LATER
    s.add(
        {
            "type": "container",
            "name": "tk_later",
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "radius": 9,
            "bg_color": C["card2"],
            "border_color": C["line"],
            "border_width": 1,
            "callback": "tap_later",
        },
        "takeover",
    )
    button_text(s, "tk_later", w, h, "", C["ice"], name="tk_close", charset=UPPER)


def build() -> dict:
    s = Scene()
    chrome(s)
    # Home's own objects in one group, hidden while another screen shows (one scene: see gen_pages.py).
    s.add(
        {
            "type": "container",
            "name": "home",
            "x": 0,
            "y": 0,
            "w": SCREEN,
            "h": SCREEN,
            "bind": "home",
            "bind_target": "visible",
        }
    )
    with s.within("home"):
        leader(s)
        # GSP 1.5.1 gives a tap to the earliest of overlapping style-less hotspots, so
        # the callout's and the chip's come before the ring's (Lua: later wins).
        callout(s)
        s.hotspot("chip_hot", CX - 80, CY + 34, 160, 32, "tap_chip")
        s.hotspot("ring_hot", CX - 128, CY - 120, 256, 236, "tap_ring")
        ring_slots(s, "h", R_HOST, HOST_W)
        ring_slots(s, "s", R_SVC, SVC_W)
        ticks(s)
        centre(s)
        setup_guide(s)
        readouts(s)
    gen_pages.pages(s)  # the other screens, hidden
    footer_and_nav(s)
    takeover(s)  # last: it paints over every screen
    return {
        "screen": "home",
        "w": SCREEN,
        "h": SCREEN,
        "screen_bg": C["bg"],
        "font": "fonts/rajdhani-semibold.ttf",
        "default_font_size": 18,
        "swipe": False,
        "themes": s.themes,
        "objects": s.objects,
    }


def advances(face: str) -> list[int]:
    """Advance widths of ' '..'~' in font units (the TTF's hmtx through its format 4 cmap) and units per em."""
    data = (UI_DIR / "fonts" / f"{face}.ttf").read_bytes()
    tables = {}
    for i in range(struct.unpack(">H", data[4:6])[0]):
        tag, _, offset, _ = struct.unpack(">4sIII", data[12 + 16 * i : 28 + 16 * i])
        tables[tag.decode("ascii")] = offset
    units = struct.unpack(">H", data[tables["head"] + 18 : tables["head"] + 20])[0]
    metrics = struct.unpack(">H", data[tables["hhea"] + 34 : tables["hhea"] + 36])[0]
    cmap = tables["cmap"]
    sub = None
    for i in range(struct.unpack(">H", data[cmap + 2 : cmap + 4])[0]):
        platform, encoding, offset = struct.unpack(">HHI", data[cmap + 4 + 8 * i : cmap + 12 + 8 * i])
        if (platform, encoding) == (3, 1) and struct.unpack(">H", data[cmap + offset : cmap + offset + 2])[0] == 4:
            sub = cmap + offset
    if sub is None:
        raise SystemExit(f"{face}: no Unicode BMP (format 4) cmap")
    seg2 = struct.unpack(">H", data[sub + 6 : sub + 8])[0]
    ends = struct.unpack(f">{seg2 // 2}H", data[sub + 14 : sub + 14 + seg2])
    starts = struct.unpack(f">{seg2 // 2}H", data[sub + 16 + seg2 : sub + 16 + 2 * seg2])
    deltas = struct.unpack(f">{seg2 // 2}h", data[sub + 16 + 2 * seg2 : sub + 16 + 3 * seg2])
    range_at = sub + 16 + 3 * seg2
    ranges = struct.unpack(f">{seg2 // 2}H", data[range_at : range_at + seg2])

    def glyph(code: int) -> int:
        for i, (start, end) in enumerate(zip(starts, ends)):
            if start <= code <= end:
                if ranges[i] == 0:
                    return (code + deltas[i]) & 0xFFFF
                at = range_at + 2 * i + ranges[i] + 2 * (code - start)
                g = struct.unpack(">H", data[at : at + 2])[0]
                return (g + deltas[i]) & 0xFFFF if g else 0
        return 0

    def advance(g: int) -> int:
        at = tables["hmtx"] + 4 * min(g, metrics - 1)
        return struct.unpack(">H", data[at : at + 2])[0]

    return [advance(glyph(c)) for c in range(32, 127)], units


def caption_font() -> str:
    """The caption face's advances at its size, in 1/64 px, for home_view.c."""
    face, size = FONT["sm"][0], FONT["sm"][1]
    widths, units = advances(face)
    values = [round(w * size * 64 / units) for w in widths]
    rows = [", ".join(str(v) for v in values[i : i + 12]) for i in range(0, len(values), 12)]
    body = ",\n    ".join(rows)
    return f"""// SPDX-License-Identifier: Apache-2.0
#pragma once

/* Generated by ui/gen_home.py from ui/fonts/{face}.ttf at {size} px: do not edit.
 * Advance widths of ' '..'~' in 1/64 px, for the takeover caption (role "sm"). */

#include <stdint.h>

#define CAPTION_ADVANCE_FIRST ' '
#define CAPTION_ADVANCE_LAST '~'
#define CAPTION_ADVANCE_SHIFT 6

static const uint16_t CAPTION_ADVANCE[CAPTION_ADVANCE_LAST - CAPTION_ADVANCE_FIRST + 1] = {{
    {body},
}};
"""


def render() -> str:
    return json.dumps(build(), indent=1) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if ui/main.json or caption_font.h is stale")
    args = parser.parse_args()
    outputs = {SCENE: render(), CAPTION_FONT: caption_font(), PAGE_SCENE: gen_pages.header()}
    if args.check:
        stale = [
            path for path, text in outputs.items() if not path.is_file() or path.read_text(encoding="utf-8") != text
        ]
        for path in stale:
            print(f"{path} is stale: run python {Path(__file__).name}", file=sys.stderr)
        return 1 if stale else 0
    for path, text in outputs.items():
        path.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
