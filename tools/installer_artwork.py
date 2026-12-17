"""Generate smooth installer artwork from BlockHarbor's existing cube geometry.

Pillow's bundled scalable Aileron font keeps builds deterministic on Windows and
Linux. Render geometry/text at 9x, then filter to 3x BMPs for high-DPI wizard
pages. The native theme paints those images with HALFTONE scaling; neither the
wordmark nor the cube is a magnified pixel font or nearest-neighbour thumbnail.
"""

from __future__ import annotations

import base64
import io
import os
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


# Same background, panel, text and accent as ui/seasons.js. The other
# shades tint the three faces of the cube and secondary captions.
SEASONS = {
    "winter": dict(background="0D1520", panel="182534", accent="98DCFF", text="EEF7FF",
                   muted="A4BED3", cube_top="D6F5FF", cube_left="6CB9E4", cube_right="4269A5"),
    "spring": dict(background="18151E", panel="282130", accent="FFBBD4", text="FFF3F8",
                   muted="C9ADC3", cube_top="FFD5E1", cube_left="EF8DB2", cube_right="AC588D"),
    "summer": PALETTE,
    "autumn": dict(background="191411", panel="2B211C", accent="FFBB73", text="FFF3E5",
                   muted="CFB299", cube_top="FFD893", cube_left="F29449", cube_right="AB4330"),
}


class Canvas:
    def __init__(self, width, height, palette=PALETTE):
        self.palette = palette
        self.width, self.height = width * SCALE, height * SCALE
        self.scale = SCALE * SUPERSAMPLE
        self.image = Image.new("RGB", (self.width * SUPERSAMPLE, self.height * SUPERSAMPLE), self.rgb("background"))
        self.draw = ImageDraw.Draw(self.image)

    def rgb(self, value):
        return tuple(bytes.fromhex(self.palette.get(value, value)))

    def rect(self, x, y, width, height, colour):
        self.draw.rectangle((round(x * self.scale), round(y * self.scale),
                             round((x + width) * self.scale) - 1, round((y + height) * self.scale) - 1),
                            fill=self.rgb(colour))

    def polygon(self, points, colour):
        self.draw.polygon([(round(x * self.scale), round(y * self.scale)) for x, y in points], fill=self.rgb(colour))

    def text(self, text, x, y, size, colour):
        font = ImageFont.load_default(size=round(size * 7 * self.scale))
        # A little spacing makes the small mark readable without expanding it
        # into a bitmap grid. Pillow ships the same font on every build host.
        at = x * self.scale
        baseline = round(y * self.scale) - font.getbbox("H", anchor="ls")[1]
        for character in text:
            self.draw.text((round(at), baseline), character,
                           font=font, anchor="ls", fill=self.rgb(colour))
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


def artwork(kind, version, season="summer", scene=None):
    canvas = Canvas(*SIZES[kind], palette=SEASONS[season])
    if kind == "header":
        canvas.cube(102, 7, 41)
        canvas.text("BLOCK", 12, 16, 1.5, "text")
        canvas.text("HARBOR", 12, 29, 1.5, "accent")
        return canvas.bmp()
    if scene is not None:
        # Keep the beacon and both banks visible at the narrow wizard aspect.
        # The top of the sky and the water fade into the native background.
        scale = canvas.scale
        height = 150 * scale
        image = scene.resize((canvas.image.width, height), Image.Resampling.NEAREST)
        mask = Image.new("L", (1, height))
        mask.putdata([round(255 * max(0, min(1, y / (26 * scale), (height - y) / (15 * scale))))
                      for y in range(height)])
        canvas.image.paste(image, (0, 104 * scale), mask.resize(image.size, Image.Resampling.NEAREST))
        canvas.cube(15, 17, 30)
        canvas.text("BLOCK", 18, 60, 2.1, "text")
        canvas.text("HARBOR", 18, 80, 2.1, "accent")
        canvas.rect(18, 267, 25, 2, "accent")
        canvas.text("JAVA EDITION", 18, 279, 1.1, "muted")
        canvas.text(version, 18, 294, 1, "muted")
        if kind == "uninstall":
            canvas.rect(136, 281, 8, 2, "accent")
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


def seasonal_scenes(executable_path=None):
    """Bake the launcher's own pixel-art scene into BMPs at build time."""
    from playwright.sync_api import sync_playwright

    if executable_path is None and os.name == "nt":
        executable_path = Path(os.environ["ProgramFiles"]) / "Google/Chrome/Application/chrome.exe"
    source = Path(__file__).resolve().parents[1] / "ui" / "harbor-art.js"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=executable_path, headless=True)
        try:
            page = browser.new_page(offline=True)
            page.add_script_tag(content=source.read_text(encoding="utf-8"))
            scenes = {}
            for season in SEASONS:
                encoded = page.evaluate("""season => {
                    const c = document.createElement("canvas");
                    c.width = 315;
                    c.height = 184;
                    window.HarborArt.draw(c, season, true);
                    return c.toDataURL("image/png").split(",")[1];
                }""", season)
                with Image.open(io.BytesIO(base64.b64decode(encoded))) as image:
                    scenes[season] = image.convert("RGB").crop((70, 0, 271, 184))
            return scenes
        finally:
            browser.close()


def generate(directory, version, *, seasonal=False):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    definitions = {}
    scenes = seasonal_scenes() if seasonal else {"summer": None}
    for season, scene in scenes.items():
        prefix = "" if season == "summer" else season + "_"
        for kind in SIZES:
            path = directory / f"blockharbor-{prefix}{kind}.bmp"
            path.write_bytes(artwork(kind, version, season, scene))
            definitions[(prefix + kind).upper() + "_BITMAP"] = path
    return definitions
