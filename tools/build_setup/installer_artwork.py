"""Seasonal wizard colours and the shared nine-resolution shortcut icons."""
from __future__ import annotations

from pathlib import Path
import struct
from PIL import Image, ImageDraw

ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
CONTROLS = ("background", "panel", "text", "accent", "muted", "ink", "button", "hover",
            "disabled", "edge", "outline", "pressed", "highlight")
LAYERS = ("cube_top", "cube_left", "cube_right", "ridge", "middle", "front", "shadow", "line")
# In calendar order starting with December. Seasonal base/rim/text colours
# match desktop/ui/seasons.js and the cube faces in seasons.css.
_ROWS = {
    "winter": ("0D1520 182534 EEF7FF 98DCFF A4B9CA 102535 25394E 314A63 758AA0 45617C "
               "7996B3 77C7F3 B9E7FF D6F5FF 6CB9E4 4269A5 132030 192B41 21374D 0F1928 406180"),
    "spring": ("18151E 282130 FFF3F8 FFBBD4 C2A9BA 32192A 3B2C40 503A54 97798E 714D68 "
               "AE85A2 EE97BC FFD8E6 FFD5E1 EF8DB2 AC588D 221B2B 2D2134 3C293E 1B141E 79546F"),
    "summer": ("101516 192021 F1F3EC C5F478 9BA9A5 19251A 26302D 313F38 65726B 43544A "
               "718577 AAD861 D7FF9F 86EB8D 3EB866 21824A 162021 192626 1D2D29 101A18 355044"),
    "autumn": ("191411 2B211C FFF3E5 FFBB73 C0ADA1 362317 402F26 56402F 937E70 70553E "
               "B58C70 F6A052 FFD59A FFD893 F29449 AB4330 241B17 30231B 402C20 211712 78573F"),
}
PALETTES = {key: dict(zip(CONTROLS + LAYERS, values.split(), strict=True))
            for key, values in _ROWS.items()}


def season_for_month(month):
    if not 1 <= month <= 12:
        raise ValueError("Invalid calendar month")
    return tuple(PALETTES)[(month % 12) // 3]


def cube(polygon, x, y, size):
    points = [(x + px * size / 48, y + py * size / 48)
              for px, py in [(24, 1), (45.5, 13), (45.5, 35), (24, 47), (2.5, 35), (2.5, 13), (24, 25)]]
    top, upper_right, lower_right, bottom, lower_left, upper_left, centre = points
    polygon([upper_left, centre, bottom, lower_left], "cube_left")
    polygon([centre, upper_right, lower_right, bottom], "cube_right")
    polygon([top, upper_right, centre, upper_left], "cube_top")


def icon(season, side):
    # Rasterize each scale separately. Small taskbar images have crisp edges
    # even at 125% or 150% display scaling.
    scale = 8
    image = Image.new("RGBA", (side * scale, side * scale))
    draw = ImageDraw.Draw(image)
    def polygon(points, colour):
        draw.polygon([(round(x * scale), round(y * scale)) for x, y in points],
                     fill="#" + PALETTES[season][colour])
    cube(polygon, 0, 0, side - 1 / scale)
    return image.resize((side, side), Image.Resampling.LANCZOS)


def generate_icons(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for season in PALETTES:
        layers = bytearray()
        frames = bytearray(struct.pack("<HHH", 0, 1, len(ICON_SIZES)))
        start = 6 + 16 * len(ICON_SIZES)
        for side in ICON_SIZES:
            image = icon(season, side)
            # MUI's embedded installer and uninstaller support the classic
            # 32-bit DIB representation at every size, including 256px.
            rgba = image.tobytes("raw", "BGRA", 0, -1)
            pitch = ((side + 31) // 32) * 4
            mask = bytearray(side * pitch)
            for y in range(side):
                for x in range(side):
                    if rgba[4 * (y * side + x) + 3] == 0:
                        mask[pitch * y + x // 8] |= 128 >> (x % 8)
            header = struct.pack("<IiiHHIIiiII", 40, side, side * 2, 1, 32, 0,
                                 len(rgba), 0, 0, 0, 0)
            frame = header + rgba + mask
            frames.extend(struct.pack("<BBBBHHII", side % 256, side % 256, 0, 0, 1,
                                      32, len(frame), start + len(layers)))
            layers.extend(frame)
        (directory / f"{season}.ico").write_bytes(frames + layers)
        image.save(directory / f"{season}.png")


if __name__ == "__main__":
    generate_icons(Path(__file__).with_name("icons"))
