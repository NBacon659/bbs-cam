"""Regenerate the icon and installer artwork from the logo.

    python tools/make_assets.py [path/to/logo.png]

The source is a square, transparent PNG render of bbs_cam/assets/logo.svg
(defaults to the copy already in bbs_cam/assets). Outputs are committed, so
this only needs running when the logo changes.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "bbs_cam" / "assets"
INSTALLER = ROOT / "installer"

BG = (13, 15, 20)
BLUE = (61, 139, 255)
ORANGE = (255, 140, 26)
TEXT = (232, 235, 242)
DIM = (138, 147, 166)


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    for name in (("segoeuib.ttf",) if bold else ("segoeui.ttf",)) + ("arial.ttf",):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def paste_logo(canvas: Image.Image, logo: Image.Image, size: int, x: int, y: int) -> None:
    small = logo.resize((size, size), Image.LANCZOS)
    canvas.paste(small, (x, y), small)


def bar(draw: ImageDraw.ImageDraw, x0: int, x1: int, y: int, h: int) -> None:
    mid = (x0 + x1) // 2
    draw.rectangle([x0, y, mid, y + h - 1], fill=BLUE)
    draw.rectangle([mid, y, x1, y + h - 1], fill=ORANGE)


def main() -> None:
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else ASSETS / "logo.png"
    logo = Image.open(src).convert("RGBA")
    if logo.width != logo.height:
        raise SystemExit("Logo must be square")

    ASSETS.mkdir(parents=True, exist_ok=True)
    INSTALLER.mkdir(parents=True, exist_ok=True)

    master = logo.resize((512, 512), Image.LANCZOS)
    master.save(ASSETS / "logo.png", optimize=True)
    master.save(ASSETS / "logo.ico", sizes=[(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)])

    # Wizard side panel (welcome / finish pages): 164x314, 24-bit BMP.
    side = Image.new("RGB", (164, 314), BG)
    draw = ImageDraw.Draw(side)
    paste_logo(side, logo, 124, 20, 34)
    title = font(24, bold=True)
    w = draw.textlength("BBS-Cam", font=title)
    draw.text(((164 - w) / 2, 172), "BBS-Cam", font=title, fill=TEXT)
    sub = font(11)
    for i, line in enumerate(("Your phone,", "your webcam.")):
        w = draw.textlength(line, font=sub)
        draw.text(((164 - w) / 2, 208 + i * 15), line, font=sub, fill=DIM)
    bar(draw, 32, 132, 252, 3)
    side.save(INSTALLER / "welcome.bmp")

    # Header strip on the inner pages: 150x57, 24-bit BMP.
    head = Image.new("RGB", (150, 57), BG)
    draw = ImageDraw.Draw(head)
    paste_logo(head, logo, 45, 8, 6)
    draw.text((62, 16), "BBS-Cam", font=font(17, bold=True), fill=TEXT)
    bar(draw, 62, 136, 42, 2)
    head.save(INSTALLER / "header.bmp")

    print("Wrote", ASSETS / "logo.png", ASSETS / "logo.ico", INSTALLER / "welcome.bmp", INSTALLER / "header.bmp")


if __name__ == "__main__":
    main()
