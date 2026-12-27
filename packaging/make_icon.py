"""
Draw the application icon.

The icon is committed, so this only has to run when the design changes:

    python packaging/make_icon.py

It writes packaging/icons/vinakit.png (1024, for Linux and as the master),
vinakit.ico (Windows, every size Explorer asks for) and, on macOS,
vinakit.icns via iconutil, which is the only tool that writes that format.

The mark is a binding pocket with a ligand in it: a thick open arc, and
inside it three bonded atoms. It is drawn from circles and rounded lines
rather than a typeface so that it stays legible at 16 pixels, where a
letterform would turn to mud.
"""

from __future__ import annotations

import math
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
ICONS = HERE / "icons"

MASTER = 1024
#: Supersampled, then reduced: the circles and arcs come out clean at every
#: size instead of showing the aliasing of a direct draw.
SCALE = 4

BACKGROUND_TOP = (15, 23, 42)  # slate-900
BACKGROUND_BOTTOM = (30, 41, 59)  # slate-800
POCKET = (71, 85, 105)  # slate-600
LIGAND = (103, 232, 249)  # cyan-300
BOND = (103, 232, 249)


def _rounded_background(size: int) -> Image.Image:
    """A vertical gradient inside a rounded square."""
    gradient = Image.new("RGB", (1, size))
    for y in range(size):
        t = y / max(size - 1, 1)
        gradient.putpixel(
            (0, y),
            tuple(
                round(BACKGROUND_TOP[channel] + (BACKGROUND_BOTTOM[channel] - BACKGROUND_TOP[channel]) * t)
                for channel in range(3)
            ),
        )
    background = gradient.resize((size, size))

    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, size - 1, size - 1), radius=round(size * 0.22), fill=255
    )
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(background, (0, 0), mask)
    return out


def _draw_mark(image: Image.Image, size: int) -> None:
    draw = ImageDraw.Draw(image)
    centre = size / 2

    # The pocket: an arc open on the right, thick enough to read small.
    pocket_width = size * 0.085
    inset = size * 0.21
    draw.arc(
        (inset, inset, size - inset, size - inset),
        start=35,
        end=325,
        fill=POCKET,
        width=round(pocket_width),
    )

    # The ligand: three atoms in a bent chain, inside the pocket's mouth.
    radius = size * 0.072
    offset = size * 0.135
    atoms = [
        (centre - offset * 0.85, centre + offset * 0.55),
        (centre, centre - offset * 0.25),
        (centre + offset * 0.85, centre + offset * 0.55),
    ]

    bond_width = round(size * 0.042)
    for start, end in zip(atoms, atoms[1:]):
        draw.line([start, end], fill=BOND, width=bond_width)
        # Round the joint: a plain line leaves a notch at the bend.
        for point in (start, end):
            draw.ellipse(
                (
                    point[0] - bond_width / 2,
                    point[1] - bond_width / 2,
                    point[0] + bond_width / 2,
                    point[1] + bond_width / 2,
                ),
                fill=BOND,
            )

    for x, y in atoms:
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=LIGAND)
        # A darker core keeps the three atoms distinct where they nearly
        # touch at small sizes.
        core = radius * 0.42
        draw.ellipse((x - core, y - core, x + core, y + core), fill=BACKGROUND_TOP)


def render(size: int) -> Image.Image:
    big = size * SCALE
    image = _rounded_background(big)
    _draw_mark(image, big)
    return image.resize((size, size), Image.LANCZOS)


def main() -> int:
    ICONS.mkdir(parents=True, exist_ok=True)

    master = render(MASTER)
    png = ICONS / "vinakit.png"
    master.save(png)
    print(f"wrote {png}")

    ico = ICONS / "vinakit.ico"
    master.save(ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"wrote {ico}")

    if sys.platform == "darwin" and shutil.which("iconutil"):
        iconset = ICONS / "vinakit.iconset"
        if iconset.exists():
            shutil.rmtree(iconset)
        iconset.mkdir()
        for size in (16, 32, 128, 256, 512):
            render(size).save(iconset / f"icon_{size}x{size}.png")
            render(size * 2).save(iconset / f"icon_{size}x{size}@2x.png")
        done = subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(ICONS / "vinakit.icns")],
            capture_output=True,
            text=True,
        )
        shutil.rmtree(iconset)
        if done.returncode == 0:
            print(f"wrote {ICONS / 'vinakit.icns'}")
        else:
            print(f"iconutil failed: {done.stderr.strip()}")
            return 1
    else:
        print("skipping .icns: it can only be written on macOS, with iconutil")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
