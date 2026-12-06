import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytesseract
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ocr import button_lines


class PhotoButtonTests(unittest.TestCase):
    def check_button(self, left, right, reads, expected, expected_calls=None):
        image = Image.new("RGB", (520, 220), (18, 20, 25))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((18, 130, 252, 190), radius=8, fill=left)
        draw.rounded_rectangle((260, 130, 502, 190), radius=8, fill=right)
        reads = iter(reads)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "buttons.png"
            image.save(path)
            with patch.object(pytesseract, "image_to_string", side_effect=lambda *a, **kw: next(reads, "")) as reader:
                self.assertEqual(button_lines(path), expected)
                if expected_calls is not None:
                    self.assertEqual(reader.call_count, expected_calls)

    def test_white_tile_odds_require_a_confirmed_selection(self):
        light, dark = (246, 246, 246), (48, 50, 55)
        cases = (
            (light, dark, ["1 (+1.5) 1.75"] * 2 + ["2 (-1.5) 1.90"] * 2,
             ["BUTTON: odds=1.75 selection=1 line=+1.5"], 4),
            (dark, light, ["2 2.33"] * 2 + ["1 1.49"] * 2, ["BUTTON: odds=2.33 selection=2"], None),
            (dark, light, ["2 1.72", "2 172", "1 2.00", "1 2.00"], ["BUTTON: odds=1.72 selection=2"], None),
            (dark, light, ["2 172"] * 2 + ["1 200"] * 2, [], None),
            (light, light, [], [], 0),
            (light, (30, 105, 135), [], [], 0),
            (light, dark, ["2:0 Match"] * 2 + ["Overview"] * 2, [], None),
        )
        for number, case in enumerate(cases):
            with self.subTest(case=number):
                self.check_button(*case)
