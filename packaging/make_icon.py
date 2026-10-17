"""Draws the app icon with Pillow, so no binary asset lives in the repository.

    python packaging/make_icon.py build/icon
writes build/icon/ProjectBrain.ico
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw


def draw(size: int = 256) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    u = size / 64
    d.ellipse((4 * u, 4 * u, 60 * u, 60 * u), fill=(31, 41, 55, 255))
    pts = [(20, 22), (44, 20), (32, 44)]
    d.line([(x * u, y * u) for x, y in pts + pts[:1]], fill=(147, 197, 253, 255), width=max(2, int(3 * u)))
    for x, y in pts:
        d.ellipse(((x - 6) * u, (y - 6) * u, (x + 6) * u, (y + 6) * u), fill=(96, 165, 250, 255))
    return img


def main(out: str) -> Path:
    folder = Path(out)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "ProjectBrain.ico"
    draw().save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return path


if __name__ == "__main__":
    print(main(sys.argv[1] if len(sys.argv) > 1 else "build/icon"))
