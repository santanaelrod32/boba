import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import pytesseract
from PIL import Image, ImageDraw

import ocr
from app import _parse_photo


class ColoredMarketTests(unittest.TestCase):
    posted = datetime(2026, 12, 4, tzinfo=timezone.utc)

    def check_pick(self, rows, sport, event, kind, side, line, period, price):
        pick, = _parse_photo("\n".join([sport, *rows]), self.posted, "Europe/Minsk")
        self.assertEqual(pick["event"], event)
        self.assertEqual(pick["market"], {"type": kind, "side": side, "line": line, "period": period})
        self.assertEqual(pick["odds"], price)

    @staticmethod
    def words(rows):
        return dict(zip(("text", "left", "top", "height"), zip(*rows)))

    def test_youth_handicap_footer_matches_the_exact_team_column(self):
        image = Image.new("RGB", (350, 605), (38, 40, 50))
        words = [("Main", 40, 410, 10), ("Bets", 73, 411, 9), ("Handicap", 37, 508, 10),
                 ("Handicap", 186, 508, 10), ("1.84", 85, 546, 8), ("1.89", 242, 546, 8)]
        data = self.words([*words, ("-10.5", 15, 583, 13)])
        reads = ["Handicap Gdemam (U21)\n(10.5)\n1.84", "Handicap Nacional Natacao\n(U21) (-10.5)\n1.89"]
        with patch.object(ocr, "_read_region", side_effect=reads):
            rows = ocr._annotated_handicap_grid(image, data, 1, pytesseract)
        self.check_pick(rows, "Basketball", "Gdemam (U21) — Nacional Natacao (U21)",
                        "handicap", "away", -10.5, None, 1.89)
        with patch.object(ocr, "_read_region", side_effect=reads):
            self.assertEqual(ocr._annotated_handicap_grid(
                image, self.words([*words, ("-9.5", 15, 583, 13)]), 1, pytesseract,
            ), [])
        with patch.object(ocr, "_read_region", side_effect=reads):
            table = ocr._annotated_handicap_grid(image, self.words(words), 1, pytesseract)
        text = "\n".join(["Basketball", *table])
        self.assertEqual(_parse_photo(text, self.posted, "Europe/Minsk"), [])
        self.assertEqual(_parse_photo(text, self.posted, "Europe/Minsk", caption="1.89"), [])
        self.assertEqual(_parse_photo(text, self.posted, "Europe/Minsk", caption="10.5"), [])
        pick, = _parse_photo(text, self.posted, "Europe/Minsk", caption="−10.5")
        self.assertEqual((pick["market"]["side"], pick["market"]["line"], pick["odds"]), ("away", -10.5, 1.89))

    def test_green_check_selects_sportiva_row_not_duplicate_odds_above(self):
        image = Image.new("RGB", (787, 1014), (38, 40, 50))
        draw = ImageDraw.Draw(image)
        draw.line([(179, 946), (203, 962), (227, 916)], fill=(51, 197, 89), width=22)
        data = self.words([
            ("Additional", 87, 707, 24), ("handicap", 247, 707, 30),
            ("-27.5", 80, 840, 16), ("1.99", 313, 838, 19), ("27.5", 428, 840, 16), ("1.75", 661, 839, 19),
            ("-25.5", 80, 928, 16), ("1.75", 314, 927, 19), ("25.5", 428, 928, 16), ("1.99", 660, 926, 19),
        ])
        reads = ["Sportiva Italiana (W)", "Azul y Rojo (W)"]
        with patch.object(ocr, "_read_region", side_effect=reads):
            rows = ocr._marked_handicap_grid(image, data, 1, pytesseract)
        self.check_pick(rows, "Basketball", "Sportiva Italiana (W) — Azul y Rojo (W)",
                        "handicap", "home", -25.5, None, 1.75)
        draw.rectangle((150, 890, 250, 992), fill=(38, 40, 50))
        self.assertEqual(ocr._marked_handicap_grid(image, data, 1, pytesseract), [])

    def test_orange_vertical_esports_tile_identifies_ryvex_map_two(self):
        image = Image.new("RGB", (927, 937), (38, 40, 50))
        ImageDraw.Draw(image).rounded_rectangle((42, 806, 884, 884), radius=13, fill=(249, 127, 0))
        for label in ("() 2карта победитель", "() 2 карта победитель"):
            with (patch.object(ocr, "_read_region", side_effect=[label, "DONSTU 2.02", "DONSTU 2.02", "RYVEX"]),
                  patch.object(ocr, "_read_prepared", return_value="1.70")):
                rows = ocr._orange_map_winner(image, pytesseract, "eng+rus")
            self.check_pick(rows, "Counter-Strike", "DONSTU — RYVEX", "map_result", "away", 2, "Map 2", 1.70)
        with (patch.object(ocr, "_read_region", side_effect=["2 карта победитель", "DONSTU 2.02", "DONSTU 2.02", "RYVEX"]),
              patch.object(ocr, "_read_prepared", side_effect=["1.70", "1.10"])):
            self.assertEqual(ocr._orange_map_winner(image, pytesseract, "eng+rus"), [])

    def test_outlined_total_badge_keeps_the_middle_line_not_the_first(self):
        image = Image.new("RGB", (927, 979), (38, 40, 50))
        ImageDraw.Draw(image).rectangle((148, 785, 248, 853), outline=(118, 140, 163), width=2)
        with patch.object(ocr, "_read_prepared", return_value="3.5"):
            marker = ocr._selected_total(image, (38, 872, 458, 962), (468, 872, 888, 962),
                                         ("OVER", "1.80", None), "", pytesseract)
        self.check_pick(["SCORE_TEAMS: Union Sportive Tataouine | Megrine", marker], "Football",
                        "Union Sportive Tataouine — Megrine", "total", "over", 3.5, None, 1.80)
        with patch.object(ocr, "_read_prepared", side_effect=["3.5", "2.5"]):
            self.assertIsNone(ocr._selected_total(image, (38, 872, 458, 962), (468, 872, 888, 962),
                                                  ("OVER", "1.80", None), "", pytesseract))

    def test_b8_map_button_keeps_short_team_name_from_scoreboard(self):
        image = Image.new("RGB", (789, 1012), (38, 40, 50))
        with patch.object(ocr, "_read_region", side_effect=["0:0", "B8", "Pure"]):
            rows = ocr._cs2_scoreboard_teams(image, pytesseract)
        rows.append("ESPORTS_BUTTON: market=map_result odds=1.65 selection=1 map=1")
        self.check_pick(rows, "CS2", "B8 — Pure", "map_result", "home", 1, "Map 1", 1.65)
