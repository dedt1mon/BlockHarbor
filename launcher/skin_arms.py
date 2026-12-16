"""Prepare Java arm UVs on a copy of a decoded skin, before Java forces alpha.

A Slim arm is thinner on four faces. The inner side and back also *move* in
the PNG. Scaling a whole 16×16 limb or just changing the model is incorrect.
"""
from __future__ import annotations

from collections import deque

from PIL import Image

_BASE = ((40, 16), (32, 48))  # right, left
_SLEEVES = ((40, 32), (48, 48))
_WIDTH = {"classic": 4, "slim": 3}


def _check(image):
    if image.mode != "RGBA" or image.size not in ((64, 64), (64, 32)):
        raise ValueError("Нужен декодированный скин RGBA 64×64 или 64×32.")


def detect_model(image: Image.Image) -> str | None:
    """Return only a confident match. A filled canvas has no reliable marker."""
    _check(image)
    if image.height == 32:
        return "classic"
    alpha = image.getchannel("A")
    detected = None
    for x, y in _BASE:
        # All 32 texels per arm that only the four-pixel layout samples.
        cap = alpha.crop((x + 10, y, x + 12, y + 4))
        back = alpha.crop((x + 14, y + 4, x + 16, y + 16))
        end_cap = alpha.crop((x + 9, y, x + 10, y + 4))
        end_back = alpha.crop((x + 13, y + 4, x + 14, y + 16))
        if (not cap.getbbox() and not back.getbbox()
                and end_cap.getbbox() and end_back.getbbox()):
            current = "slim"
        elif (cap.getextrema()[0] and back.getextrema()[0]
              and not alpha.crop((x, y, x + 4, y + 4)).getbbox()
              and not alpha.crop((x + 12, y, x + 16, y + 4)).getbbox()):
            current = "classic"
        else:
            return None
        if detected is not None and current != detected:
            return None
        detected = current
    return detected


def _faces(origin, width):
    """Top, bottom, side, front, opposite side and back in atlas order."""
    x, y = origin
    edge = x + 4 + width
    return (
        (x + 4, y, edge, y + 4),
        (edge, y, edge + width, y + 4),
        (x, y + 4, x + 4, y + 16),
        (x + 4, y + 4, edge, y + 16),
        (edge, y + 4, edge + 4, y + 16),
        (edge + 4, y + 4, edge + 4 + width, y + 16),
    )


def _solid(face):
    """Grow original texels into holes inside this face. Keep painted black."""
    if face.getchannel("A").getextrema()[0] == 255:
        return
    pixels = face.load()
    queue = deque()
    for y in range(face.height):
        for x in range(face.width):
            if pixels[x, y][3]:
                pixels[x, y] = pixels[x, y][:3] + (255,)
                queue.append((x, y))
    while queue:
        x, y = queue.popleft()
        for u, v in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= u < face.width and 0 <= v < face.height and not pixels[u, v][3]:
                pixels[u, v] = pixels[x, y]
                queue.append((u, v))


def _missing(image, bases, index, side):
    # Mirror the other limb just as Java mirrors a legacy arm. If unavailable,
    # try the opposite face, then any visible base colour. Never sample a hat
    # or semi-transparent sleeve, and never reveal RGB hidden under zero alpha.
    if len(bases) == 2:
        mirrored = bases[1 - index][(0, 1, 4, 3, 2, 5)[side]]
        if mirrored.getbbox():
            return mirrored.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    opposite = bases[index][(1, 0, 4, 5, 2, 3)[side]]
    if opposite.getbbox():
        return opposite.copy()
    for arm in (bases[index], bases[-1 - index]):
        for part in arm:
            if part.getbbox():
                return part.copy()
    for area in ((20, 20, 28, 32), (8, 8, 16, 16), (4, 20, 8, 32)):
        part = image.crop(area)
        if part.getbbox():
            return part
    # A completely blank character offers no source colour.
    return Image.new("RGBA", (1, 1), (160, 160, 160, 255))


def prepare(image: Image.Image, model: str, *, source_model: str | None = None,
            legacy: bool = False) -> Image.Image:
    """Target the chosen model, or Classic 64×32 for clients before 1.8.

    source_model applies to already prepared pixels of known provenance.
    Otherwise prefer the user's selection whenever the UVs are ambiguous.
    """
    _check(image)
    if model not in _WIDTH or (source_model is not None and source_model not in _WIDTH):
        raise ValueError("Выберите модель Classic или Slim.")
    if image.height == 32 and model == "slim" and not legacy:
        raise ValueError("Для скина 64×32 выбери Classic. Модели Slim нужен скин 64×64.")
    original = "classic" if image.height == 32 else source_model or detect_model(image) or model
    old = _WIDTH[original]
    new = 4 if legacy else _WIDTH[model]
    output = image.crop((0, 0, 64, 32)) if legacy else image.copy()
    if old == new:
        # A wardrobe may hold dozens of valid skins. Avoid copying and
        # processing 12 faces when every sampled base pixel is already opaque.
        alpha = output.getchannel("A")
        arms = _BASE[:1] if output.height == 32 else _BASE
        if all(alpha.crop(box).getextrema()[0] == 255 for x, y in arms for box in (
            (x + 4, y, x + 4 + 2 * old, y + 4),
            (x, y + 4, x + 8 + 2 * old, y + 16),
        )):
            return output
    bases = [[image.crop(box) for box in _faces(origin, old)]
             for origin in (_BASE if image.height == 64 else _BASE[:1])]
    regions = _BASE[:1] if output.height == 32 else _BASE + _SLEEVES
    for index, origin in enumerate(regions):
        overlay = index >= 2
        if overlay and old == new:
            continue
        if old > new:
            # Clear only the now unused Classic texels, never neighbouring UVs.
            x, y = origin
            output.paste((0, 0, 0, 0), (x + 10, y, x + 12, y + 4))
            output.paste((0, 0, 0, 0), (x + 14, y + 4, x + 16, y + 16))
        for side, (src, dst) in enumerate(zip(_faces(origin, old), _faces(origin, new))):
            if overlay:
                face = image.crop(src)
            else:
                face = bases[index][side].copy()
                if not face.getbbox():
                    face = _missing(image, bases, index, side)
                _solid(face)
            size = dst[2] - dst[0], dst[3] - dst[1]
            if face.size != size:
                face = face.resize(size, Image.Resampling.NEAREST)
            output.paste(face, dst[:2])
    return output
