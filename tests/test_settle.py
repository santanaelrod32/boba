import os, sys, unittest
from datetime import datetime, timezone
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from settle import settle_market, settle_leg, settle_acca
from stats import channel_stats, format_channel
from tipparse import parse

def m(t, side=None, line=None, period=None):
    return {"type": t, "side": side, "line": line, "period": period}

class SettleTests(unittest.TestCase):
    def test_1x2_dc_dnb_btts(self):
        self.assertEqual(settle_market(m("1x2", "home"), 2, 1)[0], "win")
        self.assertEqual(settle_market(m("1x2", "draw"), 2, 1)[0], "loss")
        self.assertEqual(settle_market(m("dc", "X2"), 1, 1)[0], "win")
        self.assertEqual(settle_market(m("dnb", "home"), 0, 0)[0], "push")
        self.assertEqual(settle_market(m("btts", "no"), 1, 0)[0], "win")

    def test_double_chance_code_outcomes(self):
        self.assertEqual(settle_market(m("dc", "1X"), 2, 1)[0], "win")
        self.assertEqual(settle_market(m("dc", "1X"), 1, 2)[0], "loss")
        self.assertEqual(settle_market(m("dc", "X2"), 2, 2)[0], "win")
        self.assertEqual(settle_market(m("dc", "2X"), 1, 2)[0], "win")
        self.assertEqual(settle_market(m("dc", "12"), 1, 1)[0], "loss")
        self.assertEqual(settle_market(m("dc", "12"), 2, 1)[0], "win")
        self.assertEqual(settle_market(m("dc", None), 1, 1)[0], "unknown")

    def test_draw_no_bet_final_scores_and_swapped_teams(self):
        self.assertEqual(settle_market(m("dnb", "away"), 1, 2)[0], "win")
        self.assertEqual(settle_market(m("dnb", "away"), 2, 1)[0], "loss")
        self.assertEqual(settle_market(m("dnb", None), 2, 1)[0], "unknown")
        leg = {"market": m("dc", "X2")}
        self.assertEqual(settle_leg(leg, "football", {"home_score": 2, "away_score": 2, "swapped": True})[0], "win")
        self.assertEqual(settle_leg(leg, "football", {"home_score": 2, "away_score": 0, "swapped": True})[0], "win")
        dnb_leg = {"market": m("dnb", "away")}
        self.assertEqual(settle_leg(dnb_leg, "football", {"home_score": 2, "away_score": 0, "swapped": True})[0], "win")

    def test_totals_including_quarter_lines(self):
        self.assertEqual(settle_market(m("total", "over", 2.5), 2, 1)[0], "win")
        self.assertEqual(settle_market(m("total", "under", 3.0), 2, 1)[0], "push")
        self.assertEqual(settle_market(m("total", "over", 2.25), 1, 1)[0], "half_loss")
        self.assertEqual(settle_market(m("total", "over", 2.75), 2, 1)[0], "half_win")

    def test_handicaps(self):
        self.assertEqual(settle_market(m("handicap", "home", -1.5), 2, 1)[0], "loss")
        self.assertEqual(settle_market(m("handicap", "away", 1.5), 2, 1)[0], "win")
        self.assertEqual(settle_market(m("handicap", "home", -0.75), 1, 0)[0], "half_win")
        self.assertEqual(settle_market(m("handicap", "home", -0.25), 0, 0)[0], "half_loss")

    def test_handball_handicap_uses_final_score_and_swaps_teams(self):
        leg = {"market": m("handicap", "home", 1.5)}
        result = {"home_score": 4, "away_score": 5}
        self.assertEqual(settle_leg(leg, "handball", result)[0], "win")
        self.assertEqual(settle_leg(leg, "handball", dict(result, swapped=True,
                                                            home_score=5, away_score=4))[0], "win")
        self.assertEqual(settle_leg({"market": m("handicap", "home", -1.5)}, "handball", result)[0], "loss")
        self.assertEqual(settle_leg(leg, "handball", {"home_score": None, "away_score": 5})[0], "pending")
        self.assertEqual(settle_leg({"market": m("handicap", "home", 1.5, "1st half")},
                                    "handball", result)[0], "unknown")

    def test_table_tennis_handicap_requires_match_set_scope(self):
        sets_market = dict(m("handicap", "home", 1.5, "Match sets"), unit="sets")
        leg = {"market": sets_market}
        result = {"home_score": 3, "away_score": 2}
        self.assertEqual(settle_leg(leg, "table tennis", result)[0], "win")
        away = {"market": dict(sets_market, side="away")}
        self.assertEqual(settle_leg(away, "table_tennis", dict(result, swapped=True))[0], "win")
        self.assertEqual(settle_leg(leg, "table_tennis", {"home_score": None, "away_score": 2})[0], "pending")
        self.assertEqual(settle_leg({"market": m("handicap", "home", 1.5)},
                                    "table_tennis", result)[0], "unknown")
        self.assertEqual(settle_leg({"market": dict(sets_market, unit="points")},
                                    "table_tennis", result)[0], "unknown")
        self.assertEqual(settle_leg({"market": dict(sets_market, period="1st set")},
                                    "table_tennis", result)[0], "unknown")

    def test_first_half_european_handicap_uses_selected_team_and_halftime(self):
        leg = {"market": m("handicap_eu", "home", -1, "1st half")}
        result = {"home_score": 3, "away_score": 0, "halftime_score": (1, 0)}
        self.assertEqual(settle_leg(leg, "football", result)[0], "loss")
        self.assertEqual(settle_leg(leg, "football", dict(result, halftime_score=(2, 0)))[0], "win")
        away = {"market": m("handicap_eu", "away", -1, "1st half")}
        self.assertEqual(settle_leg(away, "football", dict(result, halftime_score=(0, 1)))[0], "loss")
        self.assertEqual(settle_leg(away, "football", dict(result, halftime_score=(0, 2)))[0], "win")
        self.assertEqual(settle_leg(leg, "football", dict(result, halftime_score=(0, 2), swapped=True))[0], "win")
        for score in (None, (1, -1), (1, 0, 0)):
            self.assertEqual(settle_leg(leg, "football", dict(result, halftime_score=score))[0], "pending")
        for line, period in ((-1.5, "1st half"), (-1, None), (-1, "2nd half")):
            pick = {"market": m("handicap_eu", "home", line, period)}
            self.assertEqual(settle_leg(pick, "football", result)[0], "unknown")

    def test_split_asian_handicap_half_outcomes(self):
        market = m("handicap", "home", -2.25)
        market["split_lines"] = [-2.0, -2.5]
        self.assertEqual(settle_market(market, 3, 0)[0], "win")
        self.assertEqual(settle_market(market, 2, 0)[0], "half_loss")
        self.assertEqual(settle_market(market, 1, 0)[0], "loss")

        away = m("handicap", "away", 2.25)
        away["split_lines"] = [2.0, 2.5]
        self.assertEqual(settle_market(away, 2, 0)[0], "half_win")

        malformed = dict(market, split_lines=[-2.0, -3.0])
        self.assertEqual(settle_market(malformed, 3, 0)[0], "unknown")
        malformed = dict(market, line=-2.5, split_lines=[-2.25, -2.75])
        self.assertEqual(settle_market(malformed, 3, 0)[0], "unknown")

    def test_inplay_split_handicap_uses_bet_score_and_regulation_score(self):
        text = """SLIP: (1-0) Kandal United -2.0, -2.5 1.825
Asian Handicap In-Play
Kandal United v Chheu Tom FC"""
        leg, = parse(text, datetime(2026, 11, 18, 10, 0, tzinfo=timezone.utc))
        self.assertEqual(settle_leg(leg, "football", {"home_score": 3, "away_score": 0})[0], "half_loss")
        self.assertEqual(settle_leg(leg, "football", {"home_score": 0, "away_score": 3, "swapped": True})[0],
                         "half_loss")
        self.assertEqual(settle_leg(leg, "football", {
            "home_score": 4, "away_score": 0, "regulation_score": (3, 0), "extra_time": True,
        })[0], "half_loss")
        self.assertEqual(settle_leg(leg, "football", {"home_score": 4, "away_score": 0, "extra_time": True})[0],
                         "pending")

        missing_baseline = dict(leg, market=dict(leg["market"]))
        del missing_baseline["market"]["score"]
        self.assertEqual(settle_leg(missing_baseline, "football", {"home_score": 3, "away_score": 0})[0],
                         "unknown")
        self.assertEqual(settle_leg(leg, "football", {"home_score": 0, "away_score": 0})[0], "unknown")

    def test_no_next_goal_uses_confirmed_regulation_total(self):
        no_eighth = {"market": m("next_goal", "none", 8, "Next Goal")}
        self.assertEqual(settle_leg(no_eighth, "football", {
            "home_score": 0, "away_score": 7, "regulation_score": (0, 7), "extra_time": True,
        })[0], "win")
        self.assertEqual(settle_leg(no_eighth, "football", {
            "home_score": 4, "away_score": 5, "regulation_score": (4, 4), "extra_time": True,
        })[0], "loss")
        self.assertEqual(settle_leg(no_eighth, "football", {"home_score": 0, "away_score": 7})[0], "win")
        self.assertEqual(settle_leg(no_eighth, "football", {"home_score": 0, "away_score": 8,
                                                               "extra_time": True})[0], "pending")
        team_eighth = {"market": m("next_goal", "home", 8, "Next Goal")}
        self.assertEqual(settle_leg(team_eighth, "football", {"home_score": 4, "away_score": 4})[0], "unknown")
        self.assertEqual(settle_leg(team_eighth, "football", {"home_score": 3, "away_score": 4})[0], "loss")

    def test_football_totals_and_handicaps_ignore_extra_time_scores(self):
        total = {"market": m("total", "over", 2.5)}
        handicap = {"market": m("handicap", "home", -1.5)}
        result = {"home_score": 3, "away_score": 1, "regulation_score": (1, 1), "extra_time": True}
        self.assertEqual(settle_leg(total, "football", result)[0], "loss")
        self.assertEqual(settle_leg(handicap, "football", result)[0], "loss")
        missing_regulation = {"home_score": 3, "away_score": 1, "extra_time": True}
        self.assertEqual(settle_leg(total, "football", missing_regulation)[0], "pending")
        self.assertEqual(settle_leg(handicap, "football", missing_regulation)[0], "pending")

    def test_quarter_handicap_uses_only_selected_quarter_score(self):
        q2 = {"market": m("handicap", "home", -9.5, "Quarter 2")}
        result = {"home_score": 12, "away_score": 30,
                  "quarter_scores": {1: (20, 12), 2: (10, 0)}}
        self.assertEqual(settle_leg(q2, "basketball", result)[0], "win")
        ordinal = {"market": dict(q2["market"], period="2nd quarter")}
        self.assertEqual(settle_leg(ordinal, "basketball", result)[0], "win")
        self.assertEqual(settle_leg(q2, "basketball", dict(result, quarter_scores={2: (9, 0)}))[0], "loss")

        q3 = {"market": m("handicap", "home", -2.5, "Quarter 3")}
        self.assertEqual(settle_leg(q3, "basketball", dict(result, quarter_scores={3: (3, 0)}))[0], "win")
        self.assertEqual(settle_leg(q2, "basketball", dict(result, swapped=True,
                                                             quarter_scores={2: (0, 10)}))[0], "win")
        self.assertEqual(settle_leg(q2, "basketball", dict(result, quarter_scores={2: (0, 0)}))[0], "loss")
        self.assertEqual(settle_leg(q2, "basketball", dict(result, quarter_scores={1: (20, 12)}))[0], "pending")

    def test_unsupported_stays_unknown(self):
        self.assertEqual(settle_market(m("total", "over", 0.5, "1st half"), 1, 0)[0], "unknown")
        self.assertEqual(settle_market(m("team_total"), 1, 0)[0], "unknown")
        self.assertEqual(settle_market(m("handicap_eu", "home", -1), 1, 0)[0], "unknown")

    def test_leg_rules(self):
        leg = {"market": m("1x2", "home")}
        self.assertEqual(settle_leg(leg, "football", {"home_score": 1, "away_score": 2, "swapped": True})[0], "win")
        self.assertEqual(settle_leg(leg, "football", {"home_score": 2, "away_score": 1, "extra_time": True})[0], "unknown")
        self.assertEqual(settle_leg(leg, "basketball", {"home_score": 101, "away_score": 99, "extra_time": True})[0], "win")
        self.assertEqual(settle_leg(leg, "football", {"void": True})[0], "void")
        self.assertEqual(settle_leg(leg, "tennis", {"home_score": 2, "away_score": 0})[0], "unknown")

    def test_esports_map_and_round_handicaps_use_selected_map_score(self):
        first_map = {"market": m("handicap", "home", -2.5, "Map 1")}
        result = {"home_score": 2, "away_score": 0, "map_scores": {1: (13, 9)}}
        # The series margin is only two maps; the selected map's round margin is four.
        # The parser normally maps this to round_handicap; preserve the generic stored spelling too.
        first_map["market"]["type"] = "round_handicap"
        self.assertEqual(settle_leg(first_map, "esports", result)[0], "win")
        stored_map_handicap = {"market": m("map_handicap", "home", -2.5, "Map 1")}
        self.assertEqual(settle_leg(stored_map_handicap, "esports", result)[0], "win")

        map_winner = {"market": m("map_result", "away", 2, "Map 2")}
        self.assertEqual(settle_leg(map_winner, "esports", {
            "home_score": 1, "away_score": 1, "map_winners": {2: 2},
        })[0], "win")

        round_handicap = {"market": m("round_handicap", "away", 5.5, "Map 1")}
        round_result = {"home_score": 1, "away_score": 0, "map_scores": {1: (5, 1)}}
        self.assertEqual(settle_leg(round_handicap, "esports", round_result)[0], "win")

        swapped = {"market": m("round_handicap", "home", -2.5, "Map 1")}
        self.assertEqual(settle_leg(swapped, "esports", {
            "home_score": 0, "away_score": 1, "map_scores": {1: (9, 13)}, "swapped": True,
        })[0], "win")
        self.assertEqual(settle_leg(first_map, "esports", dict(result, map_scores={}))[0], "pending")
        self.assertEqual(settle_leg({"market": m("round_handicap", "home", -2.5)},
                                    "esports", result)[0], "unknown")

    def test_esports_series_map_handicap_and_total_maps_use_series_score(self):
        under = {"market": m("map_total", "under", 2.5, "Series maps")}
        self.assertEqual(settle_leg(under, "esports", {"home_score": 2, "away_score": 0})[0], "win")
        # Stored typed series totals may omit a period; plain totals and round totals remain unsupported.
        self.assertEqual(settle_leg({"market": m("map_total", "under", 2.5)},
                                    "esports", {"home_score": 2, "away_score": 0})[0], "win")
        self.assertEqual(settle_leg(under, "esports", {"home_score": 2, "away_score": 1})[0], "loss")
        self.assertEqual(settle_leg(under, "esports", {"home_score": 3, "away_score": 0})[0], "loss")
        self.assertEqual(settle_leg(under, "esports", {"home_score": None, "away_score": 0})[0], "pending")
        self.assertEqual(settle_leg({"market": m("total", "under", 2.5)},
                                    "esports", {"home_score": 2, "away_score": 0})[0], "unknown")
        self.assertEqual(settle_leg({"market": m("round_total", "under", 20.5, "Map 1")},
                                    "esports", {"home_score": 2, "away_score": 0,
                                                "map_scores": {1: (13, 9)}})[0], "unknown")

        series_handicap = {"market": m("map_handicap", "home", -1.5, "Series maps")}
        self.assertEqual(settle_leg(series_handicap, "esports", {"home_score": 2, "away_score": 0})[0], "win")

    def test_acca(self):
        self.assertEqual(settle_acca(["win", "win"], [1.5, 1.7])[0], "win")
        self.assertEqual(settle_acca(["win", "loss"], [1.5, 1.7])[0], "loss")
        self.assertEqual(settle_acca(["win", "void"], [1.5, 1.7])[0], "win")
        self.assertEqual(settle_acca(["void", "push"], [1.5, 1.7])[0], "push")
        self.assertEqual(settle_acca(["win", "unknown"], [1.5, 1.7])[0], "unknown")
        self.assertEqual(settle_acca(["half_loss", "win"], [1.9, 1.5])[0], "loss")
        self.assertEqual(settle_acca(["half_loss", "win"], [1.9, 2.5])[0], "win")

class StatsTests(unittest.TestCase):
    def test_win_rate_excludes_void_push_pending_unknown(self):
        rows = [{"channel_name": "A", "outcome": o} for o in
                ["win", "win", "win", "loss", "void", "push", "pending", "unknown", "half_win", "half_loss"]]
        s = channel_stats(rows, ["A", "B"])
        a = s["A"]
        self.assertEqual(a["total"], 10); self.assertEqual(a["wins"], 3.5); self.assertEqual(a["losses"], 1.5)
        self.assertEqual(a["win_rate"], 70.0)
        self.assertIsNone(s["B"]["win_rate"]); self.assertEqual(s["B"]["total"], 0)
        self.assertIn("70.0%", format_channel("A", a))

if __name__ == "__main__":
    unittest.main()
