import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytesseract
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import _parse_photo
from ocr import _scoreboard_subtitle, _selection_slip, button_lines
from translate import market_ru


class PhotoMarketLayoutTests(unittest.TestCase):
    posted = datetime(2026, 12, 4, 16, tzinfo=timezone.utc)

    def make_button_image(self, *, selected_right=False):
        image = Image.new("RGB", (520, 360), (18, 20, 25))
        draw = ImageDraw.Draw(image)
        light, dark = (246, 246, 246), (48, 50, 55)
        draw.rounded_rectangle((18, 270, 252, 330), radius=8, fill=dark if selected_right else light)
        draw.rounded_rectangle((260, 270, 502, 330), radius=8, fill=light if selected_right else dark)
        return image

    def read_buttons(self, image, reads):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "buttons.png"
            image.save(path)
            with patch.object(pytesseract, "image_to_string", side_effect=iter(reads)):
                return button_lines(path)

    def check_pick(self, lines, teams, market, odds, selection):
        picks = _parse_photo("\n".join(lines), self.posted, "Europe/Minsk")
        self.assertEqual(len(picks), 1)
        pick, = picks
        self.assertEqual((pick["home"], pick["away"]), teams)
        self.assertEqual(pick["market"], dict(zip(("type", "side", "line", "period"), market)))
        self.assertEqual(pick["odds"], odds)
        self.assertEqual(pick["selection_text"], selection)

    def test_no_eighth_goal_reads_the_white_slip_and_ignores_close_icon(self):
        image = Image.new("RGB", (520, 360), (18, 20, 25))
        ImageDraw.Draw(image).rectangle((0, 275, 519, 354), fill=(246, 246, 246))
        for icon in ("X", "×", "Х"):
            with self.subTest(icon=icon):
                raw = f"{icon} No 8th goal 1.66\nNext Goal\nSingburi Warriors v Prime Bangkok"
                with patch.object(pytesseract, "image_to_string", return_value=raw):
                    slip = _selection_slip(image, pytesseract)
                self.assertTrue(slip.startswith("SLIP: No 8th goal 1.66\n"))
                self.check_pick(
                    [slip, "TEAMS: Warriors | Bangkok", "ODDS: ? | 1.70"],
                    ("Singburi Warriors", "Prime Bangkok"), ("next_goal", "none", 8, "Next Goal"),
                    1.66, "No 8th goal",
                )
        self.assertEqual(_parse_photo(slip.replace(" 1.66\n", "\n"), self.posted, "Europe/Minsk"), [])
        self.assertEqual(market_ru({"type": "next_goal", "side": "none", "line": 8}), "Не будет 8-го гола")

    def test_goal_line_slip_beats_asian_handicap_grid(self):
        image = Image.new("RGB", (416, 607), (18, 20, 25))
        ImageDraw.Draw(image).rounded_rectangle((4, 482, 403, 559), radius=5, fill="white")
        with patch.object(pytesseract, "image_to_string", side_effect=[
            "xX Over 4.0 2.000\nGoal Line\nAlebrijes CDMX v Halcones Zufiiga SC",
            "Mexico Liga TDP - 4 Dec 19:30\nAlebrijes CDMX v Halcones Zuniga SC v\nAsian Handicap",
        ]):
            slip = _selection_slip(image, pytesseract)
        self.check_pick(
            [slip, "Asian Handicap", "-2.5 1.900 +2.5 1.900", "SCORE_TEAMS: Corners | Asian Handicap"],
            ("Alebrijes CDMX", "Halcones Zuniga SC"), ("total", "over", 4.0, None), 2.0, "Over 4.0",
        )

    def test_highlighted_home_handicap_beats_scores_and_other_lines(self):
        buttons = self.read_buttons(self.make_button_image(), ["1 (-22.5) 1.77"] * 2 + ["2 (+22.5) 1.86"] * 2)
        self.check_pick(
            ["SCORE_TEAMS: Abb Egospor | Beylikduzu Basket", "2:0 Match", "Overview",
             "Bet on match Abb Egospor - Beylikduzu Basket", "Abb Egospor 6 0 Beylikduzu Basket",
             "1st quarter 8 min left", "(6:0)", "Main Totals Handicaps 1st Quarter", "Handicap",
             "1 (-24.5) 2.01 2 (+24.5) 1.65", "1 (-23.5) 1.89 2 (+23.5) 1.75",
             "1 (-22.5) 1.77 2 (+22.5) 1.86", "Result: 🟢", "ODDS: 2.01 | 1.65", *buttons],
            ("Abb Egospor", "Beylikduzu Basket"), ("handicap", "home", -22.5, None), 1.77, "1 (-22.5)",
        )

    def test_highlighted_away_handicap_keeps_full_scoreboard_team_name(self):
        image = self.make_button_image(selected_right=True)
        subtitle = ("Bet on match Hapoel Ironi Arraba - Hapoel Beit Shean Mesilot\n"
                    "Hapoel Ironi Arraba 0 0 Hapoel Beit Shean\nMesilot\n2nd half 58:22\n(0:0; 0:0)")
        with patch.object(pytesseract, "image_to_string", return_value=subtitle):
            teams = _scoreboard_subtitle(image, pytesseract)
        buttons = self.read_buttons(image, ["2 (-1) 1.90"] * 2 + ["1 (+1) 1.85"] * 2)
        self.check_pick(
            [*teams, "Israel Liga Alef", "2:0 Match", "Overview", subtitle, "w Handicap ^",
             "1 (+0.5) 2.70 2 (-0.5) 1.43", "1 (+1) 1.85 2 (-1) 1.90", "ODDS: 2.7 | 1.43", *buttons],
            ("Hapoel Ironi Arraba", "Hapoel Beit Shean Mesilot"), ("handicap", "away", -1.0, None), 1.90,
            "2 (-1)",
        )

    def test_abb_egospor_corrects_known_scoreboard_misreads(self):
        import ocr

        self.assertEqual(ocr._normalize_header_teams(["SCORE_TEAMS: Abb Eaospor | Bevlikduzu Basket"]),
                         ["SCORE_TEAMS: Abb Egospor | Beylikduzu Basket"])
        self.assertEqual(ocr._normalize_header_teams(["SCORE_TEAMS: Abb Easpor | Beylikduzu Basket"]),
                         ["SCORE_TEAMS: Abb Easpor | Beylikduzu Basket"])

    def test_highlighted_full_match_total_ignores_first_half_scoreboard(self):
        image = self.make_button_image()
        header = ("Bet on match Spartakos Kitiou Fc - Doxa Katokopia\n"
                  "Spartakos Kitiou Fc 0 0 Doxa Katokopia\n1st half 11:07\n(0:0)")
        with patch.object(pytesseract, "image_to_string", return_value=header):
            teams = _scoreboard_subtitle(image, pytesseract)
        grid = "Total\nOver (0.5) 1.06 Under (0.5) 9.00\nOver (1.5) 1.35 Under (1.5) 2.90"
        buttons = self.read_buttons(image, ["Over (2.5) 2.05"] * 2 + [
            grid, "Under (2.5) 1.65", "Under (2.5) 1.65",
        ])
        self.check_pick(
            [*teams, "Cyprus 2nd Division", "2:0 Match", "Overview", header, grid,
             "Over (2.5) 2.05 Under (2.5) 1.65", "ODDS: 1.06 | 9.00", *buttons],
            ("Spartakos Kitiou Fc", "Doxa Katokopia"), ("total", "over", 2.5, None), 2.05, "Over 2.5",
        )

    def test_first_half_total_uses_subtitle_and_nearest_market_header(self):
        image = self.make_button_image()
        ImageDraw.Draw(image).rectangle((10, 25, 510, 96), fill=(9, 131, 66))
        with patch.object(pytesseract, "image_to_string", return_value=(
            "Bet on match Bunga Raya Damansara FC - Kedah FA\nBunga Raya 00 Kedah FA\nDamansara FC"
        )):
            teams = _scoreboard_subtitle(image, pytesseract)
        buttons = self.read_buttons(image, ["Over (1.5) 2.00"] * 2 + [
            "Half 1: Next Team To Score Goal Number 1\nHalf 1: Total a\nOver (0.5) 1.17 Under (0.5) 4.65",
        ] + ["Under (1.5) 1.75"] * 2)
        self.check_pick(
            ["TEAMS: Intervals | Half Halves", *teams, "Half 1: Double Chance", *buttons],
            ("Bunga Raya Damansara FC", "Kedah FA"), ("total", "over", 1.5, "Half 1"), 2.0,
            "Half 1: Total Over 1.5",
        )
        self.assertEqual(_parse_photo("\n".join(["TEAMS: Intervals | Half Halves", *buttons]),
                                      self.posted, "Europe/Minsk"), [])

    def test_total_goals_uses_line_badge_and_highlighted_odds(self):
        buttons = self.read_buttons(self.make_button_image(), ["Over 2.10"] * 2 + [
            "1X 1.07 12 1.22 X2 2.45\nRM Total goals = A\n2.5",
            "Under [unreadable price]", "Under =", "2.5",
        ])
        self.check_pick(
            ["SCORE_TEAMS: Aragvi Dusheti | Sioni", "Popular Match 1st half", "Full time result",
             "1 1.42 X 3.65 2 7.30", "ODDS: 1.42 | 3.65", *buttons],
            ("Aragvi Dusheti", "Sioni"), ("total", "over", 2.5, None), 2.10, "Over 2.5",
        )

    def test_proliga_deep_total_table_uses_the_white_tile_without_a_slip(self):
        image = Image.new("RGB", (520, 650), (18, 20, 25))
        draw = ImageDraw.Draw(image)
        for i in range(4):
            y = 375 + i * 63
            draw.rounded_rectangle((18, y, 252, y + 55), radius=8, fill=(48, 50, 55))
            draw.rounded_rectangle((260, y, 502, y + 55), radius=8, fill=(246, 246, 246) if i == 3 else (48, 50, 55))
        grid = ("Over (143.5) 1.68 Under (143.5) 1.97\n"
                "Over (144.5) 1.77 Under (144.5) 1.86\n"
                "Over (145.5) 1.85 Under (145.5) 1.78")
        selected = ["Under (146.5) 1.71"] * 2
        buttons = self.read_buttons(image, selected + [grid, "w Total A\n" + grid])
        self.check_pick(
            ["SCORE_TEAMS: AD Galomar | CB Queluz", "Basketball", grid, "ODDS: 1.68 | 1.97", *buttons],
            ("AD Galomar", "CB Queluz"), ("total", "under", 146.5, None), 1.71, "Under 146.5",
        )
        self.assertEqual(self.read_buttons(image, selected + [grid, "Quarter 1: Total\n" + grid]), [])
        draw.rounded_rectangle((260, 564, 502, 619), radius=8, fill=(48, 50, 55))
        self.assertEqual(self.read_buttons(image, []), [])
        text = f"SCORE_TEAMS: AD Galomar | CB Queluz\nBasketball\nTotal\n{grid}"
        self.assertEqual(_parse_photo(text, self.posted, "Europe/Minsk"), [])
