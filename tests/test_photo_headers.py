import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ocr import _header_team_pairs_match, _header_teams_from_words, _normalize_header_teams


class PhotoHeaderOCRTests(unittest.TestCase):
    def test_scoreboard_labels_ignore_the_team_role_subtitles(self):
        words = [
            ("Phantom", 92, 64, 166, 120, 178),
            ("Esports", 92, 130, 166, 185, 178),
            ("1:0", 96, 240, 168, 284, 181),
            ("MayBe", 91, 409, 162, 456, 178),
            ("Terrorist", 80, 63, 181, 120, 195),
            ("Counter-Terrorist", 90, 369, 182, 478, 197),
        ]
        self.assertEqual(
            _header_teams_from_words(words, 529, 643),
            ["SCORE_TEAMS: Phantom Esports | MayBe"],
        )

    def test_focused_row_can_refine_a_one_character_ocr_disagreement(self):
        header = ["SCORE_TEAMS: Arukiila SK | He Tallas Tallinn"]
        focused = ["SCORE_TEAMS: Arukiila SK | Hc Tallas Tallinn"]
        unrelated = ["SCORE_TEAMS: Arukiila SK | Flora Tallinn"]
        self.assertTrue(_header_team_pairs_match(header, focused))
        self.assertFalse(_header_team_pairs_match(header, unrelated))

    def test_estonian_team_name_ocr_variants_restore_the_umlaut(self):
        self.assertEqual(
            _normalize_header_teams(["SCORE_TEAMS: Arukiila SK | Hc Tallas Tallinn"]),
            ["SCORE_TEAMS: Aruküla SK | Hc Tallas Tallinn"],
        )


if __name__ == "__main__":
    unittest.main()
