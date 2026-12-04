"""Draw the mosaico.ai cover posters (release/covers/) from simulator screenshots.

Each cover is a 1600x1200 poster in the console's own palette and fonts: a headline,
one line under it, up to three short labels, and one or two real screens of the console
(from `python tools/sim/capture.py --out DIR`, which runs the device's C code on made-up
data: no real hosts or addresses). Photos of the board can replace them later.

    python3 tools/release/make_covers.py SIM_DIR
"""
import pathlib
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont

APP = pathlib.Path(__file__).resolve().parents[2]
FONTS = APP / "components/app_sentinel/ui/fonts"
OUT = APP / "release/covers"
W, H = 1600, 1200
BG, PANEL, EDGE = (8, 12, 16), (16, 22, 27), (49, 65, 74)
STEEL, DIM, ICE, AMBER, RED = (206, 215, 222), (107, 130, 140), (140, 203, 222), (247, 170, 49), (255, 89, 74)

COVERS = [
    ("01-home", "YOUR LAB AT A GLANCE", "Every host and service Sentinel watches, on one ring.",
     ["Live every 15 s", "Worst first", "Amber and red only for problems"], ["critical.png"]),
    ("02-voice", "IT TELLS YOU", "Critical alerts are spoken, with the screen taken over.",
     ["Chime, then the sentence", "Hold to acknowledge", "Or later"], ["takeover-speaking.png"]),
    ("03-incident", "HOLD TO ACKNOWLEDGE", "The incident, its timeline and evidence, in hand.",
     ["Stops the reminders", "Shows who acknowledged", "Suggested checks, never run"],
     ["pages-critical-alerts.png", "incident-hold.png"]),
    ("04-systems", "WORST FIRST", "Hosts and services, with the problems on top.",
     ["CPU, memory, disk, temperature", "The last hour", "Why it is amber or red"],
     ["pages-critical-systems.png", "pages-critical-host.png"]),
    ("05-ready", "READY OR NOT", "Is the test bench ready? One ring per readiness profile.",
     ["Every requirement checked", "Hold to re-check now", "UNKNOWN when evidence is missing"],
     ["pages-critical-ready.png", "pages-critical-profile.png"]),
    ("06-pair", "PAIR IN A MINUTE", "A one-time code from the dashboard. No typing tokens.",
     ["sentinel_server", "sentinel_code", "Works once, expires in 10 min"], ["pairing.png", "healthy.png"]),
]


def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS / name), size)


def screen(path: pathlib.Path, size: int) -> Image.Image:
    """A round board screen: the 480x480 capture in a dark bezel with a soft shadow."""
    shot = Image.open(path).convert("RGB").resize((size, size), Image.LANCZOS)
    pad = 28
    tile = Image.new("RGBA", (size + 2 * pad, size + 2 * pad), (0, 0, 0, 0))
    shadow = Image.new("RGBA", tile.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((pad, pad + 14, pad + size, pad + size + 14), 64, fill=(0, 0, 0, 170))
    tile.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(18)))
    d = ImageDraw.Draw(tile)
    d.rounded_rectangle((pad - 14, pad - 14, pad + size + 14, pad + size + 14), 70, fill=(24, 30, 36), outline=EDGE, width=3)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size, size), 56, fill=255)
    tile.paste(shot, (pad, pad), mask)
    return tile


def cover(sim: pathlib.Path, key: str, title: str, line: str, labels: list[str], shots: list[str]) -> None:
    img = Image.new("RGBA", (W, H), BG + (255,))
    d = ImageDraw.Draw(img)
    for r in range(0, 900, 60):  # faint tick rings, as on the console
        d.ellipse((1200 - r, 600 - r, 1200 + r, 600 + r), outline=(14, 20, 25), width=2)
    d.text((96, 96), "INFRASTRUCTURE SENTINEL", font=font("rajdhani-bold.ttf", 34), fill=DIM)
    d.text((96, 150), title, font=font("sentinel-display-bold.ttf", 64), fill=STEEL)
    d.text((96, 248), line, font=font("rajdhani-semibold.ttf", 40), fill=ICE)
    y = 360
    for i, label in enumerate(labels):
        d.rounded_rectangle((96, y, 112, y + 16), 4, fill=AMBER if i == 0 else EDGE)
        d.text((134, y - 14), label, font=font("rajdhani-semibold.ttf", 34), fill=STEEL)
        y += 66
    if len(shots) == 1:
        tile = screen(sim / shots[0], 640)
        img.alpha_composite(tile, (W - tile.width - 110, H - tile.height - 120))
    else:
        a, b = screen(sim / shots[0], 520), screen(sim / shots[1], 520)
        img.alpha_composite(a, (96, H - a.height - 70))
        img.alpha_composite(b, (W - b.width - 96, H - b.height - 150))
    d = ImageDraw.Draw(img)
    d.text((96, H - 56), "ESP-Mosaico IDEA  -  open source: github.com/ratan-singh/Infrastructure-Sentinel",
           font=font("rajdhani-semibold.ttf", 26), fill=DIM)
    OUT.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(OUT / f"{key}.png", optimize=True)


def main() -> None:
    sim = pathlib.Path(sys.argv[1])
    for c in COVERS:
        cover(sim, *c)
        print(OUT / f"{c[0]}.png")


if __name__ == "__main__":
    main()
