"""The console screens behind Home (ADR-0022), authored into the same GSP scene as Home.

Geometry is sentinel_lab.lua / sentinel_ops.lua / sentinel_widgets.lua, laid out as the
owner-approved renders lay it out (board_preview.py: a flex column with 10 px gaps,
CSS line heights). The Mosaico GSP bundle holds one scene, so every screen is a hidden
group inside one clipped viewport (the body, 24..456 x 106..396) and the binder
(page_view.c) shows one, places its blocks (each a group with a dynamic `y`) like the
Lua flex column, and scrolls the whole column by moving one container.

GSP 1.5.1 constraints shape the primitives here (see the README):
- a container's dynamic `h` repaints badly and its border ignores it, so nothing here
  changes size: a panel whose height depends on the data is a bordered rectangle as tall
  as the panel can get, clipped by a container below its rounded top and moved so that
  its bottom edge is the panel's bottom edge, under a fixed cap with the rounded top;
- a text-bound label cannot change colour: one label per colour (`variants`);
- static labels and container fills can: dynamic themes;
- shapes cannot be hidden: groups (or an arc's value 0) hide things;
- bars are a fill sliding inside a clipping container.

Everything that the binder drives is listed in the generated private/page_scene.h, so
the C side never spells a generated name by hand.
"""

from __future__ import annotations

from scene_kit import ASCII, BORDER, FONT, LINE_PITCH, UPPER, C, Scene

CW, IN = 432, 12  # content width and padding inside a panel (B.CW, B.IN)
VIEW_X, VIEW_Y, VIEW_H = 24, 106, 290  # the body (B.X0, B.BODY_Y, B.BODY_H)
STRIP_Y, STRIP_H = 74, 26
SCROLL_H = 2600  # the tallest column a screen can need
GAP = 10  # flex gap between blocks in the renders
MD_PITCH = LINE_PITCH[18]

# Slot counts: the server's own bounds (console.py) or the Lua screens' limits.
SYSTEM_ROWS = 15  # per list (list_panel)
GAUGES, REASONS, FACT_ROWS, CELLS, OBS_LINES, JENKINS_LINES = 4, 3, 8, 24, 5, 12
OPEN_CARDS, RESOLVED_ROWS, TIMELINE, FIX_LINES, AI_LINES, EVIDENCE_LINES = 15, 5, 5, 3, 6, 10
PROFILE_ROWS, SEGMENTS, REQUIREMENTS = 8, 14, 14
MSG_LINES, PROBLEM_LINES = 3, 3

# Colour variants of text-bound labels, in the order of the C enums in page_scene.h.
PALETTES = {
    "strip": {"muted": C["muted"], "warn": C["warn_text"], "crit": C["crit_text"], "alert": C["alert_text"]},
    "msg": {"muted": C["muted"], "warn": C["warn"], "crit": C["crit"]},
    "emph": {"text": C["text"], "warn": C["warn_text"], "crit": C["crit_text"]},
    "sub": {"muted": C["muted"], "warn": C["warn_text"], "crit": C["crit_text"]},
    "right": {"faint": C["faint"], "warn": C["warn"], "crit": C["crit"]},
    "chip": {"ok": C["accent_text"], "warn": C["warn"], "crit": C["crit"], "none": C["none"]},
    "lvltext": {"ok": C["text"], "warn": C["warn_text"], "crit": C["crit_text"], "none": C["muted"]},
    "word": {"ok": C["text"], "warn": C["warn"], "crit": C["crit"], "none": C["none"]},
    "rtext": {"warn": C["warn_text"], "crit": C["crit_text"]},
    "rcolor": {"warn": C["warn"], "crit": C["crit"]},
    "faintwarn": {"faint": C["faint"], "warn": C["warn"]},
    "mutedwarn": {"muted": C["muted"], "warn": C["warn"]},
    "live": {"live": C["text"], "dim": C["muted"]},
    "otitle": {"crit": C["crit_text"], "warn": C["warn_text"], "none": C["muted"]},
    "gauge": {"crit": C["crit"], "warn": C["warn"], "none": C["faint"]},
    "verdict": {"ok": C["accent"], "warn": C["warn"], "crit": C["crit"], "none": C["none"]},
    "short": {"ok": C["accent"], "warn": C["warn"], "crit": C["crit"], "none": C["faint"]},
    "strong": {"strong": C["accent_text"], "muted": C["muted"]},
    "server": {"ok": C["text"], "crit": C["crit"]},
}

SCREENS = ["sy", "sd", "al", "in", "rd", "pf", "mo"]  # order of sentinel_view_t after Home (system = sd)


class Tables:
    """C tables of generated setters for private/page_scene.h."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def define(self, name: str, value) -> None:
        self.lines.append(f"#define {name} {value}")

    def table(self, ctype: str, name: str, values) -> None:
        struct = ctype.endswith("_t")  # the innermost list is one struct's initializer

        def depth(v) -> int:
            return 1 + depth(v[0]) if isinstance(v, list) and v else 0

        def dims(v, levels: int) -> str:
            return f"[{len(v)}]" + (dims(v[0], levels - 1) if levels > 1 else "")

        def body(v, indent: int) -> str:
            if v and isinstance(v[0], list):
                inner = ",\n".join(" " * (indent + 4) + body(x, indent + 4).lstrip() for x in v)
                return "{\n" + inner + ",\n" + " " * indent + "}"
            return "{" + ", ".join(v) + "}"

        levels = depth(values) - (1 if struct else 0)
        self.lines.append(f"static const {ctype} {name}{dims(values, levels)} = {body(values, 0)};")


T = Tables()


def text_fn(name: str) -> str:
    return f"gsp_home_{name}_set_text"


def vis_fn(name: str) -> str:
    return f"gsp_home_{name}_set_visible"


def y_fn(name: str) -> str:
    return f"gsp_home_{name}_set_y"


def x_fn(name: str) -> str:
    return f"gsp_home_{name}_set_x"


def value_fn(name: str) -> str:
    return f"gsp_home_{name}_set_value"


def start_fn(name: str) -> str:
    return f"gsp_home_{name}_set_start_angle"


def theme_fn(name: str) -> str:
    return f"gsp_home_theme_set_{name}_rgb888"


def color_fn(name: str) -> str:
    """A container's fill or a static label's colour, through its colour bind."""
    return f"gsp_home_{name}_set_color_rgb888"


def tap_fn(callback: str) -> str:
    return f"gsp_home_event_is_{callback}"


def variant_fns(base: str, palette: str) -> list[str]:
    return [text_fn(f"{base}_{key}") for key in PALETTES[palette]]


# Primitives ----------------------------------------------------------------------------------


def block(s: Scene, name: str, h: int) -> str:
    """A block of a screen's column: hidden until placed, at a dynamic `y` in the column."""
    s.add(
        {
            "type": "container",
            "name": name,
            "x": 0,
            "y": {"default": 0, "min": 0, "max": SCROLL_H},
            "w": CW,
            "h": h,
            "bind": name,
            "bind_target": "visible",
            "hidden": True,
        }
    )
    return name


def group(s: Scene, name: str, x: int, y, w: int, h: int, parent=None, hidden=True) -> str:
    """A hideable group (shapes and arcs cannot be hidden themselves)."""
    obj = {"type": "container", "name": name, "x": x, "y": y, "w": w, "h": h, "bind": name, "bind_target": "visible"}
    if hidden:
        obj["hidden"] = True
    s.add(obj, parent)
    return name


def card(
    s: Scene,
    x,
    y,
    w,
    h,
    *,
    bg=None,
    line=None,
    radius=10,
    name=None,
    callback=None,
    events=None,
    parent=None,
    fill_bind=False,
    hidden=None,
):
    """A fixed panel: background and 1 px border (literal colours or theme refs). fill_bind: its
    background follows a colour bind (named after the panel); hidden: a visibility bind instead."""
    obj = {
        "type": "container",
        "x": x,
        "y": y,
        "w": w,
        "h": h,
        "radius": radius,
        "bg_color": bg or C["card"],
        "border_color": line or C["line"],
        "border_width": 1,
    }
    if name is not None:
        obj = {"name": name, **obj}
    if fill_bind:
        obj.update({"bind": name, "bind_target": "color"})
    elif hidden is not None:
        obj.update({"bind": name, "bind_target": "visible", "hidden": hidden})
    if callback is not None:
        obj["callback"] = callback
    if events is not None:
        obj["events"] = events
    s.add(obj, parent)
    return obj


