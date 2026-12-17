"""Render our small SVG subset into antialiased PNG/native ICO. Requires Pillow."""

import io
import math
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

UI = Path(__file__).resolve().parents[1] / "ui"
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
# Additional RT_GROUP_ICON entries following the default icon. Windows Shell
# indexes are zero-based. Keep these stable across upgrades and calendar dates.
SHORTCUT_SEASONS = ("summer", "winter", "spring", "autumn")
_TOKEN = re.compile(r"[A-Za-z]|[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?")
_STYLE = {"fill", "stroke", "stroke-width", "stroke-linejoin"}


def polygon(data, *, tolerance=.005):
    """Flatten one M/L/H/V/Q/Z outline; fail rather than ignore unknown artwork."""
    if not isinstance(data, str) or not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError("Invalid icon path")
    tokens = _TOKEN.findall(data)
    if _TOKEN.sub("", data).strip(" ,\t\r\n"):
        raise ValueError("Invalid icon path syntax")
    points = []
    x = y = 0.0
    command = None
    cursor = 0
    def quadratic(start, control, end, depth=0):
        # The quadratic's maximum deviation from its chord is bounded by
        # |P0 - 2P1 + P2| / 4. Use subpixel accuracy on the 2048px canvas.
        error = math.hypot(start[0] - 2 * control[0] + end[0], start[1] - 2 * control[1] + end[1]) / 4
        if error <= tolerance:
            points.append(end)
            return
        if depth >= 20:
            raise ValueError("Icon curve exceeds the flattening limit")
        left = tuple((a + b) / 2 for a, b in zip(start, control))
        right = tuple((a + b) / 2 for a, b in zip(control, end))
        middle = tuple((a + b) / 2 for a, b in zip(left, right))
        quadratic(start, left, middle, depth + 1)
        quadratic(middle, right, end, depth + 1)

    while cursor < len(tokens):
        if tokens[cursor].isalpha():
            command = tokens[cursor]
            cursor += 1
        if command in ("z", "Z"):
            if cursor != len(tokens) or not points:
                raise ValueError("The icon supports one outline per path")
            break
        if command not in ("M", "m", "L", "l", "H", "h", "V", "v", "Q", "q"):
            raise ValueError("Unsupported icon path command")
        kind = command.upper()
        if not points and kind != "M" or points and kind == "M":
            raise ValueError("The icon supports one initial move per path")
        count = 4 if kind == "Q" else 2 if kind in ("M", "L") else 1
        values = tokens[cursor:cursor + count]
        if len(values) != count or any(value.isalpha() for value in values):
            raise ValueError("Incomplete icon path command")
        values = list(map(float, values))
        if any(not math.isfinite(value) or abs(value) > 1000000 for value in values):
            raise ValueError("Invalid icon coordinate")
        cursor += count
        relative = command.islower()
        first = values[0]
        if kind == "Q":
            control = (x + first, y + values[1]) if relative else (first, values[1])
            end = (x + values[2], y + values[3]) if relative else (values[2], values[3])
            quadratic((x, y), control, end)
            x, y = end
            continue
        if kind in ("M", "L"):
            second = values[1]
            x, y = (x + first, y + second) if relative else (first, second)
            if kind == "M":
                command = "l" if relative else "L"
        elif kind == "H":
            x = x + first if relative else first
        else:
            y = y + first if relative else first
        points.append((x, y))
    if len(points) < 3:
        raise ValueError("Icon outline has too few points")
    return points


