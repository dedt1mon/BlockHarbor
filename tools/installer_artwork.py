"""Generate smooth installer artwork from BlockHarbor's existing cube geometry.

Pillow's bundled scalable Aileron font keeps builds deterministic on Windows and
Linux. Render geometry/text at 9x, then filter to 3x BMPs for high-DPI wizard
pages. The native theme paints those images with HALFTONE scaling; neither the
wordmark nor the cube is a magnified pixel font or nearest-neighbour thumbnail.
"""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

PALETTE = {
    "background": "101516", "panel": "192021", "text": "F1F3EC",
    "muted": "9BA9A5", "accent": "C5F478", "ink": "19251A", "line": "2B3434",
    "cube_top": "86EB8D", "cube_left": "3EB866", "cube_right": "21824A",
}
SCALE = 3
SUPERSAMPLE = 3
SIZES = {"header": (150, 57), "welcome": (164, 314), "uninstall": (164, 314)}


def rgb(value):
    return tuple(bytes.fromhex(PALETTE.get(value, value)))


class Canvas:
    def __init__(self, width, height):
        self.width, self.height = width * SCALE, height * SCALE
        self.scale = SCALE * SUPERSAMPLE
        self.image = Image.new("RGB", (self.width * SUPERSAMPLE, self.height * SUPERSAMPLE), rgb("background"))
        self.draw = ImageDraw.Draw(self.image)

    def rect(self, x, y, width, height, colour):
        self.draw.rectangle((round(x * self.scale), round(y * self.scale),
                             round((x + width) * self.scale) - 1, round((y + height) * self.scale) - 1),
                            fill=rgb(colour))

    def polygon(self, points, colour):
        self.draw.polygon([(round(x * self.scale), round(y * self.scale)) for x, y in points], fill=rgb(colour))

    def text(self, text, x, y, size, colour):
        font = ImageFont.load_default(size=round(size * 7 * self.scale))
        # A little spacing makes the small mark readable without expanding it
        # into a bitmap grid. Pillow ships the same font on every build host.
        at = x * self.scale
        for character in text:
            self.draw.text((round(at), round(y * self.scale)), character,
                           font=font, anchor="lt", fill=rgb(colour))
            at += self.draw.textlength(character, font=font) + size * .55 * self.scale

    def cube(self, x, y, size):
        points = [(x + px * size / 48, y + py * size / 48)
                  for px, py in [(24, 1), (45.5, 13), (45.5, 35), (24, 47), (2.5, 35), (2.5, 13), (24, 25)]]
        top, upper_right, lower_right, bottom, lower_left, upper_left, centre = points
        self.polygon([upper_left, centre, bottom, lower_left], "cube_left")
        self.polygon([centre, upper_right, lower_right, bottom], "cube_right")
        self.polygon([top, upper_right, centre, upper_left], "cube_top")

    def bmp(self):
        output = io.BytesIO()
        self.image.resize((self.width, self.height), Image.Resampling.LANCZOS).save(output, format="BMP")
        return output.getvalue()


def artwork(kind, version):
    canvas = Canvas(*SIZES[kind])
    if kind == "header":
        canvas.cube(102, 7, 41)
        canvas.text("BLOCK", 12, 16, 1.5, "text")
        canvas.text("HARBOR", 12, 29, 1.5, "accent")
        return canvas.bmp()
    canvas.polygon([(0, 105), (164, 14), (164, 314), (0, 314)], "162021")
    canvas.polygon([(0, 211), (164, 119), (164, 314), (0, 314)], "192626")
    canvas.polygon([(0, 280), (164, 188), (164, 314), (0, 314)], "1D2D29")
    canvas.rect(20, 25, 24, 3, "accent")
    canvas.text("BLOCK", 20, 42, 2.5, "text")
    canvas.text("HARBOR", 20, 65, 2.5, "accent")
    canvas.polygon([(26, 207), (82, 176), (138, 207), (82, 238)], "101A18")
    canvas.cube(29, 117, 106)
    canvas.rect(20, 267, 124, 1, "355044")
    canvas.text("JAVA EDITION", 20, 279, 1, "muted")
    canvas.text(version, 20, 293, 1, "muted")
    if kind == "uninstall":
        canvas.rect(137, 279, 7, 2, "accent")
    return canvas.bmp()


def generate(directory, version):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    definitions = {}
    for kind in SIZES:
        path = directory / f"blockharbor-{kind}.bmp"
        path.write_bytes(artwork(kind, version))
        definitions[kind.upper() + "_BITMAP"] = path
    return definitions