def borders(s: Scene, name: str, w: int, h: int, radius: int, colours: dict[str, str], shown: str, parent: str) -> str:
    """A border whose colour changes: one border-only overlay per colour, the binder shows one
    (a border colour needs a theme otherwise, and themes are few). Taps pass through them."""
    for key, colour in colours.items():
        s.add(
            {
                "type": "container",
                "name": f"{name}_b{key}",
                "x": 0,
                "y": 0,
                "w": w,
                "h": h,
                "radius": radius,
                "bg_color": "#00000000",
                "border_color": colour,
                "border_width": 1,
                "bind": f"{name}_b{key}",
                "bind_target": "visible",
                **({} if key == shown else {"hidden": True}),
            },
            parent,
        )
    return name


def border_fns(name: str, colours: dict[str, str]) -> list[str]:
    return [vis_fn(f"{name}_b{key}") for key in colours]


def fill(s: Scene, name, x, y, w, h, colour, *, radius=0, parent=None) -> str:
    """A rectangle (or dot) whose colour the binder sets through its colour bind."""
    s.add(
        {
            "type": "container",
            "name": name,
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "radius": radius,
            "bg_color": colour,
            "bind": name,
            "bind_target": "color",
        },
        parent,
    )
    return name


def vcard(s: Scene, name: str, maxh: int, *, bg=None, line=None, radius=10, x=0, y=0, w=CW, parent=None) -> str:
    """A panel whose height follows the data (see the module notes): returns the name whose `y`
    the binder sets to (height - radius - maxh)."""
    body = f"{name}_clip"
    s.add(
        {"type": "container", "name": body, "x": x, "y": y + radius, "w": w, "h": maxh, "clip_children": True},
        parent,
    )
    s.add(
        {
            "type": "container",
            "name": f"{name}_r",
            "x": 0,
            "y": {"default": -maxh, "min": -maxh, "max": 0},
            "w": w,
            "h": maxh,
            "radius": radius,
            "bg_color": bg or C["card"],
            "border_color": line or C["line"],
            "border_width": 1,
        },
        body,
    )
    cap = f"{name}_cap"
    s.add({"type": "container", "name": cap, "x": x, "y": y, "w": w, "h": radius + 2, "clip_children": True}, parent)
    s.add(
        {
            "type": "container",
            "x": 0,
            "y": 0,
            "w": w,
            "h": 2 * radius + 4,
            "radius": radius,
            "bg_color": bg or C["card"],
            "border_color": line or C["line"],
            "border_width": 1,
        },
        cap,
    )
    return f"{name}_r"


def text(s: Scene, x, y, w, role, value, colour, *, align="left", parent=None):
    """A static label at Lua coordinates inside a bordered panel."""
    return s.label(x + BORDER, y + BORDER, w, role, value, colour, align=align, parent=parent)


def dyn(s: Scene, name, x, y, w, role, colour, *, align="left", charset=None, parent=None, inset=BORDER) -> str:
    s.label(x + inset, y + inset, w, role, "", colour, name=name, align=align, charset=charset, parent=parent)
    return name


def var(s: Scene, base, x, y, w, role, palette, *, align="left", charset=None, parent=None, inset=BORDER) -> str:
    s.variants(base, x + inset, y + inset, w, role, PALETTES[palette], align=align, charset=charset, parent=parent)
    return base


def right_box(panel_w: int, inset: int, w: int) -> int:
    """x of a right-aligned label box whose right edge is `inset` inside a bordered panel."""
    return panel_w - 2 * BORDER - inset - w


def arc(
    s: Scene,
    cx,
    cy,
    r_outer,
    thickness,
    colour,
    *,
    name=None,
    start=0,
    sweep=360,
    value=None,
    maximum=None,
    opacity=None,
    parent=None,
    dynamic_start=False,
):
    """An arc; its start angle is dynamic only when asked (each one costs a component instance)."""
    return s.arc(
        r_outer,
        thickness,
        colour,
        name=name,
        start=start,
        sweep=sweep,
        value=sweep if value is None else value,
        maximum=maximum,
        opacity=opacity,
        cx=cx,
        cy=cy,
        parent=parent,
        dynamic_start=dynamic_start,
    )


RING_VARIANTS = ("oice", "ofaint", "fwarn", "fcrit")


def status_ring(s: Scene, base: str, x: int, y: int, parent: str) -> None:
    """status_ring(parent, x, y): healthy is an open ring (ice, or faint without data), a problem a
    full ring with a dot in its level's colour. Named arcs are scarce (each is a component
    instance) and an arc's colour needs a theme, so each look is a hidden group of fixed arcs."""
    cx, cy = x + 11, y + 11
    for key, colour, full in (
        ("oice", C["ice"], False),
        ("ofaint", C["faint"], False),
        ("fwarn", C["warn"], True),
        ("fcrit", C["crit"], True),
    ):
        g = group(s, f"{base}_{key}", x, y, 22, 22, parent=parent)
        if full:
            arc(s, 11, 11, 9, 2, colour, parent=g)
            s.add({"type": "container", "x": 8, "y": 8, "w": 7, "h": 7, "radius": 4, "bg_color": colour}, g)
        else:
            arc(s, 11, 11, 9, 2, colour, start=10, sweep=330, parent=g)
    del cx, cy


def status_ring_fns(base: str) -> list[str]:
    """page_ring_t: the visibility of the open ice, open faint, full warn and full crit looks
    (one array member, so braced once more)."""
    return ["{" + ", ".join(vis_fn(f"{base}_{key}") for key in RING_VARIANTS) + "}"]


SELECT = {"on": C["accent"], "off": C["line"]}


