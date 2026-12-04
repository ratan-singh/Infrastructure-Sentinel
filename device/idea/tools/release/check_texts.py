"""Check release/texts.json against the device's name and description boxes.

Uses the packager's own layout (esp-mosaico-utils shared/ideas), so a pass here means
`mosaico.py project package` will accept the text. Run with the Python used for packaging:
    python tools/release/check_texts.py   # a Python with requirements-ideas.txt and libraqm
"""
import json
import pathlib
import sys

APP = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(APP.parents[1] / "submodule/esp-mosaico-utils/shared"))
from ideas.font import Font  # noqa: E402

FONT = APP / "release/fonts/sentinel-text-sc.ttf"
texts = json.loads((APP / "release/texts.json").read_text(encoding="utf-8"))
bad = 0
for lang, t in texts.items():
    for key, px, box in (("name", 28, (328, 84)), ("description", 20, (416, 176))):
        try:
            Font(FONT, px, lang).layout(t[key], *box)
            print(f"{lang} {key}: fits ({len(t[key].encode())} bytes)")
        except ValueError as e:
            bad += 1
            print(f"{lang} {key}: {e}")
sys.exit(1 if bad else 0)
