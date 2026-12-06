import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytesseract
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ocr
import sports
from app import _parse_photo


class EsportsPhotoTests(unittest.TestCase):
    posted = datetime(2026, 12, 4, 16, tzinfo=timezone.utc)

    def test_one_win_receipt_identifies_map_two_winner_without_a_highlight(self):
        receipt = ("Событие 1\nCS2 · Международные · European Pro League Qualifier\n"
                   "KAMUI\nYoung TigeRES 7 0\nК1\nКарта 2. Победитель, Young TigeRES 1.64\n"
                   "Открыта · Ординар 1.64")
        rows = ocr._esports_receipt(receipt)
        pick, = _parse_photo("\n".join(rows), self.posted, "Europe/Minsk")
        self.assertEqual((pick["home"], pick["away"]), ("KAMUI", "Young TigeRES"))
        self.check_market(pick, "map_result", "away", 2, "Map 2", 1.64)
        self.assertEqual(ocr._esports_receipt(receipt.replace(", Young TigeRES", ", Other Team")), [])
        self.assertEqual(ocr._esports_receipt(receipt.replace("Young TigeRES 1.64", "Young TigeRES")), [])
        self.assertEqual(ocr._esports_receipt(receipt.replace("Ординар", "Экспресс")), [])

    def test_blue_tulpar_tile_uses_its_own_panel_title_and_price(self):
        image = Image.new("RGB", (1280, 557), (230, 230, 230))
        for title, selected, price, market, line, period in (
                ("Победитель", "Tulpar 1.57", 1.57, "1x2", None, None),
                ("Карта 2. Победитель", "Tulpar 1.67", 1.67, "map_result", 2, "Map 2"),
        ):
            with self.subTest(title=title):
                reads = [title, selected, selected, "ABT 2.08", "ABT 2.08"]
                with (patch.object(ocr, "find_blue_buttons", return_value=[(27, 496, 321, 535)]),
                      patch.object(ocr, "_read_region", side_effect=reads)):
                    rows = ocr._named_esports_result_row(image, pytesseract, "eng+rus", blue=True)
                pick, = _parse_photo("\n".join(rows), self.posted, "Europe/Minsk")
                self.assertEqual((pick["home"], pick["away"]), ("Tulpar", "ABT"))
                self.check_market(pick, market, "home", line, period, price)

    def test_leo_role_scoreboard_preserves_both_team_names_and_truncation(self):
        image = Image.new("RGB", (1015, 1035))
        reads = ["0:0", "Leo Team", "Leo Team", "Team Spirit Acade...", "Team Spirit Acade..."]
        with patch.object(ocr, "_read_region", side_effect=reads):
            teams, = ocr._cs2_role_header(image, pytesseract)
        marker = "ESPORTS_BUTTON: market=map_result odds=1.83 selection=2 map=1"
        pick, = _parse_photo(f"{teams}\n{marker}", self.posted, "Europe/Minsk")
        self.assertEqual((pick["home"], pick["away"]), ("Leo Team", "Team Spirit Acade..."))
        self.check_market(pick, "map_result", "away", 1, "Map 1", 1.83)

    def test_named_compact_result_row_uses_white_team_tile_and_its_odds(self):
        image = Image.new("RGB", (1200, 460), (18, 20, 25))
        draw = ImageDraw.Draw(image)
        light, dark = (246, 246, 246), (48, 50, 55)
        draw.rectangle((18, 397, 594, 434), fill=dark)
        draw.rectangle((604, 397, 1180, 434), fill=light)
        self.assertEqual(ocr.find_white_buttons(image), [])
        for second_read, expected in (("Team V 1.52", True), ("Team V 1.5", False)):
            with self.subTest(second_read=second_read):
                reads = ["[J Result", "Team Allied 2.35", "Team Allied 2.35", "Team V 1.52\n|", second_read]
                with patch.object(pytesseract, "image_to_string", side_effect=reads):
                    rows = ocr._named_esports_result_row(image, pytesseract, "eng")
                if expected:
                    pair, marker = rows
                    self.assertEqual(pair, "SCORE_TEAMS: Team Allied | Team V")
                    pick = self.pick("Dota 2", ("Team Allied", "Team V"), marker)
                    self.check_market(pick, "1x2", "away", None, None, 1.52)
                else:
                    self.assertEqual(rows, [])

    def test_compact_left_baks_tile_survives_an_unreadable_dark_peer_crop(self):
        image = Image.new("RGB", (1174, 302), (18, 20, 25))
        draw = ImageDraw.Draw(image)
        draw.rectangle((20, 248, 578, 289), fill=(246, 246, 246))
        draw.rectangle((588, 248, 1147, 289), fill=(48, 50, 55))
        reads = ["[J Result", "BakS Esports 1.87", "BakS Esports 1.87", "",
                 "Basement Boys 1.83", "Basement Boys 1.83"]
        with patch.object(pytesseract, "image_to_string", side_effect=reads):
            pair, marker = ocr._named_esports_result_row(image, pytesseract, "eng")
        self.assertEqual(pair, "SCORE_TEAMS: BakS Esports | Basement Boys")
        pick = self.pick("Counter-Strike", ("BakS Esports", "Basement Boys"), marker)
        self.check_market(pick, "1x2", "home", None, None, 1.87)

    def test_compact_result_table_reads_background_without_requiring_a_tile_border(self):
        data = {
            "text": ["Result", "2.35", "1.52"],
            "top": [368, 420, 420], "left": [70, 579, 1190], "height": [14, 12, 12],
        }
        image = Image.new("RGB", (1258, 463), (48, 50, 55))
        reads = ["Result", "Team Allied 2.35", "Team Allied 2.35", "Team V 1.52", "Team V 1.52"]
        for background, expected in (
                ((246, 246, 246), "ESPORTS_BUTTON: market=result odds=1.52 selection=2"),
                ((48, 50, 55), "ESPORTS_RESULT_TABLE: Team Allied @ 2.35 | Team V @ 1.52"),
        ):
            with self.subTest(background=background):
                ImageDraw.Draw(image).rectangle((630, 401, 1257, 454), fill=background)
                with patch.object(pytesseract, "image_to_string", side_effect=reads):
                    teams, marker = ocr._compact_result_table(image, data, 1, pytesseract, "eng")
                self.assertEqual(teams, "SCORE_TEAMS: Team Allied | Team V")
                self.assertEqual(marker, expected)

    def test_unmarked_result_table_can_use_aligned_high_confidence_words(self):
        image = Image.new("RGB", (1258, 463), (48, 50, 55))
        data = {
            "text": ["Result", "Team", "Allied", "2.35", "Team", "V", "1.52"],
            "top": [368, 420, 419, 420, 420, 420, 420],
            "left": [70, 30, 73, 579, 644, 688, 1196], "height": [14] + [12] * 6,
            "conf": [95] * 7,
        }
        reads = ["Result", "Team Allied 2.35", "Team Allied 2.35", ""]
        with patch.object(pytesseract, "image_to_string", side_effect=reads):
            self.assertIn("ESPORTS_RESULT_TABLE: Team Allied @ 2.35 | Team V @ 1.52",
                          ocr._compact_result_table(image, data, 1, pytesseract, "eng"))
        data["conf"][-1] = 55
        with patch.object(pytesseract, "image_to_string", side_effect=reads):
            self.assertEqual(ocr._compact_result_table(image, data, 1, pytesseract, "eng"), [])

    def test_pcific_timeout_header_recovers_the_second_map_selection(self):
        image = Image.new("RGB", (1320, 1231), (18, 20, 25))
        raw = "O:; 1 TES\nPCIFIC Esports i Timeout Revise\ns|13)(olo)"
        with patch.object(pytesseract, "image_to_string", return_value=raw):
            pair, = ocr._scoreboard_subtitle(image, pytesseract, counter_strike=True)
        marker = "ESPORTS_BUTTON: market=map_result odds=1.65 selection=1 map=2"
        text = f"CS2. Fiesta Series #4\n{pair}\nИсход\nКарта 2\n{marker}"
        pick, = _parse_photo(text, self.posted, "Europe/Minsk")
        self.assertEqual(pick["event"], "PCIFIC Esports — Revise")
        self.check_market(pick, "map_result", "home", 2, "Map 2", 1.65)
        self.assertEqual(_parse_photo(text.replace(pair, "PCIFIC Esports [?] Timeout"),
                                      self.posted, "Europe/Minsk"), [])

    def test_pcific_market_heading_can_include_the_close_icon(self):
        heading = "Q Все Матч Ме ЕТ Картаз\n/) Исход x\nКарта 2"
        marker = self.marker(heading, "1 1.65", "2 2.1")
        pick = self.pick("CS2. Fiesta Series #4", ("PCIFIC Esports", "Revise"), marker)
        self.check_market(pick, "map_result", "home", 2, "Map 2", 1.65)

    def test_stacked_scoreboard_supports_a_map_table_without_a_bet_slip(self):
        image = Image.new("RGB", (1320, 1050), (18, 20, 25))
        marker = "ESPORTS_BUTTON: market=map_result odds=1.60 selection=1 map=2"
        with patch.object(pytesseract, "image_to_string", side_effect=["Eternal Fire\nLynn Vision", "O 1\n0 0 @"]):
            rows = ocr._esports_header(image, pytesseract, [marker], [], counter_strike=True)
        pick, = _parse_photo("\n".join(rows + [marker]), self.posted, "Europe/Minsk")
        self.assertEqual(pick["event"], "Eternal Fire — Lynn Vision")
        self.check_market(pick, "map_result", "home", 2, "Map 2", 1.60)

    def pick(self, screenshot_text, teams, marker):
        text = f"{screenshot_text}\nSCORE_TEAMS: {' | '.join(teams)}\n{marker}"
        pick, = _parse_photo(text, self.posted, "Europe/Minsk")
        self.assertEqual((pick["home"], pick["away"]), teams)
        self.assertEqual(pick["sport"], "esports")
        self.assertEqual(pick["event_time"], int(self.posted.timestamp()))
        self.assertTrue(pick["time_assumed"])
        return pick

    def check_market(self, pick, kind, side, line, period, odds):
        self.assertEqual(pick["market"], {"type": kind, "side": side, "line": line, "period": period})
        self.assertEqual(pick["odds"], odds)

    def marker(self, heading, chosen, peer, *, right=False, opposite=None):
        image = Image.new("RGB", (520, 360))
        box, other = (260, 270, 502, 330), (18, 270, 252, 330)
        if not right:
            box, other = other, box
        reads = [heading] + ([opposite] if opposite is not None else [])
        with patch.object(pytesseract, "image_to_string", return_value=chosen):
            selected = ocr._read_button_tile(image, box, pytesseract)
        with patch.object(pytesseract, "image_to_string", return_value=peer):
            alternative = ocr._read_button_tile(image, other, pytesseract)
        with patch.object(ocr, "_read_region", side_effect=reads):
            return ocr._esports_button(image, box, other, selected, alternative, pytesseract, "eng+rus")

    def test_russian_round_handicap_uses_orange_team_two_odds(self):
        image = Image.new("RGB", (1280, 410), (37, 38, 46))
        ImageDraw.Draw(image).rounded_rectangle((1158, 254, 1253, 291), radius=8, fill=(250, 109, 23))
        with (patch.object(ocr, "_read_region", side_effect=["1 карта - Фора по раундам", "-5.5+"]),
              patch.object(pytesseract, "image_to_string", return_value="2.00")):
            marker, = ocr._russian_round_button(image, pytesseract, "eng+rus")
        pick = self.pick("Киберспорт · Counter-Strike\n1 карта - Фора по раундам 1.72 -5.5+ 2.00",
                         ("BEBOP", "TULPAR"), marker)
        self.check_market(pick, "round_handicap", "away", 5.5, "Map 1", 2.0)

    def test_numbered_map_handicap_is_not_a_series_handicap(self):
        marker = self.marker("1ST MAP\n1st map handicap", "Hcap (-2.5) 1.70", "Hcap (+2.5) 2.09")
        pick = self.pick("Esports / Counter-Strike", ("Eternal Fire", "Lynn Vision"), marker)
        self.check_market(pick, "round_handicap", "home", -2.5, "Map 1", 1.7)
        old_marker = "ESPORTS_BUTTON: market=map_handicap odds=1.70 selection=1 line=-2.5"
        old_pick = self.pick("Esports / Counter-Strike\n1st map handicap",
                             ("Eternal Fire", "Lynn Vision"), old_marker)
        self.assertEqual(old_pick["market"], pick["market"])

    def test_total_maps_does_not_borrow_odds_from_a_nearby_winner_row(self):
        text = ("Counter-Strike · European Pro League\nTEAMS: KAMUI | Young TigeRES\n"
                "Победитель\nKAMUI 1.67 Young TigeRES 2.08\nТотал карт\n"
                "Меньше 2.5 1.85 Больше 2.5 1.85\nODDS: 1.67 | 2.5")
        self.assertEqual(_parse_photo(text, self.posted, "Europe/Minsk"), [])
        marker = self.marker("Тотал карт", "Under (2.5) 1.85", "Over (2.5) 1.85")
        pick = self.pick(text, ("KAMUI", "Young TigeRES"), marker)
        self.check_market(pick, "map_total", "under", 2.5, "Series maps", 1.85)

    def test_selected_map_result_recovers_team_labels_around_live_badge(self):
        text = ("< С$2. Elisa Open Suomi Season 14\nPrestige [?] LIVE HAVU Gaming\n"
                "Исход ^\nКарта 3\nESPORTS_BUTTON: market=map_result odds=1.65 selection=2 map=3")
        pick, = _parse_photo(text, self.posted, "Europe/Minsk")
        self.assertEqual((pick["home"], pick["away"]), ("Prestige", "HAVU Gaming"))
        self.check_market(pick, "map_result", "away", 3, "Map 3", 1.65)
        self.assertEqual(_parse_photo(text.replace("Prestige [?] LIVE HAVU Gaming", "LIVE"),
                                      self.posted, "Europe/Minsk"), [])

    def test_maps_handicap_uses_highlighted_team_column(self):
        heading = "Result\nTotal maps\n[J Maps handicap A\nGAMERLEGION TEAM LYNX"
        marker = self.marker(heading, "Hcap (-1.5) 1.72", "Hcap (+1.5) 2.05")
        pick = self.pick("Dota 2. DreamLeague\nMatch Video\nMap 1\n11:42\n" + heading,
                         ("GamerLegion", "Team Lynx"), marker)
        self.check_market(pick, "map_handicap", "home", -1.5, "Series maps", 1.72)

    def test_russian_map_one_result_extracts_p2(self):
        heading = "Все Матч Карта 1 Карта 2 Карта 3\nИсход\nКарта 1"
        marker = self.marker(heading, "П2 1.8", "П1 1.9", right=True)
        pick = self.pick("Dota 2. Esports Pro Circuit Season 4\nHokori 28:24 Old Blood\n" + heading,
                         ("Hokori", "Old Blood"), marker)
        self.check_market(pick, "map_result", "away", 1, "Map 1", 1.8)

    def test_english_second_map_result_uses_first_team(self):
        heading = "Popular Match 2nd map\n[| 2nd map result A"
        marker = self.marker(heading, "1 1.90", "2 res.", opposite="Z")
        pick = self.pick("Esports Pro Circuit\nMatch Video\n31:47\n" + heading, ("Hokori", "oldblood"), marker)
        self.check_market(pick, "map_result", "home", 2, "Map 2", 1.90)

    def test_match_result_keeps_truncated_opponent_for_verified_lookup(self):
        heading = "Popular Match 2nd map\n[| Result A"
        marker = self.marker(heading, "1 2.00", "2 1.72")
        image = Image.new("RGB", (1320, 1357))
        with patch.object(ocr, "_read_region", return_value="Team Spirit Acade..."):
            row, = ocr._esports_header(image, pytesseract, [marker],
                                        ["SCORE_TEAMS: АВТ Esports | Team Spirit Acade rN"])
        teams = tuple(part.strip() for part in row.partition(":")[2].split("|"))
        self.assertEqual(teams, ("ABT Esports", "Team Spirit Acade..."))
        pick = self.pick("Esports / Counter-Strike\nMatch Video\nMap not started\n" + heading, teams, marker)
        self.check_market(pick, "1x2", "home", None, None, 2.0)

        event = {"home": "ABT", "away": "Team Spirit Academy", "event_id": 42, "women": False,
                 "sport": "esports", "status": "Live", "start": int(self.posted.timestamp()) - 3600}
        with (patch.object(sports, "_search_sofa", return_value=[event]),
              patch.object(sports, "_sofa_cache", {})):
            result = sports.lookup_sofascore("esports", *teams, now=int(self.posted.timestamp()))
        self.assertTrue(result["fixture_verified"])
        self.assertEqual(result["away"], "Team Spirit Academy")
        self.assertEqual(sports._sofa_team_rank("team spirit acade...", "team spirit"), 0)
        self.assertEqual(sports._sofa_team_rank("team spirit acade...", "team spirit academy reserve"), 0)

    def test_selected_esports_totals_accept_english_and_russian_labels(self):
        for heading, selected, peer, kind, period in (
            ("Total maps", "Over (2.5) 2.05", "Under (2.5) 1.70", "map_total", "Series maps"),
            ("1 карта - Тотал раундов", "Больше (20.5) 1.75", "Меньше (20.5) 1.96", "round_total", "Map 1"),
        ):
            with self.subTest(heading=heading):
                marker = self.marker(heading, selected, peer)
                pick = self.pick("Esports\n" + heading, ("Hokori", "Old Blood"), marker)
                _, _, line, _ = ocr._parse_button_text(selected)
                self.check_market(pick, kind, "over", float(line), period, float(selected.split()[-1]))