def render(source):
    root = ET.parse(source).getroot()
    if (root.tag.rsplit("}", 1)[-1] != "svg"
            or set(root.attrib) - {"viewBox", "shape-rendering", *_STYLE}):
        raise ValueError("Unsupported icon SVG attributes")
    left, top, width, height = map(float, root.attrib["viewBox"].split())
    if left or top or not all(math.isfinite(n) and n > 0 for n in (width, height)) or width != height:
        raise ValueError("The icon requires a square viewBox starting at zero")
    scale = 2048 / width
    image = Image.new("RGBA", (2048, round(height * scale)))
    patterns = {}

    def paint(node, canvas, inherited):
        tag = node.tag.rsplit("}", 1)[-1]
        if tag not in {"g", "path"} or set(node.attrib) - (_STYLE | ({"d"} if tag == "path" else set())):
            raise ValueError("Unsupported element or attributes in icon.svg")
        style = {**inherited, **{key: value for key, value in node.attrib.items() if key in _STYLE}}
        if style["stroke-linejoin"] not in {"round", "miter"}:
            raise ValueError("Unsupported icon stroke join")
        stroke_width = float(style["stroke-width"])
        if not math.isfinite(stroke_width) or not 0 <= stroke_width <= width:
            raise ValueError("Invalid icon stroke width")
        if tag == "g":
            for child in node:
                paint(child, canvas, style)
            return
        if len(node) or "d" not in node.attrib:
            raise ValueError("Unsupported icon path content")
        outline = [(round(x * scale), round(y * scale)) for x, y in polygon(node.attrib["d"], tolerance=.2 / scale)]
        layer = Image.new("RGBA", image.size)
        fill = style["fill"]
        if fill.startswith("url("):
            match = re.fullmatch(r"url\(#([\w-]+)\)", fill)
            if not match or match[1] not in patterns:
                raise ValueError("Unknown icon fill pattern")
            layer = patterns[match[1]].copy()
            mask = Image.new("L", image.size)
            ImageDraw.Draw(mask).polygon(outline, fill=255)
            layer.putalpha(ImageChops.multiply(layer.getchannel("A"), mask))
        elif fill != "none":
            ImageDraw.Draw(layer).polygon(outline, fill=fill)
        if style["stroke"] != "none" and stroke_width:
            if style["stroke"].startswith("url("):
                raise ValueError("Pattern strokes are not supported")
            closed = node.attrib["d"].rstrip().endswith(("z", "Z"))
            draw = ImageDraw.Draw(layer)
            pixels = max(1, round(stroke_width * scale))
            draw.line(outline + outline[:1] if closed else outline, fill=style["stroke"], width=pixels,
                      joint="curve" if style["stroke-linejoin"] == "round" else None)
            if closed and style["stroke-linejoin"] == "round":
                x, y = outline[0]
                radius = pixels / 2
                draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=style["stroke"])
        canvas.alpha_composite(layer)

    initial = {"fill": "#000000", "stroke": "none", "stroke-width": "1", "stroke-linejoin": "miter"}
    initial.update({key: value for key, value in root.attrib.items() if key in _STYLE})

    for child in root:
        if child.tag.rsplit("}", 1)[-1] == "defs":
            if child.attrib:
                raise ValueError("Unsupported icon definitions")
            for pattern in child:
                if (pattern.tag.rsplit("}", 1)[-1] != "pattern"
                        or set(pattern.attrib) - {"id", "width", "height", "patternUnits"}
                        or pattern.attrib.get("patternUnits") != "userSpaceOnUse"
                        or float(pattern.attrib["width"]) != width
                        or float(pattern.attrib["height"]) != height):
                    raise ValueError("The icon supports full-canvas user-space patterns only")
                layer = Image.new("RGBA", image.size)
                for face in pattern:
                    paint(face, layer, initial)
                if pattern.attrib["id"] in patterns:
                    raise ValueError("Duplicate icon fill pattern")
                patterns[pattern.attrib["id"]] = layer

    for node in root:
        tag = node.tag.rsplit("}", 1)[-1]
        if tag == "defs":
            continue
        paint(node, image, initial)
    return image


def generate(source, png, ico):
    image = render(source)
    image.resize((96, 96), Image.Resampling.LANCZOS).save(png)
    image.save(ico, sizes=[(n, n) for n in SIZES], bitmap_format="bmp")


def build_season():
    """Explorer reads a downloaded EXE's static icon before any code can run."""
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    stamp = datetime.now(timezone.utc) if epoch is None else datetime.fromtimestamp(int(epoch), timezone.utc)
    return ("winter", "spring", "summer", "autumn")[(stamp.month % 12) // 3]


def seasonal_icons(directory, *, bitmap=False):
    """Apply each wizard palette to the original SVG before edge filtering."""
    if __package__:
        from .installer_artwork import SEASONS
    else:
        from installer_artwork import SEASONS
    directory.mkdir(parents=True, exist_ok=True)
    original = (UI / "icon.svg").read_text("utf-8")
    paths = {}
    for name in SHORTCUT_SEASONS:
        svg = original
        for face in ("cube_top", "cube_left", "cube_right"):
            old = 'fill="#' + SEASONS["summer"][face].lower() + '"'
            if svg.count(old) != 1:
                raise ValueError(f"The original icon is missing a unique {face} color")
            svg = svg.replace(old, 'fill="#' + SEASONS[name][face] + '"')
        image = render(io.BytesIO(svg.encode("utf-8")))
        destination = directory / f"icon-{name}.ico"
        # NSIS requires equal-sized installer/uninstaller DIBs. Windows itself
        # supports compressed PNG icon frames, including the full-alpha edges.
        image.save(destination, sizes=[(n, n) for n in SIZES], bitmap_format="bmp" if bitmap else "png")
        paths[name] = destination
    return paths


def main():
    generate(UI / "icon.svg", UI / "icon.png", UI / "icon.ico")


if __name__ == "__main__":
    main()
