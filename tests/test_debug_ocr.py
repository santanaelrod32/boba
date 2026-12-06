import io
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw
import pytesseract

import debug_ocr
import ocr


class DebugOcrTests(unittest.TestCase):
    def test_localized_tile_fallback_requires_consistent_odds_and_a_signed_line(self):
        image = Image.new("RGB", (300, 60), "white")
        box = (0, 0, 300, 60)
        cases = (
            (("1.90", "1.90"), "2(-1)", ("2", "1.90", "-1")),
            (("1.90", "1.80"), "2(-1)", None),
            (("1.90", "1.90"), "2(1)", None),
        )
        for prices, label, expected in cases:
            with self.subTest(prices=prices, label=label):
                def read(image, *, lang, config):
                    if "whitelist=0123456789.," in config:
                        return prices[0 if "--psm 7 " in config else 1]
                    return label

                with patch.object(pytesseract, "image_to_string", side_effect=read):
                    self.assertEqual(ocr._read_split_tile(image, box, pytesseract, "eng"), expected)

    def test_saved_inputs_are_the_images_passed_to_tesseract_and_txt_is_verbatim(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "source.png"
            image = Image.new("RGB", (100, 180), "black")
            ImageDraw.Draw(image).rectangle((0, 125, 99, 175), fill="white")
            image.save(path)
            inputs = []

            def data(image, **kwargs):
                inputs.append((image.size, image.tobytes()))
                return {"text": []}

            raw = "  A  Б\n\n?\n"
            output = io.StringIO()
            with (patch.object(pytesseract, "image_to_data", side_effect=data),
                  patch.object(pytesseract, "image_to_string", return_value=raw),
                  redirect_stdout(output)):
                self.assertTrue(debug_ocr.debug_image(path, "eng+rus", root / "data"))
            self.assertGreaterEqual(len(inputs), 2)
            for name, expected in zip(("debug_slip_processed.png", "debug_processed.png"), inputs[:2], strict=True):
                with Image.open(root / "data" / name) as saved:
                    self.assertEqual((saved.size, saved.tobytes()), expected)
            self.assertIn(raw + "--- end raw full TXT ---", output.getvalue())
            self.assertIn("No highlighted tile accepted.", output.getvalue())

    def test_fallback_language_is_used_for_the_dark_neighbor_label(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "buttons.png"
            image = Image.new("RGB", (300, 200), (20, 22, 25))
            ImageDraw.Draw(image).rectangle((155, 130, 290, 177), fill="white")
            image.save(path)
            events = []
            reads = iter(["M2 1.8\n", "П2 1.8\n", "П2 1.8\n", "П1 и\n", "Исход\nКарта 1\n"])

            def read(image, *, lang, config):
                return next(reads, "П1\n" if lang == "rus" else "ni\n")

            with ocr.observe_ocr(events.append), patch.object(pytesseract, "image_to_string", side_effect=read):
                markers = ocr.button_lines(path, esports=True, langs="eng+rus")
            self.assertEqual(markers, ["ESPORTS_BUTTON: market=map_result odds=1.8 selection=2 map=1"])
            accepted, = [e for e in events if e["kind"] == "accepted"]
            self.assertEqual(accepted["box"], ocr.find_white_buttons(image)[0])
            self.assertTrue(any(e.get("raw") == "П1\n" and e.get("lang") == "rus" for e in events))
