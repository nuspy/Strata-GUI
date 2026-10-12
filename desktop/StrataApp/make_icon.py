"""desktop/StrataApp/make_icon.py - draws strata.ico, the icon of Strata GUI (the app's window, taskbar and tray):
a green rounded square with a white "S"; from 32 px up a "GUI" badge across the bottom, at 16-24 px the "S" alone.
Each size is drawn on its own: the shapes 4x supersampled, the letters of the small sizes at their real size (the
font's hinting keeps them sharp), so nothing is a blurred copy of the 256 px one.

    .venv\\Scripts\\python.exe desktop\\StrataApp\\make_icon.py [preview folder]

With a folder it also writes icon-<size>.png there.  Needs Pillow and a bold font (Segoe UI on Windows, else Arial /
DejaVu Sans Bold)."""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
GREEN, WHITE, INK = (4, 120, 87), (255, 255, 255), (3, 60, 44)
BLACK_FONTS = (r"C:\Windows\Fonts\seguibl.ttf", r"C:\Windows\Fonts\ariblk.ttf",
               "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
BOLD_FONTS = (r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")


def font(px: int, black: bool = True) -> ImageFont.FreeTypeFont:
    for f in BLACK_FONTS if black else BOLD_FONTS:
        if Path(f).is_file():
            return ImageFont.truetype(f, max(1, px))
    return ImageFont.load_default(px)


def centered(d: ImageDraw.ImageDraw, box, text: str, f, fill) -> None:
    l, t, r, b = d.textbbox((0, 0), text, font=f)
    x0, y0, x1, y1 = box
    d.text(((x0 + x1 - (r - l)) / 2 - l, (y0 + y1 - (b - t)) / 2 - t), text, font=f, fill=fill)


def draw(size: int) -> Image.Image:
    small = size <= 48                                   # letters drawn at the real size
    k = 4
    n = size * k
    im = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, n - 1, n - 1), radius=round(n * 0.22), fill=GREEN)
    badge = size >= 32
    band = 0.38 if size <= 40 else 0.32                  # the badge's height, a share of the icon
    if badge:
        m = n * 0.07
        d.rounded_rectangle((m, n - m - n * band, n - m, n - m), radius=round(n * band * 0.38), fill=WHITE)
    if not small:
        top = n * (1 - band - 0.07) if badge else n
        centered(d, (0, -n * 0.02, n, top), "S", font(round(top * 0.95)), WHITE)
        if badge:
            centered(d, (n * 0.07, n - n * 0.07 - n * band, n - n * 0.07, n - n * 0.07), "GUI",
                     font(round(n * band * 0.72), black=False), INK)
    im = im.resize((size, size), Image.LANCZOS)
    if small:
        d = ImageDraw.Draw(im)
        if badge:
            top = size * (1 - band - 0.07)
            centered(d, (0, 0, size, top + 1), "S", font(round(top * 1.0)), WHITE)
            centered(d, (size * 0.07, size - size * 0.07 - size * band, size - size * 0.07, size - size * 0.07),
                     "GUI", font(round(size * band * 0.78), black=False), INK)
        else:
            centered(d, (0, 0, size, size), "S", font(round(size * 0.90)), WHITE)
    return im


def main() -> None:
    images = [draw(s) for s in SIZES]
    out = HERE / "strata.ico"
    images[-1].save(out, format="ICO", sizes=[(s, s) for s in SIZES], append_images=images[:-1])
    print(f"{out}: {', '.join(f'{s}x{s}' for s in SIZES)}")
    if len(sys.argv) > 1:
        folder = Path(sys.argv[1])
        folder.mkdir(parents=True, exist_ok=True)
        for s, im in zip(SIZES, images):
            im.save(folder / f"icon-{s}.png")


if __name__ == "__main__":
    main()
