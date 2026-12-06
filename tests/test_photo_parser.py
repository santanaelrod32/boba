import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import _parse_photo


class PhotoParserTests(unittest.TestCase):
    posted = datetime(2026, 3, 1, tzinfo=timezone.utc)

    def test_alternative_handicap_uses_the_complete_fixture_on_the_slip(self):
        text = """X Tuzos Pachuca -1.5
Alternative Handicap 2-Way
Tuzos Pachuca v Industriales de Altamira FC
SCORE_TEAMS: Tuzos Pachuca | Industriales de
ODDS: ? | 2.75"""
        [pick] = _parse_photo(text, self.posted, "Europe/Minsk")
        self.assertEqual((pick["home"], pick["away"], pick["odds"]),
                         ("Tuzos Pachuca", "Industriales de Altamira FC", 2.75))
        self.assertEqual(pick["market"], {
            "type": "handicap", "side": "home", "line": -1.5, "period": None
        })

    def test_white_button_requires_supported_market_and_unique_selection(self):
        cases = (
            ("Aruküla SK | Hc Tallas Tallinn", "[?] Handicap A", "odds=1.75 selection=1 line=+1.5",
             "handicap", "home", 1.5, 1.75),
            ("Haukar | Tindastoll", "[?] Winner ^", "odds=2.33 selection=2",
             "1x2", "away", None, 2.33),
            ("Phantom Esports | MayBe", "2nd map result", "odds=1.72 selection=2",
             "map_result", "away", 2, 1.72),
        )
        for teams, heading, marker, kind, side, line, odds in cases:
            with self.subTest(market=kind):
                raw = f"SCORE_TEAMS: {teams}\n{heading}\nODDS: 1.49 | 2.33"
                self.assertEqual(_parse_photo(raw, self.posted, "Europe/Minsk"), [])
                text = f"{raw}\nBUTTON: {marker}"
                [pick] = _parse_photo(text, self.posted, "Europe/Minsk")
                self.assertEqual((pick["market"]["type"], pick["market"]["side"], pick["market"]["line"], pick["odds"]),
                                 (kind, side, line, odds))
                self.assertEqual(_parse_photo(text + "\nBUTTON: odds=1.80 selection=1", self.posted, "Europe/Minsk"), [])

    def test_next_goal_uses_explicit_fixture_and_selected_odds(self):
        text = """SCORE_TEAMS: Goalscorers | ae pee
Next Goal
ABB to score 4th goal
Real Oruro v ABB
ODDS: ? | 2.1"""
        [pick] = _parse_photo(text, self.posted, "Europe/Minsk")
        self.assertEqual((pick["home"], pick["away"]), ("Real Oruro", "ABB"))
        self.assertEqual(pick["market"], {
            "type": "next_goal", "side": "away", "line": 4, "period": "Next Goal"
        })
        self.assertEqual(pick["odds"], 2.1)

    def test_selected_map_result_is_recorded_as_unsupported_market(self):
        text = """SCORE_TEAMS: Sangal Esports | Iberian Soul
2nd map result
Map 2
BLUE: odds=2.30 selection=2"""
        [pick] = _parse_photo(text, self.posted, "Europe/Minsk")
        self.assertEqual(pick["market"], {
            "type": "map_result", "side": "away", "line": 2, "period": "Map 2"
        })
        self.assertEqual(pick["selection_text"], "Map 2 result — Iberian Soul")
        self.assertEqual(pick["odds"], 2.3)

    def test_marked_table_cell_with_truncated_price_is_rejected(self):
        text = """SCORE_TEAMS: Ironi Nahariya | Elitzur Netanya
Spread Money
Total
O159.5 1.8
MARK: col=Total row=1
ODDS: 1.8 | 1.45"""
        self.assertEqual(_parse_photo(text, self.posted, "Europe/Minsk"), [])

    def test_marked_basketball_total_ignores_the_quarter_tab(self):
        text = """SCORE_TEAMS: Ironi Nahariya | Elitzur Netanya
Bet Builder Flash Bets Team Quarter
Game Lines
Spread Money
MARK: col=Total row=1 line=159.5 odds=1.83"""
        [pick] = _parse_photo(text, self.posted, "Europe/Minsk")
        self.assertEqual(pick["sport"], "basketball")
        self.assertEqual(pick["market"], {
            "type": "total", "side": "over", "line": 159.5, "period": None
        })
        self.assertEqual(pick["odds"], 1.83)

    def test_photo_without_exact_selected_odds_is_rejected(self):
        text = """Next Goal
ABB to score 4th goal
Real Oruro v ABB
ODDS: ? | ?"""
        self.assertEqual(_parse_photo(text, self.posted, "Europe/Minsk"), [])


if __name__ == "__main__":
    unittest.main()
