#!/usr/bin/env python3
"""Draw the Mac app icon and the background of the drag-to-Applications window.

Run only when the art changes; the results are committed in macos/Resources:

    uv run --no-project --with pillow==12.0.0 --with brotli --with fonttools \
        python scripts/make-mac-art.py
"""

from __future__ import annotations

import io
import subprocess
import tempfile
from pathlib import Path

from fontTools.ttLib import TTFont
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "macos" / "Resources"
MARK = ROOT / "ios/App/App/Assets.xcassets/AppIcon.appiconset/AppIcon-512@2x.png"
FONTS = ROOT / "app" / "public" / "fonts"

# Must match window_rect and icon_locations in scripts/mac-dmg-settings.py.
WINDOW = (660, 420)
APP_X, APPS_X, ICON_Y = 180, 480, 205

INK = (15, 23, 42)
SOFT_INK = (71, 85, 105)


def font(px: int, weight: int) -> ImageFont.FreeTypeFont:
    loaded = TTFont(FONTS / "inter-latin.woff2")
    loaded.flavor = None
    raw = io.BytesIO()
    loaded.save(raw)
    raw.seek(0)
    result = ImageFont.truetype(raw, px)
    axes = [
        weight if axis["name"] == b"Weight" else axis["default"] for axis in result.get_variation_axes()
    ]
    result.set_variation_by_axes(axes)
    return result


def draw_icon() -> None:
    """Converging Threads mark on Apple's rounded-square tile (824 px tile in a 1024 px canvas)."""
    ss = 2
    canvas, tile, radius = 1024 * ss, 824 * ss, 185 * ss
    inset = (canvas - tile) // 2
    mask = Image.new("L", (canvas, canvas), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [inset, inset, inset + tile - 1, inset + tile - 1], radius=radius, fill=255
    )
    art = Image.new("RGBA", (canvas, canvas), (14, 19, 32, 255))
    mark = Image.open(MARK).convert("RGBA").resize((tile, tile), Image.Resampling.LANCZOS)
    art.paste(mark, (inset, inset))
    art.putalpha(mask)

    shadow = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    shadow.putalpha(mask.point(lambda v: v * 30 // 100))
    shadow = ImageChops.offset(shadow, 0, 10 * ss).filter(ImageFilter.GaussianBlur(10 * ss))
    master = Image.alpha_composite(shadow, art).resize((1024, 1024), Image.Resampling.LANCZOS)

    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "AppIcon.iconset"
        iconset.mkdir()
        for points in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                suffix = "" if scale == 1 else "@2x"
                px = points * scale
                master.resize((px, px), Image.Resampling.LANCZOS).save(
                    iconset / f"icon_{points}x{points}{suffix}.png"
                )
        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(OUT / "AppIcon.icns")], check=True
        )


def vertical_gradient(size: tuple[int, int], stops: list[tuple[float, tuple[int, int, int]]]) -> Image.Image:
    width, height = size
    strip = Image.new("RGB", (1, height))
    for y in range(height):
        t = y / (height - 1)
        for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
            if t <= t1:
                k = (t - t0) / (t1 - t0)
                strip.putpixel((0, y), tuple(round(a + (b - a) * k) for a, b in zip(c0, c1)))
                break
    return strip.resize(size)


def draw_background() -> None:
    """Clean flat cool-white DMG background matching getyouros.com Light Mode."""
    s = 4  # draw at 4x, save at 2x and 1x
    w, h = WINDOW[0] * s, WINDOW[1] * s
    img = Image.new("RGBA", (w, h), (248, 250, 252, 255))

    draw = ImageDraw.Draw(img)
    # Subtle top accent bar in pink -> purple -> blue (3px tall)
    bar_h = 3 * s
    third = w // 3
    draw.rectangle([0, 0, third, bar_h], fill=(236, 72, 153, 255))
    draw.rectangle([third, 0, third * 2, bar_h], fill=(139, 92, 246, 255))
    draw.rectangle([third * 2, 0, w, bar_h], fill=(59, 130, 246, 255))

    title = font(25 * s, 700)
    note = font(13 * s, 500)
    draw.text((w // 2, 52 * s), "Drag yourOS into Applications", font=title, fill=INK, anchor="mm")
    draw.text(
        (w // 2, 362 * s),
        "Or just double-click yourOS and it will move itself.",
        font=note,
        fill=SOFT_INK,
        anchor="mm",
    )

    # Arrow centered in the gap between the two icons.
    mid, y = (APP_X + APPS_X) // 2 * s, ICON_Y * s
    half, stroke, head = 36 * s, 7 * s, 17 * s
    tip = mid + half
    draw.line([(mid - half, y), (tip, y)], fill=INK, width=stroke)
    draw.line([(tip - head, y - head), (tip, y), (tip - head, y + head)], fill=INK, width=stroke, joint="curve")
    r = stroke // 2
    for x, cy in ((mid - half, y), (tip, y), (tip - head, y - head), (tip - head, y + head)):
        draw.ellipse([x - r, cy - r, x + r, cy + r], fill=INK)

    flat = img.convert("RGB")
    for scale, name in ((1, "dmg-background.png"), (2, "dmg-background@2x.png")):
        flat.resize((WINDOW[0] * scale, WINDOW[1] * scale), Image.Resampling.LANCZOS).save(
            OUT / name, dpi=(72 * scale, 72 * scale), optimize=True
        )


if __name__ == "__main__":
    draw_icon()
    draw_background()
    print(f"Wrote AppIcon.icns and dmg-background art to {OUT}")
