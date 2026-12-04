"""Draw the IDEA icon (release/icon.png): the Home screen's segmented ring, small.

Colours are the console's own (steel ring, one amber segment for "something needs
you", ice centre) on its dark panel. The packager scales it to 64x64 RGBA.
Run: python3 tools/release/make_icon.py
"""
import math
import pathlib

from PIL import Image, ImageDraw

OUT = pathlib.Path(__file__).resolve().parents[2] / "release" / "icon.png"
S = 1024  # drawn large, reduced once (smooth edges)
BG, EDGE = (16, 22, 27, 255), (49, 65, 74, 255)
STEEL, DIM, ICE, AMBER = (206, 215, 222, 255), (107, 130, 140, 255), (140, 203, 222, 255), (247, 170, 49, 255)


def arc(draw, r, width, start, end, colour):
    c = S / 2
    draw.arc((c - r, c - r, c + r, c + r), start, end, fill=colour, width=width)


def main() -> None:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((24, 24, S - 24, S - 24), radius=220, fill=BG, outline=EDGE, width=14)
    # Outer ring: eight segments, the one at about two o'clock amber.
    for i in range(8):
        start = -90 + i * 45 + 5
        arc(d, 360, 74, start, start + 35, AMBER if i == 1 else STEEL)
    arc(d, 262, 18, 0, 360, DIM)        # inner track
    arc(d, 262, 18, -90, 150, ICE)      # inner progress
    c = S / 2
    d.ellipse((c - 70, c - 70, c + 70, c + 70), fill=ICE)  # the "eye"
    img.resize((256, 256), Image.LANCZOS).save(OUT, optimize=True)
    print(OUT, OUT.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
