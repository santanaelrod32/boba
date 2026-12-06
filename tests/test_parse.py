import os, sys, unittest
from datetime import datetime, timezone
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tipparse import parse, _teams

P = datetime(2026, 11, 18, 10, 0, tzinfo=timezone.utc)

class ParseTests(unittest.TestCase):
    def test_ocr_headings_and_overlong_team_names_are_rejected(self):
        for heading in ("Pre match Esports Counter Strike PGL Major Singapore", "PGL Major Singapore",
                        "Pre-match Counter Strike", "Esports Counter Strike", "Live Counter Strike",
                        "One Two Three Four Five Six"):
            with self.subTest(heading=heading):
                self.assertIsNone(_teams(f"{heading} vs Real Team"))

    def test_market_headers_are_not_misread_as_teams(self):
        for heading in ("Main Markets / Map 1 / Winner", "Match Markets / Map 2",
                        "Winner / Map handicap", "Map 3 / Total maps", "Map3 / Real Team"):
            with self.subTest(heading=heading):
                self.assertIsNone(_teams(heading))

    def test_sport_breadcrumb_is_not_a_matchup(self):
        for header in ("Football / Cameroon", "Live > Esports / Dota 2", "Basketball / Israel"):
            with self.subTest(header=header):
                self.assertIsNone(_teams(header))
        self.assertEqual(_teams("Unisport Bafang / Gazelle Garoua"), ("Unisport Bafang", "Gazelle Garoua"))

    def test_russian_ocr_garbage_is_removed_only_as_a_leading_token(self):
        for prefix in ("гоп!", "гоп:", "го!", "ставка"):
            with self.subTest(prefix=prefix):
                self.assertEqual(_teams(f"{prefix} Nahariya — Elitzur Netanya"),
                                 ("Nahariya", "Elitzur Netanya"))
                self.assertEqual(_teams(f"Elitzur Netanya — {prefix} Nahariya"),
                                 ("Elitzur Netanya", "Nahariya"))
        self.assertEqual(_teams("Nahariya Ставка — Elitzur Netanya"),
                         ("Nahariya Ставка", "Elitzur Netanya"))

    def test_esports_in_real_team_name_is_not_treated_as_a_heading(self):
        self.assertEqual(_teams("RED Canids Academy — Gremio Esports"),
                         ("RED Canids Academy", "Gremio Esports"))

    def test_fulltime_bet_slip_with_a_slash_between_teams(self):
        text = "X Philippine Army 2.00\nFulltime Result\nMendiola FC / Philippine Army\n18:05"
        tip, = parse(text, P)
        self.assertEqual((tip["home"], tip["away"], tip["market"]["side"], tip["odds"]),
                         ("Mendiola FC", "Philippine Army", "away", 2.0))
        self.assertIsNone(tip["event_time"])  # The in-play clock is not the kickoff.

    def test_double_chance_slip_keeps_team_or_draw_and_row_odds(self):
        text = """Israel Liga Bet South
Hapoel Bnei Kuseife or Draw 4.00
Double Chance
Hapoel Ashkelon v Hapoel Bnei Kuseife
12:46"""
        tip, = parse(text, P)
        self.assertEqual((tip["home"], tip["away"], tip["market"]["type"], tip["market"]["side"], tip["odds"]),
                         ("Hapoel Ashkelon", "Hapoel Bnei Kuseife", "dc", "X2", 4.0))
        self.assertIsNone(tip["event_time"])

    def test_double_chance_team_and_draw_order(self):
        for pick, side in (("Hapoel Ashkelon or Draw", "1X"), ("Draw or Hapoel Bnei Kuseife", "X2")):
            with self.subTest(pick=pick):
                tip, = parse(f"{pick}\nDouble Chance\nHapoel Ashkelon v Hapoel Bnei Kuseife", P)
                self.assertEqual((tip["market"]["type"], tip["market"]["side"]), ("dc", side))

    def test_double_chance_codes_and_ambiguous_draw(self):
        for code, side in (("1X", "1X"), ("X2", "X2"), ("2X", "X2"), ("12", "12")):
            with self.subTest(code=code):
                tip, = parse(f"Double Chance\n{code} 1.90\nHapoel Ashkelon v Hapoel Bnei Kuseife", P)
                self.assertEqual((tip["market"]["type"], tip["market"]["side"], tip["odds"]), ("dc", side, 1.9))
        tip, = parse("Draw\nDouble Chance\nHapoel Ashkelon v Hapoel Bnei Kuseife", P)
        self.assertEqual((tip["market"]["type"], tip["market"]["side"]), ("dc", None))
        tip, = parse("Hapoel Ashkelon or Draw, Hapoel Bnei Kuseife or Draw\nHapoel Ashkelon v Hapoel Bnei Kuseife", P)
        self.assertEqual((tip["market"]["type"], tip["market"]["side"]), ("dc", None))

    def test_draw_no_bet_uses_named_team_and_standalone_odds(self):
        text = """Draw No Bet
Hapoel Bnei Kuseife
1.80
Hapoel Ashkelon v Hapoel Bnei Kuseife"""
        tip, = parse(text, P)
        self.assertEqual((tip["market"]["type"], tip["market"]["side"], tip["odds"]), ("dnb", "away", 1.8))
        coded, = parse("Hapoel Ashkelon v Hapoel Bnei Kuseife\nDraw No Bet: W2 @1.80", P)
        self.assertEqual((coded["market"]["type"], coded["market"]["side"], coded["odds"]), ("dnb", "away", 1.8))

    def test_screenshot_bet_slips_win_over_ui_text(self):
        basketball = """FIBA Asia Cup Pre-Qualifiers
Mongolia 37 34 Malaysia
BONUS
In Possession Malaysia
Bet Builder
Flash Bets
Game Lines
Spread Total Money
Over 165.5 1.83
Total 2-Way
Mongolia vs Malaysia
03:26
ODDS: 1.86 | 1.86"""
        handball = """Asian Championship Women
South Korea (W) 25 16 Kazakhstan (W)
bet365
BONUS
In Possession
Bet Builder
Flash Bets
[?] Under 57.5 1.80
Total 2-Way
South Korea (W) vs Kazakhstan (W)"""
        a, b = parse(basketball, P)[0], parse(handball, P)[0]
        self.assertEqual((a["home"], a["away"], a["market"]["side"], a["market"]["line"]),
                         ("Mongolia", "Malaysia", "over", 165.5))
        self.assertEqual((b["home"], b["away"], b["market"]["side"], b["market"]["line"]),
                         ("South Korea (W)", "Kazakhstan (W)", "under", 57.5))
        self.assertEqual((a["odds"], b["odds"], a["sport"], a["event_time"]),
                         (1.83, 1.80, "basketball", None))

    def test_explicit_matchup_is_extracted_from_slip_line(self):
        tip = parse("Over 165.5 / Total 2-Way / Mongolia vs Malaysia", P)[0]
        self.assertEqual((tip["home"], tip["away"], tip["market"]["line"]), ("Mongolia", "Malaysia", 165.5))

    def test_invalid_event_candidates_are_rejected(self):
        for line in ("Mongolia", "[?] vs Malaysia", "Mongolia vs [?]", "Mongolia vs Total",
                     "bet365 vs Malaysia", "1xbet vs Mongolia", "BONUS vs Mongolia",
                     "In Possession vs Malaysia", "Payment vs Оплата", "Bet Builder vs Flash Bets",
                     "Spread vs Mongolia", "Mongolia vs Money", "Under 57.5 vs Kazakhstan",
                     "Mongolia vs Malaysia vs Thailand", "Stream — Vv", "South Korea vs Live",
                     "Watch vs Kazakhstan", "AB vs Mongolia", "Mongolia vs Vv (W)"):
            with self.subTest(line=line):
                self.assertIsNone(_teams(line))
        self.assertEqual(_teams("Mongolia - Malaysia"), ("Mongolia", "Malaysia"))
        self.assertEqual(_teams("Leon vs Tigres | Stake 3%"), ("Leon", "Tigres"))

    def test_english_total(self):
        t = parse("\u26bd Premier League\nArsenal vs Chelsea 18.11 20:45\nOver 2.5 goals @1.90\nStake 3%", P)
        self.assertEqual(len(t), 1); t = t[0]
        self.assertEqual((t["home"], t["away"], t["sport"]), ("Arsenal", "Chelsea", "football"))
        self.assertEqual(t["market"]["type"], "total"); self.assertEqual(t["market"]["side"], "over")
        self.assertEqual(t["market"]["line"], 2.5); self.assertEqual(t["odds"], 1.9); self.assertEqual(t["stake"], "3%")
        self.assertEqual(t["event_time_text"], "18.11.2026 20:45"); self.assertFalse(t["time_assumed"])
        self.assertEqual(t["missing"], [])

    def test_russian_p1(self):
        t = parse("\u0424\u0443\u0442\u0431\u043e\u043b. \u0420\u0435\u0430\u043b \u041c\u0430\u0434\u0440\u0438\u0434 - \u0411\u0430\u0440\u0441\u0435\u043b\u043e\u043d\u0430\n\u041f1 \u043a\u0444 1.85", P)[0]
        self.assertEqual(t["away"], "\u0411\u0430\u0440\u0441\u0435\u043b\u043e\u043d\u0430")
        self.assertEqual(t["market"], {"type": "1x2", "side": "home", "line": None, "period": None})
        self.assertEqual(t["odds"], 1.85); self.assertIn("event_time", t["missing"]); self.assertIn("stake", t["missing"])

    def test_russian_tm_and_fora(self):
        t = parse("\u0421\u043f\u0430\u0440\u0442\u0430\u043a \u2014 \u0426\u0421\u041a\u0410 19:00\n\u0422\u041c 2,5 \u043a\u044d\u0444 1,72", P)[0]
        self.assertEqual((t["market"]["side"], t["market"]["line"], t["odds"]), ("under", 2.5, 1.72))
        self.assertTrue(t["time_assumed"])
        t = parse("Inter - Milan\n\u04242(+1.5) @1.66", P)[0]
        self.assertEqual((t["market"]["type"], t["market"]["side"], t["market"]["line"]), ("handicap", "away", 1.5))

    def test_team_handicap_and_btts(self):
        t = parse("Liverpool vs Everton\nLiverpool -1.5 @2.10", P)[0]
        self.assertEqual((t["market"]["type"], t["market"]["side"], t["market"]["line"]), ("handicap", "home", -1.5))
        t = parse("Bayern - Dortmund\nBTTS yes @1.60", P)[0]
        self.assertEqual(t["market"]["type"], "btts"); self.assertEqual(t["market"]["side"], "yes")

    def test_no_bet_is_ignored(self):
        self.assertEqual(parse("Good morning! Big day tomorrow, stay tuned", P), [])
        self.assertEqual(parse("Results: Arsenal - Chelsea 2:1 \u2705 over 2.5", P), [])

    def test_unreadable_odds_from_image_stay_unknown(self):
        t = parse("Napoli vs Roma\nOver 2.5 @[?]", P)[0]
        self.assertIsNone(t["odds"]); self.assertIn("odds", t["missing"])

    def test_acca(self):
        t = parse("Express of the day\nArsenal - Chelsea\nW1 @1.50\nBarcelona - Sevilla\nOver 2.5 @1.70", P)
        self.assertEqual(len(t), 1); self.assertTrue(t[0]["is_acca"]); self.assertEqual(len(t[0]["legs"]), 2)
        self.assertEqual(t[0]["odds"], 2.55); self.assertTrue(t[0]["odds_computed"])

    def test_acca_total_market_odds_are_not_combined_odds(self):
        t, = parse("Express of the day\nArsenal - Chelsea\nW1 @1.50\nBarcelona - Sevilla\nTotal Over 2.5 @1.70", P)
        self.assertTrue(t["is_acca"])
        self.assertEqual([leg["odds"] for leg in t["legs"]], [1.50, 1.70])
        self.assertEqual(t["odds"], 2.55)
        self.assertTrue(t["odds_computed"])

    def test_acca_combined_odds_do_not_fill_missing_leg_odds(self):
        post = "Express of the day\nArsenal - Chelsea\nW1 @1.50\nBarcelona - Sevilla\nTotal Over 2.5"
        for summary in ("Total odds: 2.60", "Combined odds @2.60", "Total: @2.60", "Общий коэффициент: 2,60"):
            with self.subTest(summary=summary):
                t, = parse(f"{post}\n{summary}", P)
                self.assertTrue(t["is_acca"])
                self.assertEqual(t["odds"], 2.60)
                self.assertFalse(t["odds_computed"])
                self.assertEqual([leg["odds"] for leg in t["legs"]], [1.50, None])

    def test_acca_preserves_odds_in_header(self):
        t, = parse("Express @2.60\nArsenal - Chelsea\nW1 @1.50\nBarcelona - Sevilla\nTotal Over 2.5 @1.70", P)
        self.assertEqual(t["odds"], 2.60)
        self.assertFalse(t["odds_computed"])

    def test_two_singles_in_one_post(self):
        t = parse("Arsenal - Chelsea\nW1 @1.50\nBarcelona - Sevilla\nOver 2.5 @1.70", P)
        self.assertEqual(len(t), 2); self.assertFalse(t[0]["is_acca"])

    def test_first_half_market_is_flagged(self):
        t = parse("PSG - Lyon\n1st half over 0.5 @1.40", P)[0]
        self.assertEqual(t["market"]["period"], "Half 1")

    def test_totals_not_read_as_dates(self):
        t = parse("Ajax - PSV\nOver 2.5 @1.90", P)[0]
        self.assertIsNone(t["event_time"])

if __name__ == "__main__":
    unittest.main()
