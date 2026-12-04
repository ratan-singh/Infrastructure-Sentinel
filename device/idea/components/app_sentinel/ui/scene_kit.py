"""Shared authoring helpers for ui/gen_home.py and ui/gen_pages.py: the palette, the font
roles and the Scene builder. Colours come only from ../private/sentinel_palette.h."""

from __future__ import annotations

import re
from pathlib import Path

UI_DIR = Path(__file__).resolve().parent
PALETTE = UI_DIR.parent / "private" / "sentinel_palette.h"

SCREEN = 480

# Fonts (sentinel_base.lua FONT): role -> face, size, line height, baseline shift.
# The line height is the face's ascent + descent at that size; a GSP label centres
# one line in its box by the font's metrics, so a box of that height at the Lua y
# places text almost like the board's LVGL label. The shift (px) closes the rest,
# measured against the owner-approved renders (01-home.png .. 08-more.png).
FONT = {
    "xs": ("rajdhani-bold", 12, 17, -1),
    "lbl": ("rajdhani-bold", 14, 19, -1),
    "sm": ("rajdhani-semibold", 16, 21, 1),
    "md": ("rajdhani-semibold", 18, 24, 0),
    "nm": ("rajdhani-bold", 20, 26, 1),
    "h": ("sentinel-display-bold", 15, 20, 0),
    "n": ("sentinel-display-bold", 20, 26, 1),
    "nl": ("sentinel-display-bold", 28, 36, 1),
    "hg": ("sentinel-display-bold", 52, 66, 3),
}
# The renders stack wrapped lines at the CSS line height of each size (board_preview.py).
LINE_PITCH = {12: 16.8, 14: 19.6, 15: 21.0, 16: 24.0, 18: 25.2, 20: 29.0, 28: 39.2, 52: 72.8}
# LVGL places a child inside its parent's border: Lua coordinates in a bordered
# control (pill, tabs, cards) are 1 px further in than the same numbers in GSP.
BORDER = 1

ASCII = "".join(chr(c) for c in range(32, 127))
DISPLAY_ASCII = ASCII.replace("^", "")  # the Sentinel Display subset has no caret
UPPER = " -/0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
DIGITS = " -/0123456789"  # the space too: GSP draws an empty text with it


def palette() -> dict[str, str]:
    colours = {}
    for match in re.finditer(r"#define SENTINEL_C_(\w+) 0x([0-9a-fA-F]{6})\b", PALETTE.read_text(encoding="utf-8")):
        colours[match.group(1).lower()] = "#" + match.group(2).lower()
    if not colours:
        raise SystemExit(f"no colours found in {PALETTE}")
    return colours


C = palette()
LEVEL_COLOR = {"ok": C["ok"], "warn": C["warn"], "crit": C["crit"], "none": C["none"]}
LEVEL_TEXT = {"ok": C["text"], "warn": C["warn_text"], "crit": C["crit_text"], "none": C["muted"]}


class Scene:
    def __init__(self) -> None:
        self.objects: list[dict] = []
        self.themes: dict[str, dict] = {}
        self.parents: list[str] = []  # default parent stack (group())

    def add(self, obj: dict, parent: str | None = None) -> dict:
        if parent is None and self.parents:
            parent = self.parents[-1]
        if parent is None:
            obj = {"type": obj.pop("type"), "parent": -1, **obj}
        else:
            obj = {"type": obj.pop("type"), "parent_name": parent, **obj}
        self.objects.append(obj)
        return obj

    def theme(self, name: str, default: str) -> dict:
        self.themes[name] = {"type": "color", "default": default, "dynamic": True}
        return {"theme": name}

    def label(self, x, y, w, role, text, color, *, name=None, align="left", charset=None, parent=None):
        face, size, line_h, shift = FONT[role]
        obj = {
            "type": "label",
            "x": x,
            "y": y + shift,
            "w": w,
            "h": line_h,
            "text": text,
            "font": f"fonts/{face}.ttf",
            "font_size": size,
            "fg_color": color,
            "text_align": align,
        }
        if name is not None:
            default = DISPLAY_ASCII if face == "sentinel-display-bold" else ASCII
            obj = {"name": name, **obj, "bind": name, "font_charset": charset or default}
        return self.add(obj, parent)

    def variants(self, base, x, y, w, role, colours, *, align="left", charset=None, parent=None):
        """One text-bound label per colour: GSP 1.5 cannot recolour a text-bound
        label, so the controller writes the text into the variant of the wanted
        colour and empties the others. All start empty (see AUTHORED DEFAULTS)."""
        for key, colour in colours.items():
            self.label(x, y, w, role, "", colour, name=f"{base}_{key}", align=align, charset=charset, parent=parent)

    def arc(
        self,
        r_outer,
        thickness,
        colour,
        *,
        name=None,
        start=0,
        value=360,
        sweep=360,
        opacity=None,
        cx=240,
        cy=228,
        parent=None,
        maximum=None,
        dynamic_start=True,
    ):
        obj = {
            "type": "arc",
            "x": cx - r_outer,
            "y": cy - r_outer,
            "w": 2 * r_outer,
            "h": 2 * r_outer,
            "min": 0,
            "max": maximum if maximum is not None else max(sweep, 1),
            "value": value,
            "start_angle": start,
            "sweep": sweep,
            "thickness": thickness,
            "fg_color": colour,
            "bg_color": "#00000000",
            "interactive": False,
        }
        if name is not None and dynamic_start:
            # A dynamic start angle costs a component instance (256 in all, Home takes 97).
            obj = {"name": name, **obj, "start_angle": {"default": start, "min": 0, "max": 359}}
        elif name is not None:
            obj = {"name": name, **obj}
        if opacity is not None:
            obj["opacity"] = opacity
        return self.add(obj, parent)

    def hotspot(self, name, x, y, w, h, callback, parent=None):
        return self.add(
            {"type": "container", "name": name, "x": x, "y": y, "w": w, "h": h, "callback": callback}, parent
        )

    class _Group:
        def __init__(self, scene: Scene, name: str) -> None:
            self.scene, self.name = scene, name

        def __enter__(self) -> str:
            self.scene.parents.append(self.name)
            return self.name

        def __exit__(self, *exc) -> None:
            self.scene.parents.pop()

    def within(self, name: str) -> Scene._Group:
        """Objects added inside `with scene.within(name):` default to that parent."""
        return Scene._Group(self, name)
