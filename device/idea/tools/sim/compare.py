#!/usr/bin/env python3
"""Put simulator captures beside the owner-approved renders of the Lua console v3.

The renders (3x, 1440x1440: 01-home.png .. 09-takeover.png) are not part of this
project; point --references at their folder. Each pair is written as one image,
the render scaled to 480x480 on the left and the capture on the right, into
build-sim/compare/. The data differ (the captures use the synthetic fixtures with
made-up names); compare the layout, type and colour, not the values.

    python tools/sim/compare.py --references ~/Downloads/sentinel-mosaico-covers/board
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[2]
CAPTURES = APP / "build-sim/captures"
OUT = APP / "build-sim/compare"

# (render name pattern, which match in name order, capture). The two host renders carry
# lab host names, so they are found by pattern: the healthy one sorts first, then the one
# with temperature and swap.
PAIRS = [
    ("01-home.png", 0, "critical.png"),
    ("02-systems.png", 0, "pages-critical-systems.png"),
    ("03-host-*[0-9].png", 1, "pages-critical-host.png"),
    ("03-host-*[0-9].png", 0, "pages-healthy-host.png"),
    ("04-alerts.png", 0, "pages-critical-alerts.png"),
    ("05-incident.png", 0, "pages-critical-incident.png"),
    ("06-ready.png", 0, "pages-critical-ready.png"),
    ("07-profile.png", 0, "pages-healthy-profile.png"),
    ("08-more.png", 0, "pages-critical-more.png"),
    ("09-takeover.png", 0, "takeover-reminder.png"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--references", type=Path, required=True, help="folder of the approved renders")
    parser.add_argument("--captures", type=Path, default=CAPTURES)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    try:
        from PIL import Image, ImageDraw  # noqa: PLC0415 (optional tool dependency)
    except ImportError:
        print("Pillow is needed: pip install pillow", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    made = 0
    for pattern, index, capture in PAIRS:
        found = sorted(args.references.glob(pattern))
        ref_path, cap_path = found[index] if index < len(found) else None, args.captures / capture
        if ref_path is None or not cap_path.is_file():
            print(f"skip {capture}: {'render' if ref_path is None else 'capture'} missing")
            continue
        reference = ref_path.name
        ref = Image.open(ref_path).convert("RGB").resize((480, 480), Image.LANCZOS)
        cap = Image.open(cap_path).convert("RGB").resize((480, 480))
        pair = Image.new("RGB", (480 * 2 + 12, 480 + 24), (0, 0, 0))
        pair.paste(ref, (0, 24))
        pair.paste(cap, (480 + 12, 24))
        draw = ImageDraw.Draw(pair)
        draw.text((6, 6), f"render: {reference}", fill=(200, 200, 200))
        draw.text((480 + 18, 6), f"simulator: {capture}", fill=(200, 200, 200))
        out = args.out / f"{Path(reference).stem}.png"
        pair.save(out)
        made += 1
        print(out)
    return 0 if made else 1


if __name__ == "__main__":
    raise SystemExit(main())
