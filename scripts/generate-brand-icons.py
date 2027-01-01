#!/usr/bin/env python3
"""Generate all yourOS Converging Threads brand icons from marketing/getyouros/favicon.svg.

Outputs:
  - app/public/favicon.svg (copied verbatim from canonical SVG)
  - app/public/apple-touch-icon-180.png (180x180 opaque #0E1320)
  - app/public/icon-192.png (192x192 rounded tile)
  - app/public/icon-512.png (512x512 rounded tile)
  - app/public/icon-512-maskable.png (512x512 opaque #0E1320, threads inside 80% safe circle)
  - ios/App/App/Assets.xcassets/AppIcon.appiconset/AppIcon-512@2x.png (1024x1024 opaque #0E1320)
  - desktop/src-tauri/icons/{32x32.png,128x128.png,128x128@2x.png,icon.png,icon.ico,icon.icns}

Run:
    uv run --no-project --with pillow==12.0.0 python scripts/generate-brand-icons.py [--preview-sheet <path>]
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
CANONICAL_SVG = ROOT / "marketing" / "getyouros" / "favicon.svg"
APP_PUBLIC = ROOT / "app" / "public"
IOS_ICON = ROOT / "ios" / "App" / "App" / "Assets.xcassets" / "AppIcon.appiconset" / "AppIcon-512@2x.png"
TAURI_ICONS = ROOT / "desktop" / "src-tauri" / "icons"

BG_NAVY = (14, 19, 32, 255)       # #0E1320
BORDER_SLATE = (51, 65, 85, 255)  # #334155
PINK = (236, 72, 153, 255)        # #EC4899
PURPLE = (139, 92, 246, 255)      # #8B5CF6
BLUE = (59, 130, 246, 255)        # #3B82F6


def _cubic_bezier(p0, p1, p2, p3, steps=48):
    pts = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = (mt**3) * p0[0] + 3 * (mt**2) * t * p1[0] + 3 * mt * (t**2) * p2[0] + (t**3) * p3[0]
        y = (mt**3) * p0[1] + 3 * (mt**2) * t * p1[1] + 3 * mt * (t**2) * p2[1] + (t**3) * p3[1]
        pts.append((x, y))
    return pts


def _draw_thick_polyline(draw: ImageDraw.ImageDraw, pts, width: float, color):
    """Draw a smooth round-capped, round-joined polyline using overlapping circles + quads."""
    r = width / 2.0
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        draw.line([(x0, y0), (x1, y1)], fill=color, width=max(1, round(width)))
    for x, y in pts:
        draw.ellipse([x - r, y - r, x + r, y + r], fill=color)


def render_mark(size: int, *, opaque_full_bleed: bool = False, scale_content: float = 1.0, show_border: bool = True) -> Image.Image:
    """Render the Converging Threads mark at `size x size` using 4x supersampling."""
    ss = 4
    w = size * ss
    img = Image.new("RGBA", (w, w), BG_NAVY if opaque_full_bleed else (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Map canonical 100x100 viewBox into supersampled canvas with optional safe-zone scale
    def tx(vx: float, vy: float) -> tuple[float, float]:
        cx, cy = 50.0, 50.0
        sx = cx + (vx - cx) * scale_content
        sy = cy + (vy - cy) * scale_content
        return (sx / 100.0 * w, sy / 100.0 * w)

    if not opaque_full_bleed:
        pad = 6.0 / 100.0 * w
        rad = 22.0 / 100.0 * w
        stroke_w = max(1, round(3.0 / 100.0 * w)) if show_border else 0
        draw.rounded_rectangle(
            [pad, pad, w - pad, w - pad],
            radius=rad,
            fill=BG_NAVY,
            outline=BORDER_SLATE if show_border else None,
            width=stroke_w,
        )

    # Slightly thicker stroke at tiny sizes so the 3 threads stay crisp at 16px-32px
    stroke_vb = 9.2 if size <= 32 else 8.4
    stroke_px = stroke_vb * scale_content / 100.0 * w

    # Top pink thread: M22 30 H42 C51 30 55 44 65 44 H78
    pink_pts = [tx(22, 30), tx(42, 30)] + [
        tx(x, y) for x, y in _cubic_bezier((42, 30), (51, 30), (55, 44), (65, 44))
    ] + [tx(78, 44)]
    # Middle purple thread: M22 50 H78
    purple_pts = [tx(22, 50), tx(78, 50)]
    # Bottom blue thread: M22 70 H42 C51 70 55 56 65 56 H78
    blue_pts = [tx(22, 70), tx(42, 70)] + [
        tx(x, y) for x, y in _cubic_bezier((42, 70), (51, 70), (55, 56), (65, 56))
    ] + [tx(78, 56)]

    _draw_thick_polyline(draw, pink_pts, stroke_px, PINK)
    _draw_thick_polyline(draw, purple_pts, stroke_px, PURPLE)
    _draw_thick_polyline(draw, blue_pts, stroke_px, BLUE)

    out = img.resize((size, size), Image.Resampling.LANCZOS)
    if opaque_full_bleed:
        return out.convert("RGB")
    return out


def build_icns(master_1024: Image.Image, dest: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "AppIcon.iconset"
        iconset.mkdir()
        for points in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                suffix = "" if scale == 1 else "@2x"
                px = points * scale
                master_1024.resize((px, px), Image.Resampling.LANCZOS).save(
                    iconset / f"icon_{points}x{points}{suffix}.png"
                )
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(dest)], check=True)


def write_preview_sheet(dest: Path) -> None:
    """Save a visual QA sheet showing 16px, 24px, 32px, maskable 80% safe circle, and iOS 1024px."""
    sheet = Image.new("RGBA", (920, 340), (248, 250, 252, 255))
    draw = ImageDraw.Draw(sheet)

    # Small sizes on light and dark strips
    draw.rectangle([20, 20, 300, 140], fill=(255, 255, 255, 255), outline=(203, 213, 225, 255))
    draw.rectangle([20, 160, 300, 280], fill=(14, 19, 32, 255), outline=(51, 65, 85, 255))
    x_pos = 44
    for sz in (16, 24, 32, 64):
        im = render_mark(sz, opaque_full_bleed=False)
        sheet.alpha_composite(im, (x_pos, 80 - sz // 2))
        sheet.alpha_composite(im, (x_pos, 220 - sz // 2))
        x_pos += sz + 24

    # Maskable 512 scaled to 240 with 80% safe-zone dashed ring
    maskable = render_mark(240, opaque_full_bleed=True, scale_content=0.76).convert("RGBA")
    sheet.alpha_composite(maskable, (340, 40))
    inset = int(240 * 0.10)  # 80% diameter circle
    draw.ellipse([340 + inset, 40 + inset, 340 + 240 - inset, 40 + 240 - inset], outline=(236, 72, 153, 220), width=2)

    # iOS 1024 scaled to 240
    ios_prev = render_mark(240, opaque_full_bleed=True, scale_content=0.92).convert("RGBA")
    sheet.alpha_composite(ios_prev, (620, 40))

    dest.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(dest)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--preview-sheet", type=Path, default=None)
    args = parser.parse_args()

    assert CANONICAL_SVG.exists(), f"Missing canonical SVG: {CANONICAL_SVG}"

    # 1. Web / PWA icons
    shutil.copyfile(CANONICAL_SVG, APP_PUBLIC / "favicon.svg")
    render_mark(180, opaque_full_bleed=True, scale_content=0.90).save(APP_PUBLIC / "apple-touch-icon-180.png")
    render_mark(192, opaque_full_bleed=False).save(APP_PUBLIC / "icon-192.png")
    render_mark(512, opaque_full_bleed=False).save(APP_PUBLIC / "icon-512.png")
    # Maskable icon: all artwork comfortably inside the central 80% safe circle
    render_mark(512, opaque_full_bleed=True, scale_content=0.76).save(APP_PUBLIC / "icon-512-maskable.png")

    # 2. iOS 1024x1024 opaque App Store icon (also feeds scripts/make-mac-art.py)
    render_mark(1024, opaque_full_bleed=True, scale_content=0.92).save(IOS_ICON)

    # 3. Windows / Linux Tauri desktop icons (6 files)
    if TAURI_ICONS.exists():
        render_mark(32, opaque_full_bleed=False).save(TAURI_ICONS / "32x32.png")
        render_mark(128, opaque_full_bleed=False).save(TAURI_ICONS / "128x128.png")
        render_mark(256, opaque_full_bleed=False).save(TAURI_ICONS / "128x128@2x.png")
        master_512 = render_mark(512, opaque_full_bleed=False)
        master_512.save(TAURI_ICONS / "icon.png")
        master_512.save(
            TAURI_ICONS / "icon.ico",
            format="ICO",
            sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
        )
        master_1024 = render_mark(1024, opaque_full_bleed=False)
        build_icns(master_1024, TAURI_ICONS / "icon.icns")

    if args.preview_sheet:
        write_preview_sheet(args.preview_sheet)

    print("Generated Web, PWA, iOS, and Tauri desktop icons from canonical Converging Threads mark.")


if __name__ == "__main__":
    main()
