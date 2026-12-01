"""Generate the installer's small, deterministic brand bitmaps without Pillow.

Geometry and cube colours follow ui/icon.svg. Assets are made in the builder's
temporary directory, so no generated binary artwork needs to live in Git.
"""

from __future__ import annotations

import math
import struct
from pathlib import Path

PALETTE = {
    "background": "101516", "panel": "192021", "text": "F1F3EC",
    "muted": "9BA9A5", "accent": "C5F478", "ink": "19251A", "line": "2B3434",
    "cube_top": "86EB8D", "cube_left": "3EB866", "cube_right": "21824A",
}
SCALE = 3
SIZES = {"header": (150, 57), "welcome": (164, 314), "uninstall": (164, 314)}
_FONT = {
    "B": (30, 17, 17, 30, 17, 17, 30), "L": (16, 16, 16, 16, 16, 16, 31),
    "O": (14, 17, 17, 17, 17, 17, 14), "C": (14, 17, 16, 16, 16, 17, 14),
    "K": (17, 18, 20, 24, 20, 18, 17), "H": (17, 17, 17, 31, 17, 17, 17),
    "A": (14, 17, 17, 31, 17, 17, 17), "R": (30, 17, 17, 30, 20, 18, 17),
    "V": (17, 17, 17, 17, 17, 10, 4), "J": (1, 1, 1, 1, 17, 17, 14),
    "E": (31, 16, 16, 30, 16, 16, 31), "D": (30, 17, 17, 17, 17, 17, 30),
    "I": (31, 4, 4, 4, 4, 4, 31), "T": (31, 4, 4, 4, 4, 4, 4),
    "N": (17, 25, 25, 21, 19, 19, 17), "M": (17, 27, 21, 21, 17, 17, 17),
    "F": (31, 16, 16, 30, 16, 16, 16),
    "0": (14, 17, 19, 21, 25, 17, 14), "1": (4, 12, 4, 4, 4, 4, 14),
    "2": (14, 17, 1, 2, 4, 8, 31), "3": (30, 1, 1, 14, 1, 1, 30),
    "4": (2, 6, 10, 18, 31, 2, 2), "5": (31, 16, 16, 30, 1, 1, 30),
    "6": (14, 16, 16, 30, 17, 17, 14), "7": (31, 1, 2, 4, 8, 8, 8),
    "8": (14, 17, 17, 14, 17, 17, 14), "9": (14, 17, 17, 15, 1, 1, 14),
    ".": (0, 0, 0, 0, 0, 12, 12), " ": (0, 0, 0, 0, 0, 0, 0),
}


def rgb(value):
    return tuple(bytes.fromhex(PALETTE.get(value, value)))


class Canvas:
    def __init__(self, width, height):
        self.width, self.height = width * SCALE, height * SCALE
        self.data = bytearray(rgb("background") * (self.width * self.height))

    def rect(self, x, y, width, height, colour):
        left, top = max(0, round(x * SCALE)), max(0, round(y * SCALE))
        right, bottom = min(self.width, round((x + width) * SCALE)), min(self.height, round((y + height) * SCALE))
        if right <= left or bottom <= top:
            return
        row = bytes(rgb(colour)) * (right - left)
        for py in range(top, bottom):
            at = (py * self.width + left) * 3
            self.data[at:at + len(row)] = row

    def polygon(self, points, colour):
        points = [(x * SCALE, y * SCALE) for x, y in points]
        for y in range(max(0, math.floor(min(p[1] for p in points))), min(self.height, math.ceil(max(p[1] for p in points)))):
            crossings = []
            for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1]):
                if min(y1, y2) <= y + 0.5 < max(y1, y2):
                    crossings.append(x1 + (y + 0.5 - y1) * (x2 - x1) / (y2 - y1))
            crossings.sort()
            for left, right in zip(crossings[::2], crossings[1::2]):
                start, stop = max(0, math.ceil(left - 0.5)), min(self.width, math.ceil(right - 0.5))
                if stop > start:
                    at = (y * self.width + start) * 3
                    self.data[at:at + (stop - start) * 3] = bytes(rgb(colour)) * (stop - start)

    def text(self, text, x, y, size, colour):
        for index, character in enumerate(text):
            for row, bits in enumerate(_FONT[character]):
                for column in range(5):
                    if bits & (1 << (4 - column)):
                        self.rect(x + (index * 6 + column) * size, y + row * size, size, size, colour)

    def cube(self, x, y, size):
        # The same three faces and silhouette as the existing vector icon.
        points = [(x + px * size / 48, y + py * size / 48)
                  for px, py in [(24, 1), (45.5, 13), (45.5, 35), (24, 47), (2.5, 35), (2.5, 13), (24, 25)]]
        top, upper_right, lower_right, bottom, lower_left, upper_left, centre = points
        self.polygon([upper_left, centre, bottom, lower_left], "cube_left")
        self.polygon([centre, upper_right, lower_right, bottom], "cube_right")
        self.polygon([top, upper_right, centre, upper_left], "cube_top")

    def bmp(self):
        stride = (self.width * 3 + 3) & ~3
        pixels = bytearray(stride * self.height)
        for y in range(self.height):
            source = memoryview(self.data)[y * self.width * 3:(y + 1) * self.width * 3]
            at = (self.height - 1 - y) * stride
            # Windows BITMAPINFOHEADER uses BGR rows, padded to DWORD boundaries.
            pixels[at:at + self.width * 3:3] = source[2::3]
            pixels[at + 1:at + self.width * 3:3] = source[1::3]
            pixels[at + 2:at + self.width * 3:3] = source[0::3]
        header = struct.pack("<2sIHHI", b"BM", 54 + len(pixels), 0, 0, 54)
        info = struct.pack("<IiiHHIIiiII", 40, self.width, self.height, 1, 24, 0, len(pixels), 2835 * SCALE, 2835 * SCALE, 0, 0)
        return header + info + pixels


def artwork(kind, version):
    canvas = Canvas(*SIZES[kind])
    if kind == "header":
        canvas.cube(102, 7, 41)
        canvas.text("BLOCK", 12, 16, 1.5, "text")
        canvas.text("HARBOR", 12, 29, 1.5, "accent")
        return canvas.bmp()
    # Quiet geometric planes leave the foreground mark clearly separated.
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
