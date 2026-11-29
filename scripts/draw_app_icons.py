"""Draws the board's app icons (UX phase 4). The PNGs are committed; run again only to redraw them:

    uvx --with pillow python scripts/draw_app_icons.py src/desk/static
"""
import sys
from PIL import Image, ImageDraw

out = sys.argv[1]
DARK, LIGHT, ACCENT = (36, 36, 36), (255, 255, 255), (74, 222, 128)


def glyph(d, size, scale):
    # A briefcase (the sidebar's icon) with a check: "the right job".
    s = size * scale / 24
    ox = oy = size * (1 - scale) / 2
    w = max(2, round(1.7 * s))
    def p(x, y): return (ox + x * s, oy + y * s)
    d.rounded_rectangle([p(3.5, 7), p(20.5, 20)], radius=3 * s, outline=LIGHT, width=w)
    d.rounded_rectangle([p(8.5, 3.6), p(15.5, 7.6)], radius=1.4 * s, outline=LIGHT, width=w)
    d.line([p(8.6, 13.6), p(11, 16), p(15.6, 11.4)], fill=ACCENT, width=w, joint="curve")


def icon(size, *, maskable=False, rounded=True):
    scale = 4
    big = size * scale
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if maskable or not rounded:
        d.rectangle([0, 0, big, big], fill=DARK)
    else:
        d.rounded_rectangle([0, 0, big - 1, big - 1], radius=big * 0.22, fill=DARK)
    # Maskable: the glyph inside the 80 % safe circle.
    glyph(d, big, 0.56 if maskable else 0.72)
    return img.resize((size, size), Image.LANCZOS)


icon(192).save(f"{out}/icon-192.png", optimize=True)
icon(512).save(f"{out}/icon-512.png", optimize=True)
icon(512, maskable=True).save(f"{out}/icon-maskable-512.png", optimize=True)
icon(180, rounded=False).convert("RGB").save(f"{out}/apple-touch-icon.png", optimize=True)
icon(32).save(f"{out}/favicon-32.png", optimize=True)