def button(
    s: Scene,
    name,
    x,
    y,
    w,
    h,
    label,
    *,
    callback=None,
    events=None,
    bg=None,
    line=None,
    ink=None,
    radius=9,
    parent=None,
    dynamic=False,
):
    """A button in the instrument style (outlined, dark), its text centred as LVGL centres it.
    dynamic: its fill and its text colour follow colour binds (<name>, <name>_ink) and its border
    is the accent or the line (overlays <name>_bon, <name>_boff)."""
    card(
        s,
        x,
        y,
        w,
        h,
        bg=bg or C["card2"],
        line=line or C["line"],
        radius=radius,
        name=name,
        callback=callback,
        events=events,
        parent=parent,
        fill_bind=dynamic,
    )
    if dynamic:
        s.objects[-1].pop("border_color")
        s.objects[-1].pop("border_width")
        borders(s, name, w, h, radius, SELECT, "off", name)
    obj = s.label(0, (h - FONT["nm"][2]) // 2, w, "nm", label, ink or C["ice"], align="center", parent=name)
    if dynamic:
        obj.update({"name": f"{name}_ink", "bind": f"{name}_ink", "bind_target": "color", "font_charset": label})


def wrapped_lines(value: str, px: int, char_w: float) -> list[str]:
    """B.wrap for static texts."""
    width = max(4, int(px // char_w))
    out, line = [], ""
    for word in value.split():
        if not line:
            line = word
        elif len(line) + 1 + len(word) <= width:
            line += " " + word
        else:
            out.append(line)
            line = word
    out.append(line)
    return out


def lines_y(i: int, top: int) -> int:
    return top + round(i * MD_PITCH)


# The page layer ------------------------------------------------------------------------------

# Border colours by look (enum order in page_scene.h).
STRIP_LINES = {"plain": C["line"], "warn": C["warn_line"], "crit": C["crit_line"], "alert": C["crit"]}
LEVEL_LINES = {"line": C["line"], "warn": C["warn_line"], "crit": C["crit_line"]}
CHIP_LINES = {"ok": C["accent_line"], "warn": C["warn_line"], "crit": C["crit_line"], "none": C["line"]}


def chrome(s: Scene) -> None:
    """The strip (main.lua strip()); the title, the pill and the tabs are shared with Home."""
    s.add(
        {
            "type": "container",
            "name": "pg_strip",
            "x": VIEW_X,
            "y": STRIP_Y,
            "w": CW,
            "h": STRIP_H,
            "radius": 7,
            "bg_color": C["card"],
            "bind": "pg_strip",
            "bind_target": "color",
            "callback": "tap_strip",
        }
    )
    borders(s, "pg_strip", CW, STRIP_H, 7, STRIP_LINES, "plain", "pg_strip")
    var(
        s,
        "pg_strip",
        0,
        (STRIP_H - FONT["lbl"][2]) // 2,
        CW,
        "lbl",
        "strip",
        align="center",
        parent="pg_strip",
        inset=0,
    )
    T.table("page_text_fn", "PG_STRIP", variant_fns("pg_strip", "strip"))
    T.table("page_rgb_fn", "PG_STRIP_FILL", [color_fn("pg_strip")])
    T.table("page_bool_fn", "PG_STRIP_LINE", border_fns("pg_strip", STRIP_LINES))


def message(s: Scene) -> None:
    """message(): Loading..., an error or nothing yet, always the first block."""
    b = block(s, "pg_msg", MSG_LINES * 23 + 2 * IN + 8)
    with s.within(b):
        r = vcard(s, "pg_msgc", MSG_LINES * 23 + 2 * IN)
        for i in range(MSG_LINES):
            var(s, f"pg_m{i}", IN, IN + round(i * MD_PITCH), CW - 2 * IN, "md", "msg")
    T.define("PG_MSG_MAXH", MSG_LINES * 23 + 2 * IN)
    T.table("page_block_t", "PG_MSG_BLOCK", [[y_fn("pg_msg"), vis_fn("pg_msg")]])
    T.table("page_text_fn", "PG_MSG_LINE", [variant_fns(f"pg_m{i}", "msg") for i in range(MSG_LINES)])
    T.table("page_int_fn", "PG_MSG_CARD", [y_fn(r)])


# Systems -------------------------------------------------------------------------------------


def systems(s: Scene) -> None:
    rows = {"h": "sy_h", "s": "sy_s"}
    for kind, prefix in rows.items():
        sec = block(s, f"sy_{kind}sec", 20)
        dyn(s, f"sy_{kind}sec_t", 0, 0, CW, "lbl", C["muted"], parent=sec, inset=0)
        panel = block(s, f"sy_{kind}panel", SYSTEM_ROWS * 46 + 2)
        with s.within(panel):
            vcard(s, f"sy_{kind}p", SYSTEM_ROWS * 46 + 2)
            for i in range(SYSTEM_ROWS):
                row = f"{prefix}{i}"
                group(s, row, BORDER, BORDER + i * 46, CW - 2, 46)
                b = f"{row}_b"
                s.add(
                    {
                        "type": "container",
                        "name": b,
                        "x": 0,
                        "y": 0,
                        "w": CW - 2,
                        "h": 46,
                        "radius": 8,
                        "bg_color": C["card"],
                        "bind": b,
                        "bind_target": "color",
                        "callback": f"tap_{row}",
                    },
                    row,
                )
                status_ring(s, row, 10, 12, b)
                var(s, f"{row}_name", 42, 2, 300, "md", "emph", parent=b, inset=0)
                var(s, f"{row}_sub", 42, 23, 300, "sm", "sub", parent=b, inset=0)
                var(s, f"{row}_right", (CW - 2) - IN - 140, 13, 140, "sm", "right", align="right", parent=b, inset=0)
    for kind, prefix in rows.items():
        k = kind.upper()
        T.table("page_text_fn", f"SY_{k}SEC", [text_fn(f"sy_{kind}sec_t")])
        T.table("page_int_fn", f"SY_{k}PANEL_CARD", [y_fn(f"sy_{kind}p_r")])
        T.table("page_bool_fn", f"SY_{k}ROW_VIS", [vis_fn(f"{prefix}{i}") for i in range(SYSTEM_ROWS)])
        T.table("page_rgb_fn", f"SY_{k}ROW_BG", [color_fn(f"{prefix}{i}_b") for i in range(SYSTEM_ROWS)])
        T.table("page_ring_t", f"SY_{k}ROW_RING", [status_ring_fns(f"{prefix}{i}") for i in range(SYSTEM_ROWS)])
        T.table(
            "page_text_fn", f"SY_{k}ROW_NAME", [variant_fns(f"{prefix}{i}_name", "emph") for i in range(SYSTEM_ROWS)]
        )
        T.table("page_text_fn", f"SY_{k}ROW_SUB", [variant_fns(f"{prefix}{i}_sub", "sub") for i in range(SYSTEM_ROWS)])
        T.table(
            "page_text_fn", f"SY_{k}ROW_RIGHT", [variant_fns(f"{prefix}{i}_right", "right") for i in range(SYSTEM_ROWS)]
        )
        T.table("page_tap_fn", f"SY_{k}ROW_TAP", [tap_fn(f"tap_{prefix}{i}") for i in range(SYSTEM_ROWS)])
    T.define("SY_PANEL_MAXH", SYSTEM_ROWS * 46 + 2)


# A host or a service ---------------------------------------------------------------------------


def chip(s: Scene, name: str, x: int, y: int, w: int, parent: str) -> None:
    """chip(): a small box with a word, tinted by level (set_chip)."""
    s.add(
        {
            "type": "container",
            "name": name,
            "x": x,
            "y": y,
            "w": w,
            "h": 24,
            "radius": 4,
            "bg_color": C["none_bg"],
            "bind": name,
            "bind_target": "color",
        },
        parent,
    )
    borders(s, name, w, 24, 4, CHIP_LINES, "none", name)


def system(s: Scene) -> None:
    # The state line: a chip and when the data was taken.
    b = block(s, "sd_state", 26)
    chip(s, "sd_chip", 0, 1, 210, b)
    var(
        s,
        "sd_chip",
        0,
        (24 - FONT["lbl"][2]) // 2,
        210,
        "lbl",
        "chip",
        align="center",
        charset=ASCII,
        parent="sd_chip",
        inset=0,
    )
    var(s, "sd_when", 222, 2, 210, "sm", "faintwarn", parent=b, inset=0)
    T.table("page_text_fn", "SD_CHIP", variant_fns("sd_chip", "chip"))
    T.table("page_rgb_fn", "SD_CHIP_FILL", [color_fn("sd_chip")])
    T.table("page_bool_fn", "SD_CHIP_LINE", border_fns("sd_chip", CHIP_LINES))
    T.table("page_text_fn", "SD_WHEN", variant_fns("sd_when", "faintwarn"))

    # Four 270-degree gauges (host).
    b = block(s, "sd_gauges", 118)
    for i in range(GAUGES):
        cx, cy = 54 + i * 108, 46
        g = f"sd_g{i}"
        arc(s, cx, cy, 39, 6, C["track"], start=225, sweep=270, parent=b)
        arc(s, cx, cy, 39, 6, s.theme(f"{g}_c", C["ice"]), name=g, start=225, sweep=270, value=0, maximum=100, parent=b)
        arc(s, cx, cy, 42, 12, C["warn"], name=f"{g}_tick", start=225, sweep=3, value=0, parent=b, dynamic_start=True)
        var(s, f"{g}_v", cx - 60, 30, 120, "h", "lvltext", align="center", parent=b, inset=0)
        dyn(s, f"{g}_k", cx - 60, 52, 120, "lbl", C["muted"], align="center", parent=b, inset=0)
        dyn(s, f"{g}_s", cx - 60, 92, 120, "sm", C["faint"], align="center", parent=b, inset=0)
    T.table(
        "page_gauge_t",
        "SD_GAUGE",
        [
            [
                value_fn(f"sd_g{i}"),
                theme_fn(f"sd_g{i}_c"),
                value_fn(f"sd_g{i}_tick"),
                start_fn(f"sd_g{i}_tick"),
                text_fn(f"sd_g{i}_k"),
                text_fn(f"sd_g{i}_s"),
            ]
            for i in range(GAUGES)
        ],
    )
    T.table("page_text_fn", "SD_GAUGE_VALUE", [variant_fns(f"sd_g{i}_v", "lvltext") for i in range(GAUGES)])

    # Why it is not healthy: a metric panel (62) or a line of text (46).
    for k in range(REASONS):
        r = f"sd_r{k}"
        b = block(s, r, 62)
        m = group(s, f"{r}_m", 0, 0, CW, 62, parent=b)
        s.add(
            {
                "type": "container",
                "name": f"{r}_mc",
                "x": 0,
                "y": 0,
                "w": CW,
                "h": 62,
                "radius": 10,
                "bg_color": C["crit_bg"],
                "bind": f"{r}_mc",
                "bind_target": "color",
            },
            m,
        )
        borders(s, f"{r}_mc", CW, 62, 10, LEVEL_LINES, "crit", f"{r}_mc")
        var(s, f"{r}_n", IN, 6, 160, "lbl", "rtext", parent=m)
        var(s, f"{r}_v", IN, 24, 130, "n", "rcolor", parent=m)
        var(s, f"{r}_c", right_box(CW, IN, 220), 6, 220, "sm", "rtext", align="right", parent=m)
        bar_w = CW - 140 - IN - 2
        s.add(
            {
                "type": "container",
                "x": 140 + BORDER,
                "y": 38 + BORDER,
                "w": bar_w,
                "h": 6,
                "radius": 3,
                "bg_color": C["track"],
            },
            m,
        )
        s.add(
            {
                "type": "container",
                "name": f"{r}_bar",
                "x": 140 + BORDER,
                "y": 38 + BORDER,
                "w": bar_w,
                "h": 6,
                "clip_children": True,
            },
            m,
        )
        s.add(
            {
                "type": "container",
                "name": f"{r}_fill",
                "x": {"default": -bar_w, "min": -bar_w, "max": 0},
                "y": 0,
                "w": bar_w,
                "h": 6,
                "radius": 3,
                "bg_color": C["crit"],
                "bind": f"{r}_fill",
                "bind_target": "color",
            },
            f"{r}_bar",
        )
        s.add(
            {
                "type": "container",
                "name": f"{r}_mark",
                "x": {"default": 140 + BORDER, "min": 0, "max": CW},
                "y": 32 + BORDER,
                "w": 2,
                "h": 18,
                "bg_color": C["text"],
                "bind": f"{r}_mark",
                "bind_target": "visible",
                "hidden": True,
            },
            m,
        )
        t = group(s, f"{r}_t", 0, 0, CW, 46, parent=b)
        s.add(
            {
                "type": "container",
                "name": f"{r}_tc",
                "x": 0,
                "y": 0,
                "w": CW,
                "h": 46,
                "radius": 10,
                "bg_color": C["crit_bg"],
                "bind": f"{r}_tc",
                "bind_target": "color",
            },
            t,
        )
        borders(s, f"{r}_tc", CW, 46, 10, LEVEL_LINES, "crit", f"{r}_tc")
        var(s, f"{r}_x", IN, 11, CW - 2 * IN, "md", "rtext", parent=t)
    T.define("SD_BAR_W", CW - 140 - IN - 2)
    T.table(
        "page_reason_t",
        "SD_REASON",
        [
            [
                vis_fn(f"sd_r{k}_m"),
                vis_fn(f"sd_r{k}_t"),
                color_fn(f"sd_r{k}_mc"),
                color_fn(f"sd_r{k}_tc"),
                x_fn(f"sd_r{k}_fill"),
                color_fn(f"sd_r{k}_fill"),
                x_fn(f"sd_r{k}_mark"),
                vis_fn(f"sd_r{k}_mark"),
            ]
            for k in range(REASONS)
        ],
    )
    T.table(
        "page_bool_fn",
        "SD_REASON_LINE",
        [[border_fns(f"sd_r{k}_mc", LEVEL_LINES), border_fns(f"sd_r{k}_tc", LEVEL_LINES)] for k in range(REASONS)],
    )
    T.table("page_text_fn", "SD_REASON_NAME", [variant_fns(f"sd_r{k}_n", "rtext") for k in range(REASONS)])
    T.table("page_text_fn", "SD_REASON_VALUE", [variant_fns(f"sd_r{k}_v", "rcolor") for k in range(REASONS)])
    T.table("page_text_fn", "SD_REASON_CLEARS", [variant_fns(f"sd_r{k}_c", "rtext") for k in range(REASONS)])
    T.table("page_text_fn", "SD_REASON_TEXT", [variant_fns(f"sd_r{k}_x", "rtext") for k in range(REASONS)])

    # The last hour: one or two small line charts (CPU and RAM, or latency).
    b = block(s, "sd_hist", 150)
    card(s, 0, 0, CW, 150, parent=b)
    text(s, IN, 9, 120, "lbl", "LAST HOUR", C["muted"], parent=b)
    text(s, right_box(CW, IN, 120), 9, 120, "lbl", "min - max", C["faint"], align="right", parent=b)
    s.add(
        {"type": "container", "x": IN + BORDER, "y": 112 + BORDER, "w": CW - 2 * IN, "h": 1, "bg_color": C["line"]}, b
    )
    for name, series in (("sd_ch", [("cpu", C["accent"]), ("mem", C["ice"])]), ("sd_cl", [("lat", C["accent"])])):
        g = group(s, f"{name}_g", IN + BORDER, 34 + BORDER - 1, CW - 2 * IN, 73, parent=b)
        s.add(
            {
                "type": "chart",
                "name": name,
                "x": 0,
                "y": 0,
                "w": CW - 2 * IN,
                "h": 73,
                "min": 0,
                "max": 100,
                "thickness": 2,
                "bg_color": "#00000000",
                "grid_lines": 0,
                "series": [{"name": key, "color": colour, "points": [0] * 30} for key, colour in series],
            },
            g,
        )
    dyn(s, "sd_leg0", IN, 120, 260, "sm", C["accent"], parent=b)
    dyn(s, "sd_leg1", right_box(CW, IN, 200), 120, 200, "sm", C["ice"], align="right", parent=b)
    T.table("page_bool_fn", "SD_CHARTS", [vis_fn("sd_ch_g"), vis_fn("sd_cl_g")])
    T.table(
        "page_series_fn",
        "SD_SERIES",
        ["gsp_home_sd_ch_cpu_set_series", "gsp_home_sd_ch_mem_set_series", "gsp_home_sd_cl_set_series"],
    )
    T.table("page_text_fn", "SD_LEGEND", [text_fn("sd_leg0"), text_fn("sd_leg1")])

    # Inventory and kernel (host): a dot, the name and the value per row.
    maxh = 34 + FACT_ROWS * 30 + 6
    b = block(s, "sd_rows", maxh)
    with s.within(b):
        vcard(s, "sd_rowsc", maxh)
        text(s, IN, 9, 300, "lbl", "INVENTORY AND KERNEL", C["muted"])
        for i in range(FACT_ROWS):
            y = 34 + i * 30
            g = group(s, f"sd_w{i}", 0, y, CW, 30)
            fill(s, f"sd_w{i}_dot", IN + BORDER, 7 + BORDER, 7, 7, C["ice"], radius=4, parent=g)
            dyn(s, f"sd_w{i}_n", IN + 15, 0, 180, "md", C["muted"], parent=g)
            var(s, f"sd_w{i}_v", right_box(CW, IN, 230), 0, 230, "md", "lvltext", align="right", parent=g)
    T.define("SD_ROWS_MAXH", maxh)
    T.table("page_int_fn", "SD_ROWS_CARD", [y_fn("sd_rowsc_r")])
    T.table("page_bool_fn", "SD_ROW_VIS", [vis_fn(f"sd_w{i}") for i in range(FACT_ROWS)])
    T.table("page_rgb_fn", "SD_ROW_DOT", [color_fn(f"sd_w{i}_dot") for i in range(FACT_ROWS)])
    T.table("page_text_fn", "SD_ROW_NAME", [text_fn(f"sd_w{i}_n") for i in range(FACT_ROWS)])
    T.table("page_text_fn", "SD_ROW_VALUE", [variant_fns(f"sd_w{i}_v", "lvltext") for i in range(FACT_ROWS)])

    # Facts (HOST or CHECK).
    b = block(s, "sd_facts", maxh)
    with s.within(b):
        vcard(s, "sd_factsc", maxh)
        dyn(s, "sd_facts_t", IN, 9, 200, "lbl", C["muted"], charset=UPPER)
        for i in range(FACT_ROWS):
            g = group(s, f"sd_f{i}", 0, 34 + i * 30, CW, 30)
            dyn(s, f"sd_f{i}_n", IN, 0, 170, "md", C["muted"], parent=g)
            dyn(s, f"sd_f{i}_v", right_box(CW, IN, 250), 0, 250, "md", C["text"], align="right", parent=g)
    T.table("page_int_fn", "SD_FACTS_CARD", [y_fn("sd_factsc_r")])
    T.table("page_text_fn", "SD_FACTS_TITLE", [text_fn("sd_facts_t")])
    T.table("page_bool_fn", "SD_FACT_VIS", [vis_fn(f"sd_f{i}") for i in range(FACT_ROWS)])
    T.table("page_text_fn", "SD_FACT", [[text_fn(f"sd_f{i}_n"), text_fn(f"sd_f{i}_v")] for i in range(FACT_ROWS)])

    # A service: status and latency side by side.
    b = block(s, "sd_svc", 96)
    half = (CW - 10) // 2
    card(s, 0, 0, half, 96, parent=b)
    text(s, IN, 9, 120, "lbl", "STATUS", C["muted"], parent=b)
    var(s, "sd_word", IN, 30, half - 2 * IN, "nl", "word", charset=UPPER, parent=b)
    dyn(s, "sd_checked", IN, 68, half - 2 * IN, "sm", C["faint"], parent=b)
    card(s, half + 10, 0, half, 96, parent=b)
    text(s, half + 10 + IN, 9, 120, "lbl", "LATENCY", C["muted"], parent=b)
    var(s, "sd_lat", half + 10 + IN, 30, half - 2 * IN, "nl", "live", parent=b)
    dyn(s, "sd_stats", half + 10 + IN, 68, half - 2 * IN, "sm", C["faint"], parent=b)
    T.table("page_text_fn", "SD_WORD", variant_fns("sd_word", "word"))
    T.table("page_text_fn", "SD_LAT", variant_fns("sd_lat", "live"))
    T.table("page_text_fn", "SD_SVC_TEXT", [text_fn("sd_checked"), text_fn("sd_stats")])

    # The share of recent runs that answered, a cell per run.
    b = block(s, "sd_strip", 92)
    card(s, 0, 0, CW, 92, parent=b)
    text(s, IN, 9, 120, "lbl", "ANSWERED", C["muted"], parent=b)
    dyn(s, "sd_share", right_box(CW, IN, 300), 7, 300, "sm", C["text"], align="right", parent=b)
    cell_w = (CW - 2 * IN - (CELLS - 1) * 3) // CELLS
    for i in range(CELLS):
        fill(s, f"sd_cell{i}", IN + BORDER + i * (cell_w + 3), 38 + BORDER, cell_w, 38, C["track"], radius=2, parent=b)
    T.table("page_text_fn", "SD_SHARE", [text_fn("sd_share")])
    T.table("page_rgb_fn", "SD_CELL", [color_fn(f"sd_cell{i}") for i in range(CELLS)])

    # What a check observed (and expected); a Jenkins check's lines.
    for name, title, n in (("sd_obs", "OBSERVED", OBS_LINES), ("sd_jen", "JENKINS", JENKINS_LINES)):
        maxh = 36 + n * 23 + 10
        b = block(s, name, maxh)
        with s.within(b):
            vcard(s, f"{name}c", maxh)
            text(s, IN, 9, 200, "lbl", title, C["muted"])
            for i in range(n):
                dyn(s, f"{name}{i}", IN, lines_y(i, 32), CW - 2 * IN, "md", C["text"])
        T.table("page_int_fn", f"{name.upper()}_CARD", [y_fn(f"{name}c_r")])
        T.table("page_text_fn", f"{name.upper()}_LINE", [text_fn(f"{name}{i}") for i in range(n)])


# Alerts and an incident ----------------------------------------------------------------------


def incidents(s: Scene) -> None:
    b = block(s, "al_osec", 20)
    dyn(s, "al_osec_t", 0, 0, CW, "lbl", C["muted"], parent=b, inset=0)
    T.table("page_text_fn", "AL_OSEC", [text_fn("al_osec_t")])
    for i in range(OPEN_CARDS):
        c = f"al_o{i}"
        b = block(s, c, 84)
        # The card's colours and its icon per level (crit, warn, none), one shown at a time;
        # the transparent tap target above them holds the texts.
        for key, (bg, line, ink) in {
            "crit": (C["crit_bg"], C["crit_line"], C["crit"]),
            "warn": (C["warn_bg"], C["warn_line"], C["warn"]),
            "none": (C["none_bg"], C["line"], C["faint"]),
        }.items():
            v = f"{c}_{key}"
            card(s, 0, 0, CW, 84, bg=bg, line=line, name=v, parent=b, hidden=True)
            arc(s, 30 + BORDER, 41 + BORDER, 21, 1, ink, opacity=110, parent=v)
            arc(s, 30 + BORDER, 41 + BORDER, 15, 3, ink, parent=v)
            s.add({"type": "container", "x": 29 + BORDER, "y": 34 + BORDER, "w": 3, "h": 9, "bg_color": ink}, v)
            s.add(
                {"type": "container", "x": 28 + BORDER, "y": 47 + BORDER, "w": 4, "h": 4, "radius": 2, "bg_color": ink},
                v,
            )
        tap = f"{c}_card"
        s.add(
            {
                "type": "container",
                "name": tap,
                "x": 0,
                "y": 0,
                "w": CW,
                "h": 84,
                "radius": 10,
                "bg_color": C["bg"],
                "bg_opacity": 0,
                "callback": f"tap_{c}",
            },
            b,
        )
        var(s, f"{c}_t", 62, 6, CW - 80, "nm", "otitle", parent=tap)
        dyn(s, f"{c}_s", 62, 32, CW - 70, "sm", C["crit_pale"], parent=tap)
        var(s, f"{c}_st", 62, 54, CW - 70, "sm", "mutedwarn", parent=tap)
    T.table(
        "page_bool_fn",
        "AL_OPEN_STYLE",
        [[vis_fn(f"al_o{i}_{key}") for key in ("crit", "warn", "none")] for i in range(OPEN_CARDS)],
    )
    T.table("page_text_fn", "AL_OPEN_TITLE", [variant_fns(f"al_o{i}_t", "otitle") for i in range(OPEN_CARDS)])
    T.table("page_text_fn", "AL_OPEN_SUMMARY", [text_fn(f"al_o{i}_s") for i in range(OPEN_CARDS)])
    T.table("page_text_fn", "AL_OPEN_STATUS", [variant_fns(f"al_o{i}_st", "mutedwarn") for i in range(OPEN_CARDS)])
    T.table("page_tap_fn", "AL_OPEN_TAP", [tap_fn(f"tap_al_o{i}") for i in range(OPEN_CARDS)])

    b = block(s, "al_rsec", 20)
    s.label(0, 0, CW, "lbl", "RESOLVED", C["muted"], parent=b)
    maxh = RESOLVED_ROWS * 44 + 2
    b = block(s, "al_rpanel", maxh)
    with s.within(b):
        vcard(s, "al_rp", maxh)
        for i in range(RESOLVED_ROWS):
            row = f"al_r{i}"
            s.add(
                {
                    "type": "container",
                    "name": row,
                    "x": BORDER,
                    "y": BORDER + i * 44,
                    "w": CW - 2,
                    "h": 44,
                    "radius": 8,
                    "bg_color": C["card"],
                    "bind": row,
                    "bind_target": "visible",
                    "hidden": True,
                    "callback": f"tap_{row}",
                }
            )
            arc(s, 10 + 11, 11 + 11, 9, 2, C["faint"], start=10, sweep=330, parent=row)
            dyn(s, f"{row}_t", 42, 1, CW - 150, "md", C["ice"], parent=row, inset=0)
            dyn(s, f"{row}_w", 42, 22, CW - 150, "sm", C["faint"], parent=row, inset=0)
            dyn(
                s,
                f"{row}_x",
                (CW - 2) - IN - 60,
                12,
                60,
                "lbl",
                C["faint"],
                align="right",
                charset=UPPER,
                parent=row,
                inset=0,
            )
    T.define("AL_RPANEL_MAXH", maxh)
    T.table("page_int_fn", "AL_RPANEL_CARD", [y_fn("al_rp_r")])
    T.table("page_bool_fn", "AL_RROW_VIS", [vis_fn(f"al_r{i}") for i in range(RESOLVED_ROWS)])
    T.table(
        "page_text_fn",
        "AL_RROW_TEXT",
        [[text_fn(f"al_r{i}_t"), text_fn(f"al_r{i}_w"), text_fn(f"al_r{i}_x")] for i in range(RESOLVED_ROWS)],
    )
    T.table("page_tap_fn", "AL_RROW_TAP", [tap_fn(f"tap_al_r{i}") for i in range(RESOLVED_ROWS)])


def incident(s: Scene) -> None:
    b = block(s, "in_top", 150)
    gx, gy = 68, 74
    ink = s.theme("in_g_c", C["crit"])
    m = group(s, "in_m", 0, 0, CW, 150, parent=b)
    arc(s, gx, gy, 63, 10, C["track"], start=240, sweep=240, parent=m)
    arc(s, gx, gy, 63, 10, ink, name="in_g", start=240, sweep=240, value=0, maximum=100, parent=m)
    arc(s, gx, gy, 69, 20, C["text"], name="in_tick", start=240, sweep=2, value=0, parent=m, dynamic_start=True)
    var(s, "in_v", gx - 60, gy - 16, 120, "n", "gauge", align="center", parent=m, inset=0)
    dyn(s, "in_name", gx - 60, gy + 10, 120, "lbl", C["muted"], align="center", charset=UPPER, parent=m, inset=0)
    dyn(s, "in_clr", gx - 60, gy + 50, 120, "lbl", C["text"], align="center", charset=UPPER, parent=m, inset=0)
    x = group(s, "in_x", 0, 0, CW, 150, parent=b)
    arc(s, gx, gy, 42, 4, ink, parent=x)
    var(s, "in_bang", gx - 30, gy - 13, 60, "n", "gauge", align="center", charset="! ", parent=x, inset=0)
    chip(s, "in_chip", 150, 2, 200, b)
    var(s, "in_chip", 0, (24 - FONT["lbl"][2]) // 2, 200, "lbl", "chip", align="center", parent="in_chip", inset=0)
    for i in range(2):
        var(s, f"in_t{i}", 150, 32 + round(i * LINE_PITCH[20]), CW - 150, "nm", "lvltext", parent=b, inset=0)
    dyn(s, "in_sub", 150, 84, CW - 150, "sm", C["muted"], parent=b, inset=0)
    var(s, "in_ack", 150, 106, CW - 150, "sm", "mutedwarn", parent=b, inset=0)
    T.table("page_bool_fn", "IN_GAUGE_VIS", [vis_fn("in_m"), vis_fn("in_x")])
    T.table("page_int_fn", "IN_GAUGE", [value_fn("in_g"), value_fn("in_tick"), start_fn("in_tick")])
    T.table("page_rgb_fn", "IN_GAUGE_INK", [theme_fn("in_g_c")])
    T.table("page_text_fn", "IN_VALUE", variant_fns("in_v", "gauge"))
    T.table("page_text_fn", "IN_BANG", variant_fns("in_bang", "gauge"))
    T.table("page_text_fn", "IN_TEXT", [text_fn("in_name"), text_fn("in_clr"), text_fn("in_sub")])
    T.table("page_text_fn", "IN_CHIP", variant_fns("in_chip", "chip"))
    T.table("page_rgb_fn", "IN_CHIP_FILL", [color_fn("in_chip")])
    T.table("page_bool_fn", "IN_CHIP_LINE", border_fns("in_chip", CHIP_LINES))
    T.table("page_text_fn", "IN_TITLE", [variant_fns(f"in_t{i}", "lvltext") for i in range(2)])
    T.table("page_text_fn", "IN_ACK", variant_fns("in_ack", "mutedwarn"))

    maxh = 34 + TIMELINE * 26 + 6
    b = block(s, "in_tl", maxh)
    with s.within(b):
        vcard(s, "in_tlc", maxh)
        text(s, IN, 9, 200, "lbl", "TIMELINE", C["muted"])
        for i in range(TIMELINE):
            g = group(s, f"in_e{i}", 0, 34 + i * 26, CW, 26)
            fill(s, f"in_e{i}_dot", IN + BORDER, 7 + BORDER, 8, 8, C["faint"], radius=4, parent=g)
            dyn(s, f"in_e{i}_w", IN + 18, 0, 260, "md", C["text"], parent=g)
            dyn(s, f"in_e{i}_t", right_box(CW, IN, 140), 0, 140, "md", C["faint"], align="right", parent=g)
    T.table("page_int_fn", "IN_TL_CARD", [y_fn("in_tlc_r")])
    T.table("page_bool_fn", "IN_EVENT_VIS", [vis_fn(f"in_e{i}") for i in range(TIMELINE)])
    T.table("page_rgb_fn", "IN_EVENT_DOT", [color_fn(f"in_e{i}_dot") for i in range(TIMELINE)])
    T.table("page_text_fn", "IN_EVENT", [[text_fn(f"in_e{i}_w"), text_fn(f"in_e{i}_t")] for i in range(TIMELINE)])

    for name, title, n, colour, head_colour, line_colour in (
        ("in_fix", "SUGGESTED CHECK - NOT RUN BY SENTINEL", FIX_LINES, C["ice"], None, None),
        ("in_ai", None, AI_LINES, C["text"], C["accent"], C["accent_line"]),
        ("in_ev", "EVIDENCE", EVIDENCE_LINES, C["text"], None, None),
    ):
        maxh = 36 + n * 23 + 12
        b = block(s, name, maxh)
        with s.within(b):
            vcard(s, f"{name}c", maxh, line=line_colour)
            if title is not None:
                text(s, IN, 9, CW - 2 * IN, "lbl", title, C["muted"])
            else:
                dyn(s, f"{name}_h", IN, 9, CW - 2 * IN, "lbl", head_colour)
            for i in range(n):
                dyn(s, f"{name}{i}", IN, lines_y(i, 32), CW - 2 * IN, "md", colour)
        T.table("page_int_fn", f"{name.upper()}_CARD", [y_fn(f"{name}c_r")])
        T.table("page_text_fn", f"{name.upper()}_LINE", [text_fn(f"{name}{i}") for i in range(n)])
    T.table("page_text_fn", "IN_AI_HEAD", [text_fn("in_ai_h")])

    b = block(s, "in_hold", 48)
    button(
        s,
        "in_holdb",
        0,
        0,
        CW,
        48,
        "HOLD TO ACKNOWLEDGE",
        events=[{"event": "long", "action": "call", "target_name": "hold_in_ack"}],
        bg=C["crit_bg"],
        line=C["crit"],
        ink=C["alert_text"],
        radius=10,
        parent=b,
    )
    b = block(s, "in_need", 47)
    card(s, 0, 0, CW, 47, parent=b)
    text(s, IN, IN, CW - 2 * IN, "md", "Acknowledging needs live data.", C["warn"], parent=b)
    b = block(s, "in_acked", 56)
    card(s, 0, 0, CW, 56, bg=C["accent_bg"], line=C["accent_line"], parent=b)
    arc(s, 26 + BORDER, 27 + BORDER, 12, 2, C["accent"], parent=b)
    s.add(
        {
            "type": "shape",
            "shape": "line",
            "line_direction": "tl_br",
            "x": 21 + BORDER,
            "y": 27 + BORDER,
            "w": 4,
            "h": 4,
            "border_color": C["accent"],
            "border_width": 2,
        },
        b,
    )
    s.add(
        {
            "type": "shape",
            "shape": "line",
            "line_direction": "bl_tr",
            "x": 25 + BORDER,
            "y": 23 + BORDER,
            "w": 7,
            "h": 8,
            "border_color": C["accent"],
            "border_width": 2,
        },
        b,
    )
    text(s, 50, 6, 300, "nm", "ACKNOWLEDGED", C["accent_text"], parent=b)
    dyn(s, "in_by", 50, 30, CW - 70, "sm", C["muted"], parent=b)
    T.table("page_text_fn", "IN_BY", [text_fn("in_by")])


# Ready and a profile -------------------------------------------------------------------------


def seg_ring(s: Scene, base: str, cx: int, cy: int, r_outer: int, width: int, parent: str) -> None:
    """seg_ring(): one arc per requirement, its start, length and colour (a theme) set at run time."""
    for k in range(SEGMENTS):
        arc(
            s,
            cx,
            cy,
            r_outer,
            width,
            s.theme(f"{base}{k}", C["faint"]),
            name=f"{base}{k}",
            sweep=360,
            value=0,
            parent=parent,
            dynamic_start=True,
        )


def seg_fns(base: str) -> list[list[str]]:
    """page_seg_t: the segment's start, length and colour."""
    return [[start_fn(f"{base}{k}"), value_fn(f"{base}{k}"), theme_fn(f"{base}{k}")] for k in range(SEGMENTS)]


def readiness(s: Scene) -> None:
    b = block(s, "rd_sec", 20)
    var(s, "rd_sec", 0, 0, CW, "lbl", "mutedwarn", parent=b, inset=0)
    T.table("page_text_fn", "RD_SEC", variant_fns("rd_sec", "mutedwarn"))
    for i in range(PROFILE_ROWS):
        r = f"rd_p{i}"
        b = block(s, r, 66)
        card(s, 0, 0, CW, 66, name=f"{r}_card", callback=f"tap_{r}", parent=b)
        s.objects[-1].pop("border_color")
        s.objects[-1].pop("border_width")
        borders(s, f"{r}_card", CW, 66, 10, LEVEL_LINES, "line", f"{r}_card")
        seg_ring(s, f"{r}_s", 32 + BORDER, 32 + BORDER, 20, 5, f"{r}_card")
        dyn(s, f"{r}_n", 32 - 20, 24, 40, "lbl", C["text"], align="center", charset=" 0123456789", parent=f"{r}_card")
        var(s, f"{r}_v", 62, 4, CW - 80, "lbl", "verdict", charset=UPPER + ",", parent=f"{r}_card")
        dyn(s, f"{r}_t", 62, 20, CW - 70, "md", C["text"], parent=f"{r}_card")
        dyn(s, f"{r}_u", 62, 42, CW - 70, "sm", C["faint"], parent=f"{r}_card")
    T.table("page_seg_t", "RD_SEGS", [seg_fns(f"rd_p{i}_s") for i in range(PROFILE_ROWS)])
    T.table("page_bool_fn", "RD_LINE", [border_fns(f"rd_p{i}_card", LEVEL_LINES) for i in range(PROFILE_ROWS)])
    T.table("page_text_fn", "RD_VERDICT", [variant_fns(f"rd_p{i}_v", "verdict") for i in range(PROFILE_ROWS)])
    T.table(
        "page_text_fn",
        "RD_TEXT",
        [[text_fn(f"rd_p{i}_n"), text_fn(f"rd_p{i}_t"), text_fn(f"rd_p{i}_u")] for i in range(PROFILE_ROWS)],
    )
    T.table("page_tap_fn", "RD_TAP", [tap_fn(f"tap_rd_p{i}") for i in range(PROFILE_ROWS)])


def profile(s: Scene) -> None:
    b = block(s, "pf_top", 120)
    seg_ring(s, "pf_s", 56, 58, 50, 8, b)
    arc(s, 56, 58, 35, 1, C["tick"], parent=b)
    dyn(s, "pf_n", 56 - 50, 44, 100, "n", C["text"], align="center", charset=" /0123456789", parent=b, inset=0)
    var(s, "pf_short", 56 - 50, 70, 100, "lbl", "short", align="center", charset=UPPER, parent=b, inset=0)
    var(s, "pf_v", 124, 6, CW - 124, "nm", "chip", charset=UPPER + ",", parent=b, inset=0)
    for i in range(2):
        dyn(s, f"pf_t{i}", 124, lines_y(i, 34), CW - 124, "md", C["text"], parent=b, inset=0)
    var(s, "pf_w", 124, 92, CW - 124, "lbl", "faintwarn", charset=UPPER, parent=b, inset=0)
    T.table("page_seg_t", "PF_SEGS", seg_fns("pf_s"))
    T.table("page_text_fn", "PF_COUNT", [text_fn("pf_n")])
    T.table("page_text_fn", "PF_SHORT", variant_fns("pf_short", "short"))
    T.table("page_text_fn", "PF_VERDICT", variant_fns("pf_v", "chip"))
    T.table("page_text_fn", "PF_TITLE", [text_fn(f"pf_t{i}") for i in range(2)])
    T.table("page_text_fn", "PF_WHEN", variant_fns("pf_w", "faintwarn"))

    entry_max = 2 * 23 + 2 * 20 + 10
    maxh = 34 + REQUIREMENTS * entry_max
    b = block(s, "pf_req", maxh)
    with s.within(b):
        vcard(s, "pf_reqc", maxh)
        text(s, IN, 9, 200, "lbl", "REQUIREMENTS", C["muted"])
        for i in range(REQUIREMENTS):
            q = f"pf_q{i}"
            s.add(
                {
                    "type": "container",
                    "name": q,
                    "x": 0,
                    "y": {"default": 34, "min": 0, "max": maxh},
                    "w": CW,
                    "h": entry_max,
                    "bind": q,
                    "bind_target": "visible",
                    "hidden": True,
                }
            )
            status_ring(s, q, IN - 2 + BORDER, BORDER, q)
            for line in range(2):
                var(s, f"{q}_l{line}", IN + 30, round(line * MD_PITCH), CW - 2 * IN - 34, "md", "lvltext", parent=q)
            fix = f"{q}_fix"
            s.add(
                {
                    "type": "container",
                    "name": fix,
                    "x": 0,
                    "y": {"default": 23, "min": 0, "max": 2 * 23},
                    "w": CW,
                    "h": 48,
                },
                q,
            )
            for line in range(2):
                dyn(
                    s,
                    f"{q}_f{line}",
                    IN + 30,
                    round(line * LINE_PITCH[16]),
                    CW - 2 * IN - 34,
                    "sm",
                    C["muted"],
                    parent=fix,
                )
    T.define("PF_REQ_MAXH", maxh)
    T.table("page_int_fn", "PF_REQ_CARD", [y_fn("pf_reqc_r")])
    T.table("page_bool_fn", "PF_REQ_VIS", [vis_fn(f"pf_q{i}") for i in range(REQUIREMENTS)])
    T.table("page_int_fn", "PF_REQ_Y", [[y_fn(f"pf_q{i}"), y_fn(f"pf_q{i}_fix")] for i in range(REQUIREMENTS)])
    T.table("page_ring_t", "PF_REQ_RING", [status_ring_fns(f"pf_q{i}") for i in range(REQUIREMENTS)])
    T.table(
        "page_text_fn",
        "PF_REQ_TEXT",
        [[variant_fns(f"pf_q{i}_l{line}", "lvltext") for line in range(2)] for i in range(REQUIREMENTS)],
    )
    T.table(
        "page_text_fn", "PF_REQ_FIX", [[text_fn(f"pf_q{i}_f{line}") for line in range(2)] for i in range(REQUIREMENTS)]
    )

    b = block(s, "pf_hold", 48)
    button(
        s,
        "pf_holdb",
        0,
        0,
        CW,
        48,
        "HOLD TO RE-CHECK NOW",
        events=[{"event": "long", "action": "call", "target_name": "hold_pf_recheck"}],
        bg=C["accent_bg"],
        line=C["accent"],
        ink=C["accent_text"],
        radius=10,
        parent=b,
    )


# More ---------------------------------------------------------------------------------------

PAIR_GUIDE = [
    "1. In the Sentinel dashboard: Admin > Boards",
    "   > Pair a board (or sentinel device pair-code)",
    "2. Vibe Mode > Settings > Shared information:",
    "   save the code as sentinel_code",
    "3. Open Sentinel again: the new code pairs it",
]
NOTE = (
    "Acknowledging and re-checking from this board are recorded in Sentinel's audit trail. Which alerts are "
    "spoken is set on the Sentinel dashboard (Notifications)."
)


def settings(s: Scene) -> None:
    b = block(s, "mo_voice", 156)
    card(s, 0, 0, CW, 156, parent=b)
    text(s, IN, 9, 200, "lbl", "VOICE ALERTS", C["muted"], parent=b)
    var(s, "mo_vs", IN, 28, 300, "nm", "strong", parent=b)
    sw = "mo_sw"
    s.add(
        {
            "type": "container",
            "name": sw,
            "x": CW - IN - 76 + BORDER,
            "y": 12 + BORDER,
            "w": 74,
            "h": 40,
            "radius": 9,
            "bg_color": C["accent_bg"],
            "bind": sw,
            "bind_target": "color",
            "callback": "tap_mo_sw",
        },
        b,
    )
    borders(s, sw, 74, 40, 9, SELECT, "on", sw)
    var(s, sw, 0, (40 - FONT["nm"][2]) // 2, 74, "nm", "strong", align="center", charset=UPPER, parent=sw, inset=0)
    text(s, IN, 76, 70, "lbl", "VOLUME", C["muted"], parent=b)
    for k, vol in enumerate((60, 80, 100)):
        button(
            s,
            f"mo_v{k}",
            86 + k * 66 + BORDER,
            64 + BORDER,
            58,
            44,
            str(vol),
            callback=f"tap_mo_v{k}",
            parent=b,
            dynamic=True,
        )
    button(s, "mo_test", CW - IN - 100 + BORDER, 64 + BORDER, 98, 44, "TEST", callback="tap_mo_test", parent=b)
    var(s, "mo_vd", IN, 118, CW - 2 * IN, "sm", "mutedwarn", parent=b)
    T.table("page_text_fn", "MO_VOICE_STATE", variant_fns("mo_vs", "strong"))
    T.table("page_text_fn", "MO_SWITCH", variant_fns(sw, "strong"))
    T.table("page_rgb_fn", "MO_SWITCH_FILL", [color_fn(sw)])
    T.table("page_bool_fn", "MO_SWITCH_LINE", border_fns(sw, SELECT))
    T.table("page_rgb_fn", "MO_VOLUME", [[color_fn(f"mo_v{k}"), color_fn(f"mo_v{k}_ink")] for k in range(3)])
    T.table("page_bool_fn", "MO_VOLUME_LINE", [border_fns(f"mo_v{k}", SELECT) for k in range(3)])
    T.table("page_text_fn", "MO_VOICE_DETAIL", variant_fns("mo_vd", "mutedwarn"))

    b = block(s, "mo_conn", 80)
    s.add(
        {
            "type": "container",
            "name": "mo_connc",
            "x": 0,
            "y": 0,
            "w": CW,
            "h": 80,
            "radius": 10,
            "bg_color": C["card"],
        },
        b,
    )
    borders(s, "mo_connc", CW, 80, 10, {"line": C["line"], "warn": C["warn_line"]}, "line", "mo_connc")
    arc(s, 34 + BORDER, 40 + BORDER, 22, 4, C["track"], parent=b)
    arc(
        s,
        34 + BORDER,
        40 + BORDER,
        22,
        4,
        s.theme("mo_poll_c", C["accent"]),
        name="mo_poll",
        start=0,
        sweep=360,
        value=0,
        parent=b,
    )
    dyn(s, "mo_secs", 34 - 30, 31, 60, "lbl", C["accent_text"], align="center", parent=b)
    text(s, 68, 6, 200, "lbl", "CONNECTION", C["muted"], parent=b)
    var(s, "mo_cs", 68, 24, 200, "nm", "chip", charset=UPPER, parent=b)
    dyn(s, "mo_cd", 68, 50, CW - 200, "sm", C["faint"], parent=b)
    button(
        s, "mo_refresh", CW - IN - 112 + BORDER, 18 + BORDER, 110, 44, "REFRESH", callback="tap_mo_refresh", parent=b
    )
    T.table("page_bool_fn", "MO_CONN_LINE", border_fns("mo_connc", {"line": 0, "warn": 0}))
    T.table("page_rgb_fn", "MO_POLL_INK", [theme_fn("mo_poll_c")])
    T.table("page_int_fn", "MO_POLL", [value_fn("mo_poll")])
    T.table("page_text_fn", "MO_CONN_TEXT", [text_fn("mo_secs"), text_fn("mo_cd")])
    T.table("page_text_fn", "MO_CONN_STATE", variant_fns("mo_cs", "chip"))

    maxh = 36 + PROBLEM_LINES * 23 + 10
    b = block(s, "mo_prob", maxh)
    with s.within(b):
        vcard(s, "mo_probc", maxh, bg=C["crit_bg"], line=C["crit_line"])
        text(s, IN, 9, 200, "lbl", "LAST PROBLEM", C["crit_text"])
        for i in range(PROBLEM_LINES):
            dyn(s, f"mo_p{i}", IN, lines_y(i, 32), CW - 2 * IN, "md", C["text"])
    T.table("page_int_fn", "MO_PROB_CARD", [y_fn("mo_probc_r")])
    T.table("page_text_fn", "MO_PROB_LINE", [text_fn(f"mo_p{i}") for i in range(PROBLEM_LINES)])

    b = block(s, "mo_about", 80)
    card(s, 0, 0, CW, 80, parent=b)
    text(s, IN, 9, 200, "lbl", "SERVER", C["muted"], parent=b)
    var(s, "mo_srv", IN, 28, 260, "md", "server", parent=b)
    dyn(s, "mo_about_t", IN, 52, CW - 2 * IN - 140, "lbl", C["faint"], parent=b)
    button(s, "mo_pair", CW - IN - 130 + BORDER, 18 + BORDER, 128, 44, "PAIR AGAIN", callback="tap_mo_pair", parent=b)
    T.table("page_text_fn", "MO_SERVER", variant_fns("mo_srv", "server"))
    T.table("page_text_fn", "MO_ABOUT", [text_fn("mo_about_t")])

    guide_h = 36 + len(PAIR_GUIDE) * 23 + 10
    b = block(s, "mo_guide", guide_h)
    card(s, 0, 0, CW, guide_h, line=C["accent_line"], parent=b)
    text(s, IN, 9, 300, "lbl", "PAIR THIS BOARD AGAIN", C["accent"], parent=b)
    for i, line in enumerate(PAIR_GUIDE):
        text(s, IN, lines_y(i, 32), CW - 2 * IN, "md", line, C["muted"], parent=b)
    T.define("MO_GUIDE_H", guide_h)

    note = wrapped_lines(NOTE, CW - 2 * IN, 8.6)
    note_h = len(note) * 23 + 2 * IN
    b = block(s, "mo_note", note_h)
    card(s, 0, 0, CW, note_h, parent=b)
    for i, line in enumerate(note):
        text(s, IN, lines_y(i, IN), CW - 2 * IN, "md", line, C["muted"], parent=b)
    T.define("MO_NOTE_H", note_h)


# Assembly ----------------------------------------------------------------------------------------

BUILDERS = {
    "sy": systems,
    "sd": system,
    "al": incidents,
    "in": incident,
    "rd": readiness,
    "pf": profile,
    "mo": settings,
}
BLOCKS: dict[str, list[str]] = {}


def pages(s: Scene) -> None:
    """The page layer: the strip and the body, every screen hidden (AUTHORED DEFAULTS)."""
    T.lines.clear()
    BLOCKS.clear()
    s.add(
        {
            "type": "container",
            "name": "pg",
            "x": 0,
            "y": 0,
            "w": 480,
            "h": 480,
            "bind": "pg",
            "bind_target": "visible",
            "hidden": True,
        }
    )
    with s.within("pg"):
        chrome(s)
        s.add(
            {
                "type": "container",
                "name": "pg_view",
                "x": VIEW_X,
                "y": VIEW_Y,
                "w": CW,
                "h": VIEW_H,
                "clip_children": True,
            }
        )
        with s.within("pg_view"):
            s.add(
                {
                    "type": "container",
                    "name": "pg_scroll",
                    "x": 0,
                    "y": {"default": 0, "min": -SCROLL_H, "max": 0},
                    "w": CW,
                    "h": SCROLL_H,
                }
            )
            with s.within("pg_scroll"):
                message(s)
                for key in SCREENS:
                    s.add(
                        {
                            "type": "container",
                            "name": key,
                            "x": 0,
                            "y": 0,
                            "w": CW,
                            "h": SCROLL_H,
                            "bind": key,
                            "bind_target": "visible",
                            "hidden": True,
                        }
                    )
                    with s.within(key):
                        start = len(s.objects)
                        BUILDERS[key](s)
                        BLOCKS[key] = [o["name"] for o in s.objects[start:] if o.get("parent_name") == key]
    T.table("page_bool_fn", "PG_SCREEN_VIS", [vis_fn(k) for k in SCREENS])
    T.table("page_int_fn", "PG_SCROLL", [y_fn("pg_scroll")])
    # The chrome Home shares with the pages (gen_home.py): title, the line under it, the
    # Home group and the page layer, and the tabs (fill, border on/off, icon tint, label colour).
    T.table("page_text_fn", "CH_HEADING", [text_fn("title"), text_fn("sub")])
    T.table("page_bool_fn", "CH_LAYERS", [vis_fn("home"), vis_fn("pg")])
    tabs = ["home", "systems", "alerts", "ready", "more"]
    T.table("page_rgb_fn", "CH_TAB_FILL", [color_fn(f"nav_{t}") for t in tabs])
    T.table("page_bool_fn", "CH_TAB_LINE", [[vis_fn(f"nav_{t}_bon"), vis_fn(f"nav_{t}_boff")] for t in tabs])
    T.table(
        "page_rgb_fn",
        "CH_TAB_INK",
        [[f"gsp_home_nav_{t}_icon_set_tint_rgb888", color_fn(f"nav_{t}_ink")] for t in tabs],
    )
    for key, names in BLOCKS.items():
        T.table("page_block_t", f"{key.upper()}_BLOCKS", [[y_fn(n), vis_fn(n)] for n in names])
        for i, n in enumerate(names):
            T.define(f"BLK_{n.upper()}", i)


def header() -> str:
    defs = "\n".join(T.lines)
    enums = []
    for name, keys in PALETTES.items():
        members = ", ".join(f"PAL_{name.upper()}_{k.upper()}" for k in keys)
        enums.append(f"enum {{ {members}, PAL_{name.upper()}_COUNT }};")
    constants = [
        f"#define PG_CW {CW}",
        f"#define PG_IN {IN}",
        f"#define PG_VIEW_H {VIEW_H}",
        f"#define PG_SCROLL_H {SCROLL_H}",
        f"#define PG_GAP {GAP}",
        f"#define PG_VIEW_X {VIEW_X}",
        f"#define PG_VIEW_Y {VIEW_Y}",
        "#define PG_CARD_RADIUS 10",
    ]
    return (
        "// SPDX-License-Identifier: Apache-2.0\n#pragma once\n\n"
        "/* Generated by ui/gen_home.py (gen_pages.py): do not edit. The setters page_view.c drives,\n"
        " * by screen, block and slot, and the colour variants of each text in enum order. */\n\n"
        '#include "bundle_gsp.h"\n#include "page_types.h"\n\n'
        + "\n".join(constants)
        + "\n\n"
        + "\n".join(enums)
        + "\n\n"
        + defs
        + "\n"
    )
