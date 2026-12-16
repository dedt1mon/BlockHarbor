"""Independent pixel fixtures for Java Classic and Slim arm layouts."""
import unittest

from PIL import Image

from launcher.skin_arms import detect_model, prepare

# Relative (x, y, width, height), written out independently of the converter.
CUBES = ((40, 16), (32, 48), (40, 32), (48, 48))
CLASSIC = ((4, 0, 4, 4), (8, 0, 4, 4), (0, 4, 4, 12),
           (4, 4, 4, 12), (8, 4, 4, 12), (12, 4, 4, 12))
SLIM = ((4, 0, 3, 4), (7, 0, 3, 4), (0, 4, 4, 12),
        (4, 4, 3, 12), (7, 4, 4, 12), (11, 4, 3, 12))
LAYOUT = {"classic": CLASSIC, "slim": SLIM}


def coords(origin, face):
    x, y = origin
    left, top, width, height = face
    return x + left, y + top, x + left + width, y + top + height


def sample(model):
    # Every player, side, face, column and row has a unique colour.
    image = Image.new("RGBA", (64, 64), (38, 24, 66, 0))
    image.paste((51, 60, 72, 181), (32, 0, 64, 16))  # translucent hat
    image.paste((73, 81, 94, 113), (16, 32, 40, 48))  # jacket
    for part, origin in enumerate(CUBES):
        for side, face in enumerate(LAYOUT[model]):
            l, t, r, b = coords(origin, face)
            for x in range(l, r):
                for y in range(t, b):
                    alpha = 255 if part < 2 else (31 * (x + y)) % 256
                    image.putpixel((x, y), (10 * part + side, x, y, alpha))
    return image


