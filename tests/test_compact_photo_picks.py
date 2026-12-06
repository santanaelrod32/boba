import unittest
from datetime import datetime, timezone

from app import _parse_photo
from tipparse import esports_heading


class CompactPhotoTests(unittest.TestCase):
    posted = datetime(2026, 12, 4, 16, tzinfo=timezone.utc)

    def test_scoreboard_and_recap_cannot_override_a_confirmed_esports_pick(self):
        board = ("Dota 2\nSCORE_TEAMS: Team Tidebound | Froglings\n0 : 0\n1 карта 06:23\n"
                 "Все Исход Тотал Фора Счёт Экспресс\nФора по картам\n1 2\n"
                 "-1.5 2.6 +1.5 1.43\nResult: ✅\nODDS: ? | 1.43")
        self.assertEqual(_parse_photo(board, self.posted, "Europe/Minsk"), [])
        marker = "\nESPORTS_BUTTON: market=map_handicap odds=2.6 selection=1 line=-1.5"
        pick, = _parse_photo(board + marker, self.posted, "Europe/Minsk")
        self.assertEqual((pick["market"]["side"], pick["odds"], pick["is_acca"]), ("home", 2.6, False))
        self.assertEqual(_parse_photo(board + marker * 2, self.posted, "Europe/Minsk"), [])

    def test_result_scope_comes_from_the_market_not_the_tabs(self):
        for text in ("Match Map 2\nResult\nMap 1", "Матч Карта 2\nИсход: Карта 1"):
            self.assertEqual(esports_heading(text), ("map_result", 1))
        self.assertEqual(esports_heading("Popular Match 2nd map\nResult"), ("result", None))
