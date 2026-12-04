"""Subset Noto Sans SC to the IDEA's name and description glyphs (release/fonts/).

The device presentations (release/texts.json) need one font with Latin and Chinese
glyphs. Noto Sans SC (SIL OFL 1.1) has both; it is 10 MB, so only the characters in
texts.json plus printable ASCII are kept. A subset is a Modified Version under the
OFL and its copyright line reserves the name "Source", so the subset is renamed
"Sentinel Text SC". Rerun after editing texts.json:

    uv run --with fonttools==4.* python3 tools/release/make_font.py [SOURCE.ttf]

SOURCE defaults to the copy LVGL ships in managed_components (lvgl__lvgl).
"""
import json
import pathlib
import shutil
import sys

from fontTools import subset
from fontTools.ttLib import TTFont

APP = pathlib.Path(__file__).resolve().parents[2]
NOTO = APP / "managed_components/lvgl__lvgl/tests/src/test_files/fonts/noto"
OUT = APP / "release/fonts/sentinel-text-sc.ttf"
FAMILY = "Sentinel Text SC"


def main() -> None:
    source = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else NOTO / "NotoSansSC-Regular.ttf"
    texts = json.loads((APP / "release/texts.json").read_text(encoding="utf-8"))
    chars = {chr(c) for c in range(0x20, 0x7F)}
    for lang in texts.values():
        chars.update(lang["name"] + lang["description"])
    chars.discard("\n")
    font = TTFont(source)
    opts = subset.Options()
    opts.name_IDs = ["*"]
    opts.name_languages = ["*"]
    opts.notdef_outline = True
    sub = subset.Subsetter(opts)
    sub.populate(text="".join(sorted(chars)))
    sub.subset(font)
    missing = [ch for ch in chars if ord(ch) not in font.getBestCmap()]
    if missing:
        sys.exit(f"font lacks: {''.join(missing)!r}")
    names = font["name"]
    for rec in list(names.names):
        if rec.nameID in (1, 3, 4, 16, 21):
            names.setName(FAMILY, rec.nameID, rec.platformID, rec.platEncID, rec.langID)
        elif rec.nameID in (6, 20):
            names.setName("SentinelTextSC-Regular", rec.nameID, rec.platformID, rec.platEncID, rec.langID)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    font.save(OUT)
    shutil.copyfile(NOTO / "OFL.txt", OUT.parent / "OFL-NotoSansSC.txt")
    print(f"{OUT.name}: {len(chars)} characters, {OUT.stat().st_size} bytes")


if __name__ == "__main__":
    main()
