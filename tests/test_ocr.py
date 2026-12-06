import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image, ImageDraw
from ocr import _bet_slip_box, _header_teams_from_words, _prepare_image, find_blue_buttons, header_teams


class OCRPreprocessTests(unittest.TestCase):
    def test_bottom_bright_slip_is_cropped(self):
        image = Image.new("RGB", (80, 120), (20, 20, 20))
        ImageDraw.Draw(image).rectangle((0, 88, 79, 119), fill=(248, 248, 248))
        box = _bet_slip_box(image)
        self.assertIsNotNone(box)
        self.assertGreater(box[1], 60)
        self.assertLess(box[1], 88)
        self.assertEqual(box[2:], (80, 120))
        self.assertIsNone(_bet_slip_box(Image.new("RGB", (80, 120), (20, 20, 20))))

    def test_preprocessing_upscales_and_binarizes(self):
        image = Image.new("RGB", (20, 12), (20, 20, 20))
        ImageDraw.Draw(image).rectangle((3, 3, 16, 8), fill=(248, 248, 248))
        prepared = _prepare_image(image)
        self.assertEqual((prepared.mode, prepared.size), ("L", (40, 24)))
        self.assertEqual([i for i, count in enumerate(prepared.histogram()) if count], [0, 255])

    def test_header_teams_need_a_central_score_for_side_by_side_names(self):
        words = [
            ("Football", 95, 160, 18, 250, 42),
            ("Cameroon", 95, 320, 18, 430, 42),
            ("Hokori", 92, 160, 330, 278, 368),
            ("0", 90, 602, 330, 634, 371),
            ("1", 90, 685, 330, 703, 380),
            ("Red", 96, 988, 332, 1050, 359),
            ("John", 96, 1063, 332, 1146, 360),
        ]
        self.assertEqual(
            _header_teams_from_words(words, 1284, 1370),
            ["SCORE_TEAMS: Hokori | Red John"],
        )

    def test_header_teams_accept_two_stacked_names_without_scores(self):
        words = [
            ("Sangal", 92, 60, 150, 145, 180),
            ("Esports", 92, 148, 150, 220, 180),
            ("Iberian", 94, 60, 198, 145, 228),
            ("Soul", 94, 148, 198, 200, 228),
        ]
        self.assertEqual(
            _header_teams_from_words(words, 537, 575),
            ["SCORE_TEAMS: Sangal Esports | Iberian Soul"],
        )

    def test_blue_button_detection_accepts_bookmaker_selected_color(self):
        image = Image.new("RGB", (220, 100), (28, 31, 37))
        ImageDraw.Draw(image).rounded_rectangle((20, 25, 200, 70), radius=5, fill=(78, 123, 178))
        boxes = find_blue_buttons(image)
        self.assertEqual(len(boxes), 1)
        x0, y0, x1, y1 = boxes[0]
        self.assertLessEqual(x0, 22)
        self.assertLessEqual(y0, 27)
        self.assertGreaterEqual(x1, 198)
        self.assertGreaterEqual(y1, 68)

    def test_header_teams_accept_two_left_labels_with_aligned_scores(self):
        words = [
            ("Ironi", 90, 144, 371, 240, 408),
            ("Nagariya", 90, 258, 371, 458, 419),
            ("33", 92, 936, 372, 994, 408),
            ("Elitzur", 91, 144, 492, 287, 529),
            ("Netanya", 96, 304, 494, 490, 539),
            ("42", 95, 935, 494, 993, 530),
        ]
        self.assertEqual(
            _header_teams_from_words(words, 1284, 1311),
            ["SCORE_TEAMS: Ironi Nagariya | Elitzur Netanya"],
        )

    def test_sport_and_market_headers_are_not_team_pairs(self):
        words = [
            ("Football", 95, 160, 18, 270, 42),
            ("Cameroon", 95, 320, 18, 430, 42),
            ("Main", 94, 100, 210, 190, 245),
            ("Markets", 94, 205, 210, 330, 245),
            ("1.5", 94, 1040, 210, 1090, 245),
            ("Over", 94, 100, 300, 190, 335),
            ("1.85", 94, 1040, 300, 1100, 335),
            ("Under", 94, 100, 390, 190, 425),
            ("1.85", 94, 1040, 390, 1100, 425),
        ]
        self.assertEqual(_header_teams_from_words(words, 1284, 1000), [])

        legacy_data = {
            "text": ["Football", "Cameroon"],
            "conf": ["95", "95"],
            "left": [160, 320],
            "top": [200, 200],
            "width": [110, 110],
            "height": [24, 24],
        }
        self.assertEqual(header_teams(legacy_data, 1, 1000, 1000), [])


if __name__ == "__main__":
    unittest.main()
