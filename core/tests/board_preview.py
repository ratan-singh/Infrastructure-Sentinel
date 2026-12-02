"""Render a board screen dumped by tests/test_board_runtime.py as HTML, for looking at the layout without the board.

The board's LVGL is replaced by absolutely positioned boxes with the same coordinates, sizes, colours, radii, fonts
and texts; the body's flex column becomes a CSS flex column. It is an approximation (the board's TTF font and its
text metrics differ a little), good enough to catch overlaps, overflow and colour mistakes.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

LINE_H = {16: 24, 20: 29, 24: 35, 36: 52}
# Console v3 faces (device/app/fonts), drawn here with the same families from Google Fonts.
FAMILY = {
    "sentinel-display-bold": "font-family:Orbitron,sans-serif;font-weight:700",
    "rajdhani-semibold": "font-family:Rajdhani,sans-serif;font-weight:600",
    "rajdhani-bold": "font-family:Rajdhani,sans-serif;font-weight:700",
}


def _style(n: dict[str, Any]) -> dict[str, Any]:
    o, st = n["opts"], n["style"]
    size = n.get("size") or {}
    return {
        "w": size.get("w", o.get("w")),
        "h": size.get("h", o.get("h")),
        "bg": st.get("bg_color", o.get("bg_color")),
        "fg": st.get("text_color", o.get("text_color")),
        "border": st.get("border_color", o.get("border_color")),
        "border_w": o.get("border_width", 0),
        "radius": o.get("radius", 0),
        "bg_opa": o.get("bg_opa"),
    }


def _render(n: dict[str, Any], in_flex: bool) -> str:
    s, o = _style(n), n["opts"]
    css: list[str] = []
    if not in_flex:
        css.append("position:absolute")
        a = n.get("align")
        if a and a["name"] == "top_right":
            css += [f"right:{-int(a['x'])}px", f"top:{int(a['y'])}px"]
        elif a and a["name"] == "top_mid":
            css += [f"left:calc(50% + {int(a['x'])}px)", f"top:{int(a['y'])}px", "transform:translateX(-50%)"]
        elif a and a["name"] == "center":
            css += ["left:50%", "top:50%", "transform:translate(-50%,-50%)"]
        else:
            css += [f"left:{int(o.get('x') or 0)}px", f"top:{int(o.get('y') or 0)}px"]
    else:
        css.append("position:relative;flex:none")
    if n["kind"] == "line":
        pts = n.get("points") or []
        if len(pts) < 2:
            return ""
        width = o.get("line_width", 1)
        w = max(p.get("x", 0) for p in pts) + width + 2
        h = max(p.get("y", 0) for p in pts) + width + 2
        poly = " ".join(f"{p.get('x', 0)},{p.get('y', 0)}" for p in pts)
        color = n["style"].get("line_color", o.get("line_color", "#fff"))
        opacity = (o.get("opa") or 255) / 255
        return (
            f'<svg style="{";".join(css)};overflow:visible" width="{w}" height="{h}"><polyline points="{poly}" '
            f'fill="none" stroke="{color}" stroke-width="{width}" stroke-opacity="{opacity:.2f}"/></svg>'
        )
    if n["kind"] == "screen":
        s["w"], s["h"] = 480, (None if n.get("tall") else 480)
    if s["w"] is not None:
        css.append(f"width:{int(s['w'])}px")
    if s["h"] is not None:
        css.append(f"height:{int(s['h'])}px")
    elif n["kind"] == "screen":
        css.append("min-height:480px")
    if n["kind"] in ("object", "button", "screen"):
        if s["bg"] and s["bg_opa"] != 0:
            css.append(f"background:{s['bg']}")
        if s["border_w"]:
            css.append(f"border:{int(s['border_w'])}px solid {s['border']};box-sizing:border-box")
        if s["radius"]:
            css.append(f"border-radius:{int(s['radius'])}px")
        if not (n.get("flex") or (n["kind"] == "screen" and n.get("tall"))):
            css.append("overflow:hidden")
    font = n.get("font") or 20
    family = FAMILY.get(n.get("family") or "", "")
    if family:
        css.append(family)
    inner = ""
    if n["kind"] == "label":
        css += [
            f"font-size:{font}px",
            f"line-height:{LINE_H.get(font, font * 1.4)}px",
            f"color:{s['fg'] or '#fff'}",
            "white-space:pre",
        ]
        inner = html.escape(n["text"])
    elif n["kind"] == "button" and n["text"]:
        css += [
            "display:flex",
            "align-items:center",
            "justify-content:center",
            f"font-size:{font}px",
            f"color:{s['fg'] or '#fff'}",
            "white-space:pre",
        ]
        inner = html.escape(n["text"])
    if n.get("flex"):
        css += ["display:flex", "flex-direction:column", "gap:10px", "overflow-y:auto", "overflow-x:hidden"]
    kids = "".join(_render(c, bool(n.get("flex"))) for c in n["children"])
    return f'<div style="{";".join(css)}">{inner}{kids}</div>'


def write_preview(folder: Path, name: str, tree: dict[str, Any]) -> None:
    """Two pages: the screen as the board shows it (480 x 480), and the same with the whole scrolled body."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(tree))
    head = (
        '<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="https://fonts.googleapis.com/css2?'
        'family=Orbitron:wght@700&family=Rajdhani:wght@600;700&display=swap"><style>body{margin:0;background:#000;'
        'font-family:"Noto Sans SC","Noto Sans","Helvetica Neue",Arial,sans-serif}</style>'
    )
    screen = _render(tree, False).replace("position:absolute;left:0px;top:0px", "position:relative", 1)
    (folder / f"{name}.html").write_text(
        head
        + f'<div style="width:480px;height:480px;position:relative;background:{tree["style"].get("bg_color")}">'
        + screen
        + "</div>"
    )
    tall = json.loads(json.dumps(tree))

    def unclip(n: dict[str, Any]) -> None:
        if n.get("flex"):
            n["opts"]["h"] = None
        for c in n["children"]:
            unclip(c)

    unclip(tall)
    tall["tall"] = True
    # The footer and the tabs are pinned to the bottom of the real screen; the tall view shows the body alone.
    tall["children"] = [c for c in tall["children"] if (c["opts"].get("y") or 0) < 400]
    (folder / f"{name}-full.html").write_text(
        head
        + f'<div style="width:480px;position:relative;background:{tree["style"].get("bg_color")}">'
        + _render(tall, False)
        .replace("position:absolute;left:0px;top:0px", "position:relative", 1)
        .replace("overflow-y:auto", "overflow:visible")
        + "</div>"
    )