class ArmLayout(unittest.TestCase):
    def test_detection_uses_both_bases_and_not_the_sleeve(self):
        self.assertEqual(detect_model(sample("classic")), "classic")
        self.assertEqual(detect_model(sample("slim")), "slim")
        conflict = sample("classic")
        conflict.paste(sample("slim").crop((40, 16, 56, 32)), (40, 16))
        self.assertIsNone(detect_model(conflict))
        for model in LAYOUT:
            image = sample(model)
            image.paste((0, 0, 0, 255), (48, 48, 64, 64))
            image.paste((0, 0, 0, 255), (40, 32, 56, 48))
            self.assertEqual(detect_model(image), model)
        image = sample("classic")
        image.putpixel((54, 20), (0, 0, 0, 0))
        self.assertIsNone(detect_model(image))  # one broken texel is not proof of Slim

    def test_ambiguous_canvas_keeps_the_selected_layout(self):
        self.assertIsNone(detect_model(Image.new("RGBA", (64, 64))))
        image = Image.new("RGBA", (64, 64), (0, 0, 0, 255))
        image.putpixel((51, 23), (1, 2, 3, 255))
        self.assertIsNone(detect_model(image))
        for model in LAYOUT:
            self.assertEqual(prepare(image, model).tobytes(), image.tobytes())

    def test_exact_pixels_on_four_surfaces_including_every_sleeve_texel(self):
        for source in LAYOUT:
            for target in LAYOUT:
                original = sample(source)
                before = original.tobytes()
                result = prepare(original, target)
                self.assertIsNot(result, original)
                self.assertEqual(original.tobytes(), before)
                self.assertEqual(detect_model(result), target)
                self.assertEqual(prepare(result, target).tobytes(), result.tobytes())
                if source == target:
                    self.assertEqual(result.tobytes(), before)
                changed = set()
                for anchor in CUBES:
                    for src, dst, region in zip(LAYOUT[source], LAYOUT[target], CLASSIC):
                        fx, fy, _, _ = coords(anchor, src)
                        tx, ty, _, _ = coords(anchor, dst)
                        columns = {(3, 4): (0, 1, 1, 2), (4, 3): (0, 2, 3)}.get(
                            (src[2], dst[2]), range(src[2]))
                        for j in range(src[3]):
                            for i, k in enumerate(columns):
                                self.assertEqual(result.getpixel((tx + i, ty + j)),
                                                 original.getpixel((fx + k, fy + j)))
                        x, y, right, bottom = coords(anchor, region)
                        changed.update((u, v) for u in range(x, right) for v in range(y, bottom))
                for x in range(64):
                    for y in range(64):
                        if (x, y) not in changed:
                            self.assertEqual(result.getpixel((x, y)), original.getpixel((x, y)))

    def test_explicit_source_and_roundtrip_keep_slim_details(self):
        image = sample("slim")
        # Noncanonical unused pixels make a layout impossible to infer.
        image.paste((0, 0, 0, 255), (54, 20, 56, 32))
        self.assertIsNone(detect_model(image))
        classic = prepare(image, "classic", source_model="slim")
        restored = prepare(classic, "slim")
        for anchor in CUBES:
            for face in SLIM:
                box = coords(anchor, face)
                self.assertEqual(restored.crop(box).tobytes(), image.crop(box).tobytes())

    def test_holes_do_not_reveal_rgb_or_paint_over_opaque_black(self):
        for model in LAYOUT:
            damaged = sample(model)
            for anchor in CUBES[:2]:
                for face in LAYOUT[model]:
                    x, y, _, _ = coords(anchor, face)
                    damaged.putpixel((x, y), (91, 11, 6, 0))
                    damaged.putpixel((x, y + 1), (5, 12, 13, 111))
                    damaged.putpixel((x + 1, y + 1), (0, 0, 0, 255))
            result = prepare(damaged, model)
            for anchor in CUBES[:2]:
                for face in LAYOUT[model]:
                    box = coords(anchor, face)
                    x, y = box[:2]
                    self.assertEqual(result.crop(box).getchannel("A").getextrema(), (255, 255))
                    self.assertNotEqual(result.getpixel((x, y))[:3], (91, 11, 6))
                    self.assertEqual(result.getpixel((x, y + 1)), (5, 12, 13, 255))
                    self.assertEqual(result.getpixel((x + 1, y + 1)), (0, 0, 0, 255))
            for x, y in CUBES[2:]:
                box = x, y, x + 16, y + 16
                self.assertEqual(result.crop(box).tobytes(), damaged.crop(box).tobytes())

    def test_missing_arm_mirrors_other_arm_swapping_inner_and_outer(self):
        for model in LAYOUT:
            damaged = sample(model)
            damaged.paste((0, 0, 0, 0), (32, 48, 48, 64))
            repaired = prepare(damaged, model)
            for side, opposite in enumerate((0, 1, 4, 3, 2, 5)):
                wanted = damaged.crop(coords(CUBES[0], LAYOUT[model][opposite]))
                got = repaired.crop(coords(CUBES[1], LAYOUT[model][side]))
                self.assertEqual(got.tobytes(), wanted.transpose(Image.Transpose.FLIP_LEFT_RIGHT).tobytes())

    def test_simultaneous_missing_backs_and_extreme_damage(self):
        for model in LAYOUT:
            image = sample(model)
            for origin in CUBES[:2]:
                image.paste((0, 0, 0, 0), coords(origin, LAYOUT[model][-1]))
            result = prepare(image, model)
            for origin in CUBES[:2]:
                front = image.crop(coords(origin, LAYOUT[model][3]))
                back = result.crop(coords(origin, LAYOUT[model][5]))
                self.assertEqual(front.tobytes(), back.tobytes())
            image.paste((0, 0, 0, 0), (40, 16, 56, 32))
            image.paste((0, 0, 0, 0), (32, 48, 48, 64))
            image.paste((61, 55, 49, 255), (20, 20, 28, 32))
            out = prepare(image, model)
            for origin in CUBES[:2]:
                for face in LAYOUT[model]:
                    self.assertEqual(out.crop(coords(origin, face)).getcolors()[0][1], (61, 55, 49, 255))

    def test_classic_only_clients_repack_all_slim_faces_before_crop(self):
        for source in LAYOUT:
            modern = sample(source)
            old = prepare(modern, source, legacy=True)
            self.assertEqual(old.size, (64, 32))
            self.assertEqual(detect_model(old), "classic")
            self.assertEqual(prepare(old, "classic").tobytes(), old.tobytes())
            self.assertEqual(old.tobytes(), prepare(modern, "classic").crop((0, 0, 64, 32)).tobytes())
            self.assertEqual(old.crop((40, 20, 56, 32)).getchannel("A").getextrema(), (255, 255))
            self.assertEqual(old.getpixel((55, 27)), modern.getpixel((53 if source == "slim" else 55, 27)))
            with self.assertRaisesRegex(ValueError, "Classic"):
                prepare(old, "slim")

    def test_reject_invalid_inputs(self):
        for image in (Image.new("RGB", (64, 64)), Image.new("RGBA", (32, 64))):
            with self.assertRaises(ValueError):
                detect_model(image)
            with self.assertRaises(ValueError):
                prepare(image, "classic")
        with self.assertRaises(ValueError):
            prepare(sample("slim"), "other")
        with self.assertRaises(ValueError):
            prepare(sample("slim"), "slim", source_model="other")
