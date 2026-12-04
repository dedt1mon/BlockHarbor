"""Native icon generation stays faithful to the checked-in vector artwork."""

from pathlib import Path
import tempfile
import unittest

from PIL import Image

from tools import render_windows_icon as icon


class WindowsIconTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def raster(self, content):
        source = self.root / "fixture.svg"
        source.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48">'
                          + content + '</svg>', encoding="utf-8")
        return icon.render(source).resize((96, 96), Image.Resampling.LANCZOS)

    def test_real_svg_regenerates_committed_png_and_every_native_size(self):
        png, ico = self.root / "icon.png", self.root / "icon.ico"
        icon.generate(icon.UI / "icon.svg", png, ico)
        with Image.open(png) as image, Image.open(icon.UI / "icon.png") as committed:
            self.assertEqual(image.tobytes(), committed.tobytes())
            self.assertEqual((image.size, image.mode), ((96, 96), "RGBA"))
            alpha = image.getchannel("A")
            left, top, right, bottom = alpha.getbbox()
            self.assertTrue(0 < left < right < 96 and 0 < top < bottom < 96)
            self.assertGreater(sum(count > 0 for count in alpha.histogram()[1:255]), 30)
            for area in ((0, 0, 96, 1), (0, 95, 96, 96), (0, 0, 1, 96), (95, 0, 96, 96)):
                self.assertIsNone(alpha.crop(area).getbbox(), "The transparent outer margin was filled")
            self.assertEqual(image.getpixel((48, 25)), (134, 235, 141, 255))
            self.assertEqual(image.getpixel((20, 50)), (62, 184, 102, 255))
            self.assertEqual(image.getpixel((75, 50)), (33, 130, 74, 255))
        with Image.open(ico) as image, Image.open(icon.UI / "icon.ico") as committed:
            self.assertEqual(image.info["sizes"], {(size, size) for size in icon.SIZES})
            for size in icon.SIZES:
                frame = image.ico.getimage((size, size))
                self.assertEqual((frame.size, frame.mode), ((size, size), "RGBA"))
                self.assertEqual(frame.tobytes(), committed.ico.getimage((size, size)).tobytes())
                alpha = frame.getchannel("A")
                self.assertGreater(sum(alpha.histogram()[1:255]), 0, size)
                self.assertEqual(alpha.getpixel((0, 0)), 0, size)
                self.assertEqual(alpha.getpixel((size - 1, size - 1)), 0, size)
                self.assertEqual(alpha.getpixel((size // 2, size // 2)), 255, size)

    def test_cube_interior_has_no_transparent_seams_at_display_scales(self):
        # Check the rendered artwork, not only matching path endpoints. A gap
        # between separately antialiased faces must not expose the desktop.
        outline = [(24, 2), (45, 14), (45, 34), (24, 46), (3, 34), (3, 14)]
        rendered = icon.render(icon.UI / "icon.svg")
        for size in (32, 40, 50, 60, 80, 96, 128, 256):
            alpha = rendered.resize((size, size), Image.Resampling.LANCZOS).getchannel("A")
            samples = 0
            for y in range(size):
                for x in range(size):
                    point = ((x + .5) * 48 / size, (y + .5) * 48 / size)
                    distances = []
                    for a, b in zip(outline, outline[1:] + outline[:1]):
                        dx, dy = b[0] - a[0], b[1] - a[1]
                        distances.append((dx * (point[1] - a[1]) - dy * (point[0] - a[0])) / (dx * dx + dy * dy) ** .5)
                    # Exclude the three-pixel antialias/resampling band at the outside.
                    if min(distances) >= 3 * 48 / size:
                        self.assertGreaterEqual(alpha.getpixel((x, y)), 254, (size, x, y))
                        samples += 1
            self.assertGreater(samples, 100, size)

    def test_quadratic_curve_is_curved_and_relative_commands_match_absolute(self):
        absolute = self.raster('<path fill="#ff0000" d="M6 36 Q24 0 42 36 L42 42 H6Z"/>')
        relative = self.raster('<path fill="#ff0000" d="m6 36 q18 -36 36 0 l0 6 h-36z"/>')
        self.assertEqual(absolute.tobytes(), relative.tobytes())
        # A chord would exclude the inner point; a polygon through the
        # control point would incorrectly paint the point above the arch.
        self.assertEqual(absolute.getpixel((48, 42)), (255, 0, 0, 255))
        self.assertEqual(absolute.getpixel((48, 20))[3], 0)
        self.assertEqual(absolute.getpixel((16, 42))[3], 0)
        self.assertGreater(sum(absolute.getchannel("A").histogram()[1:255]), 0)

    def test_nested_groups_inherit_and_override_fill_stroke_and_width(self):
        path = 'd="M8 8H40V40H8Z"'
        grouped = self.raster('<g fill="#ff0000" stroke="#0044ff" stroke-width="2" stroke-linejoin="round">'
                              '<g fill="#00aa44"><path ' + path + '/></g></g>')
        explicit = self.raster('<path fill="#00aa44" stroke="#0044ff" stroke-width="2" '
                               'stroke-linejoin="round" ' + path + '/>')
        self.assertEqual(grouped.tobytes(), explicit.tobytes())
        self.assertEqual(grouped.getpixel((48, 48)), (0, 170, 68, 255))
        self.assertTrue(all(abs(actual - expected) <= 3 for actual, expected in
                            zip(grouped.getpixel((16, 48)), (0, 68, 255, 255))))
        self.assertEqual(grouped.getpixel((10, 48))[3], 0)

    def test_original_polygon_pattern_artwork_remains_supported(self):
        image = self.raster('<defs><pattern id="faces" width="48" height="48" patternUnits="userSpaceOnUse">'
                            '<path fill="#21824a" d="M0 0h48v48H0z"/>'
                            '<path fill="#3eb866" d="M0 0h24v48H0z"/>'
                            '<path fill="#86eb8d" d="M-19 1 24 25 67 1v-25h-86z"/>'
                            '</pattern></defs><path fill="url(#faces)" d="M24 1 45.5 13v22L24 47 2.5 35V13z"/>')
        self.assertEqual(image.getpixel((48, 25)), (134, 235, 141, 255))
        self.assertEqual(image.getpixel((20, 50)), (62, 184, 102, 255))
        self.assertEqual(image.getpixel((75, 50)), (33, 130, 74, 255))
        self.assertEqual(image.getpixel((0, 0))[3], 0)

    def test_unknown_artwork_and_incomplete_paths_fail_instead_of_disappearing(self):
        for content in ('<circle cx="24" cy="24" r="10"/>',
                        '<g transform="translate(2)"><path d="M1 1H40V40Z"/></g>',
                        '<path opacity=".5" d="M1 1H40V40Z"/>',
                        '<path fill="url(#missing)" d="M1 1H40V40Z"/>',
                        '<path d="M1 1C2 2 3 3 4 4Z"/>',
                        '<path d="M1 1Q2 2 3Z"/>',
                        '<path d="M1 1H40V40Z M2 2H4V4Z"/>'):
            with self.subTest(content=content), self.assertRaises(ValueError):
                self.raster(content)


if __name__ == "__main__":
    unittest.main()
