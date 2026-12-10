"""Generate every Android brand asset from a single square logo.

Source : admin_web/static/logo.png
Output : app/src/main/res/... (launcher icons, adaptive layers, in-app logo)

Run from the apk/ folder:  python tools/make_brand_assets.py
"""

from __future__ import annotations

import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT.parent / "admin_web" / "static" / "logo.png"
RES = ROOT / "app" / "src" / "main" / "res"

SS = 4  # supersampling factor for smooth corners


def load_source() -> Image.Image:
    return Image.open(SRC).convert("RGB")


def _rounded_mask(size: int, radius_frac: float) -> Image.Image:
    big = size * SS
    mask = Image.new("L", (big, big), 0)
    d = ImageDraw.Draw(mask)
    d.rounded_rectangle((0, 0, big - 1, big - 1), radius=int(big * radius_frac), fill=255)
    return mask.resize((size, size), Image.LANCZOS)


def _circle_mask(size: int) -> Image.Image:
    big = size * SS
    mask = Image.new("L", (big, big), 0)
    d = ImageDraw.Draw(mask)
    d.ellipse((0, 0, big - 1, big - 1), fill=255)
    return mask.resize((size, size), Image.LANCZOS)


def rounded_logo(src: Image.Image, size: int, radius_frac: float = 0.22) -> Image.Image:
    art = src.resize((size, size), Image.LANCZOS).convert("RGBA")
    art.putalpha(_rounded_mask(size, radius_frac))
    return art


def circle_logo(src: Image.Image, size: int) -> Image.Image:
    art = src.resize((size, size), Image.LANCZOS).convert("RGBA")
    art.putalpha(_circle_mask(size))
    return art


def adaptive_layers(src: Image.Image, canvas: int = 432) -> tuple[Image.Image, Image.Image]:
    """Return (background, foreground) for an adaptive icon.

    The foreground is the artwork scaled down inside the 66dp safe zone with a
    soft-edged rounded mask, and the background is a heavily blurred copy of
    the same artwork, so the two layers blend into one continuous image.
    """
    bg = src.resize((canvas, canvas), Image.LANCZOS).filter(ImageFilter.GaussianBlur(canvas / 11))

    scale = 0.74
    inner = int(canvas * scale)
    tile = src.resize((inner, inner), Image.LANCZOS).convert("RGBA")
    tile.putalpha(_rounded_mask(inner, 0.30).filter(ImageFilter.GaussianBlur(inner / 90)))

    fg = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    off = (canvas - inner) // 2
    fg.paste(tile, (off, off), tile)
    return bg.convert("RGBA"), fg


def main() -> None:
    src = load_source()

    # ---- in-app logo (rounded square, matches the old icon look) ----
    nodpi = RES / "drawable-nodpi"
    nodpi.mkdir(parents=True, exist_ok=True)
    rounded_logo(src, 512).save(nodpi / "brand_logo.png", optimize=True)

    # ---- adaptive icon layers ----
    bg, fg = adaptive_layers(src)
    bg.save(nodpi / "ic_launcher_bg.png", optimize=True)
    fg.save(nodpi / "ic_launcher_fg.png", optimize=True)

    # ---- legacy launcher icons ----
    densities = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}
    for bucket, px in densities.items():
        out = RES / f"mipmap-{bucket}"
        out.mkdir(parents=True, exist_ok=True)
        rounded_logo(src, px).save(out / "ic_launcher.png", optimize=True)
        circle_logo(src, px).save(out / "ic_launcher_round.png", optimize=True)

    print("brand assets written to", RES)


if __name__ == "__main__":
    main()
