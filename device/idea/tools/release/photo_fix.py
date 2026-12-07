"""Conservative photo clean-up for the two board photos: crop 4:3 around the board, neutral white balance from the
desk, gentle levels, mild unsharp mask. No generative or content-changing steps. Output: 1600x1200 JPEG, no metadata.

usage: photo_fix.py SRC OUT cx cy crop_h [rotate_deg]
"""

import sys

import numpy as np
from PIL import Image, ImageFilter, ImageOps

src, out = sys.argv[1], sys.argv[2]
cx, cy, crop_h = (int(v) for v in sys.argv[3:6])
rot = float(sys.argv[6]) if len(sys.argv) > 6 else 0.0
sharp = [float(v) for v in sys.argv[7].split(",")] if len(sys.argv) > 7 else [1.6, 70, 3]

im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
if rot:
    im = im.rotate(rot, resample=Image.BICUBIC, expand=False, fillcolor=(235, 235, 235))
crop_w = crop_h * 4 // 3
box = (cx - crop_w // 2, cy - crop_h // 2, cx - crop_w // 2 + crop_w, cy - crop_h // 2 + crop_h)
assert box[0] >= 0 and box[1] >= 0 and box[2] <= im.width and box[3] <= im.height, (box, im.size)
im = im.crop(box)

a = np.asarray(im).astype(np.float32)

# White balance: the desk is a neutral light grey. Use bright, low-saturation pixels outside the screen.
lum = a.mean(axis=2)
sat = a.max(axis=2) - a.min(axis=2)
desk = (lum > np.percentile(lum, 60)) & (sat < 40)
gains = a[desk].mean(axis=0)
gains = gains.mean() / gains
gains = 1 + (gains - 1) * 0.8  # most of the way to neutral, not all
a *= gains

# Levels: black point from the darkest 0.5 % (the screen's black), white point from the desk's 99.7 %.
lo = np.percentile(a, 0.5)
hi = np.percentile(a, 99.7)
a = (a - lo) * (255.0 / max(hi - lo, 1.0))
a = np.clip(a, 0, 255)

# A light S-curve for contrast (strength 0.12).
x = a / 255.0
a = 255.0 * (x + 0.12 * (x - 0.5) * (1 - np.abs(2 * x - 1)))
im = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))

im = im.resize((1600, 1200), Image.LANCZOS)
im = im.filter(ImageFilter.UnsharpMask(radius=sharp[0], percent=int(sharp[1]), threshold=int(sharp[2])))
im.save(out, "JPEG", quality=92, optimize=True, subsampling=0)  # no exif / icc passed: no metadata
print(out, im.size, "gains", np.round(gains, 3), "levels", round(float(lo), 1), round(float(hi), 1))
