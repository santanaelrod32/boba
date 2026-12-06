import logging, os, sys, time, unittest
from concurrent.futures import Future, TimeoutError
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sports


class SofaEsportsMapTests(unittest.TestCase):
    def setUp(self):
        raw = {"id": 91, "homeTeam": {"id": 11, "name": "Team Home"},
               "awayTeam": {"id": 22, "name": "Team Away"},
               "status": {"type": "finished"},
               "homeScore": {"current": 2, "display": 2},
               "awayScore": {"current": 0, "display": 0}}
        self.event, = sports._parse_sofa({"events": [raw]}, "esports")

    @staticmethod
    def game(timestamp, home_id, away_id, home_score, away_score, winner, status="finished"):
        return {"startTimestamp": timestamp, "homeTeam": {"id": home_id}, "awayTeam": {"id": away_id},
                "homeScore": home_score, "awayScore": away_score, "winnerCode": winner,
                "status": {"type": status}}

    def test_completed_map_scores_are_numbered_and_oriented_by_provider_team_ids(self):
        games = [self.game(200, 22, 11, 8, 13, 2), self.game(100, 11, 22, 13, 9, 1)]

        results = sports._parse_sofa_map_results(games, self.event)

        self.assertEqual(results["map_winners"], {1: 1, 2: 1})
        self.assertEqual(results["map_scores"], {1: (13, 9), 2: (13, 8)})
        self.assertEqual(sports._parse_sofa_map_winners(games, self.event), {1: 1, 2: 1})

    def test_incomplete_unplayed_and_team_conflicting_maps_are_rejected(self):
        first = self.game(100, 11, 22, 13, 9, 1)
        second = self.game(200, 22, 11, 8, 13, 2)

        self.assertEqual(sports._parse_sofa_map_results([first, dict(second, status={"type": "inprogress"})],
                                                        self.event), {})
        self.assertEqual(sports._parse_sofa_map_results([first, second, self.game(300, 11, 22, 0, 0, 0,
                                                                                   status="notstarted")],
                                                        self.event), {})
        conflicting = dict(second, homeTeam={"id": 33})
        self.assertEqual(sports._parse_sofa_map_results([first, conflicting], self.event), {})

    def test_scores_conflicting_with_winner_or_series_are_rejected(self):
        first = self.game(100, 11, 22, 9, 13, 1)
        second = self.game(200, 11, 22, 13, 8, 1)
        self.assertEqual(sports._parse_sofa_map_results([first, second], self.event), {})

        wrong_series = dict(self.event, home_score=1, away_score=1)
        self.assertEqual(sports._parse_sofa_map_results([second, self.game(300, 11, 22, 13, 7, 1)],
                                                        wrong_series), {})

    def test_winner_results_survive_missing_round_scores_without_shifting_maps(self):
        games = [self.game(100, 11, 22, None, None, 1), self.game(200, 11, 22, 13, 8, 1)]

        results = sports._parse_sofa_map_results(games, self.event)

        self.assertEqual(results["map_winners"], {1: 1, 2: 1})
        self.assertEqual(results["map_scores"], {2: (13, 8)})

    def test_winner_only_feed_does_not_claim_unverified_round_scores(self):
        games = [
            {"startTimestamp": timestamp, "status": {"type": "finished"}, "winnerCode": 1,
             "homeScore": 13, "awayScore": 9}
            for timestamp in (100, 200)
        ]
        self.assertEqual(sports._parse_sofa_map_results(games, self.event), {"map_winners": {1: 1, 2: 1}})

    def test_esports_event_adapter_uses_consistent_series_map_counts(self):
        self.assertEqual((self.event["home_score"], self.event["away_score"]), (2, 0))
        self.assertEqual((self.event["home_team_id"], self.event["away_team_id"]), (11, 22))

        raw = {"id": 92, "homeTeam": {"id": 11, "name": "Team Home"},
               "awayTeam": {"id": 22, "name": "Team Away"}, "status": {"type": "finished"},
               "homeScore": {"current": 2, "display": 3}, "awayScore": {"current": 0, "display": 0}}
        conflicted, = sports._parse_sofa({"events": [raw]}, "esports")
        self.assertIsNone(conflicted["home_score"])


class SofaEsportsPageTests(unittest.TestCase):
    def setUp(self):
        self.clock = 100.0
        self.start = int(datetime(2026, 11, 18, 20, 45).timestamp())
        self.enterContext(patch.object(sports.time, "monotonic", side_effect=lambda: self.clock))
        self.enterContext(patch.object(sports, "_sofa_cache", {}))

    def open_match(self, home, away, header, *, score=(0, 0), category="counter-strike", games=None,
                   map_number=None, map_score_number=None, status="finished"):
        href = f"/esports/match/{home.lower()}-{away.lower()}/teams#id:91"
        url = sports.SOFA_HOME.rstrip("/") + href
        page = Mock(url=sports.SOFA_HOME)
        link = page.locator.return_value.first
        link.click.side_effect = lambda **_: setattr(page, "url", url)
        page.locator.return_value.first.count.return_value = 1
        page.locator.return_value.first.inner_text.side_effect = lambda **_: header(self.clock)
        page.wait_for_timeout.side_effect = lambda ms: setattr(self, "clock", self.clock + ms / 1000)
        data = {"id": 91, "startTimestamp": self.start, "status": {"type": status},
                "homeTeam": {"id": 11, "name": home}, "awayTeam": {"id": 22, "name": away},
                "homeScore": {"current": score[0]}, "awayScore": {"current": score[1]},
                "tournament": {"category": {"slug": category}}}

        def response(endpoint, *, timeout):
            self.assertGreater(timeout, 0)
            if endpoint.endswith("/esports-games"):
                payload = games(self.clock)
                if payload == 403:
                    return Mock(ok=False, status=403)
                return Mock(ok=True, **{"json.return_value": {"games": payload}})
            self.assertTrue(endpoint.endswith("/event/91"))
            return Mock(ok=True, **{"json.return_value": {"event": data}})

        page.request.get.side_effect = response
        events = sports._open_sofa_result(page, page, ("match", href, url, "esports"), self.clock + 30,
                                          show_browser=False, map_number=map_number,
                                          map_score_number=map_score_number)
        self.assertEqual(page.remove_listener.call_count, 3)
        return events

    def test_cs2_waits_for_split_series_header_and_delayed_map_scores(self):
        game = SofaEsportsMapTests.game
        header = "MOUZ\n0\n-\n2\nFull time\nEternal Fire\n18 Nov 2026 • 20:45"
        with self.assertLogs("tips", "INFO") as logs:
            result, = self.open_match("Eternal Fire", "MOUZ", lambda clock: header if clock >= 102 else "Loading",
                                      games=lambda clock: [game(1, 11, 22, 13, 9, 1), game(2, 22, 11, 8, 13, 2)]
                                      if clock >= 103 else [], map_score_number=2)
        self.assertEqual((result["status"], result["home_score"], result["away_score"]), ("Finished", 2, 0))
        self.assertEqual(result["map_scores"], {1: (13, 9), 2: (13, 8)})
        output = "\n".join(logs.output)
        self.assertIn("[Debug] Opened match page:", output)
        self.assertIn("Raw match header: 'Loading'", output)
        self.assertIn("Read esports score: 2:0", output)
        self.assertNotIn("Timeout waiting for score element", output)

    def test_forbidden_maps_endpoint_falls_back_to_visible_numbered_map_cards(self):
        from settle import settle_leg

        page_text = ("Prestige\n0 - 2\nFinished\nHAVU Gaming\n"
                     "Map 1 - Mirage\nPrestige\n7\n-\n13\nHAVU Gaming\n"
                     "Map 2\nWinner: HAVU Gaming")
        with self.assertLogs("tips", "INFO") as logs:
            event, = self.open_match("Prestige", "HAVU Gaming", lambda _: page_text, games=lambda _: 403,
                                     map_number=2, map_score_number=1)
        self.assertEqual((event["home_score"], event["away_score"]), (0, 2))
        self.assertEqual(event["map_winners"], {1: 2, 2: 2})
        self.assertEqual(event["map_scores"], {1: (7, 13)})
        market = {"type": "map_result", "side": "away", "line": 2}
        self.assertEqual(settle_leg({"market": market}, "esports", event)[0], "win")
        market = {"type": "round_handicap", "side": "away", "line": -6.5, "period": "Map 1"}
        self.assertEqual(settle_leg({"market": market}, "esports", event)[0], "loss")
        output = "\n".join(logs.output)
        self.assertLess(output.index("HTTP 403"), output.index("Raw HTML map results"))

    def test_api_map_winner_is_preserved_when_html_fills_empty_scores(self):
        game = SofaEsportsMapTests.game
        games = lambda _: [game(1, 11, 22, {}, {}, 2), game(2, 11, 22, {}, {}, 2)]
        page_text = "Game 2\nRed John\t19\nHokori\t27\nWinner: Red John"
        with self.assertLogs("tips", "INFO"):
            event, = self.open_match("Hokori", "Red John", lambda _: page_text, score=(0, 2),
                                     category="dota-2", games=games, map_score_number=2)
        self.assertEqual(event["map_winners"], {1: 2, 2: 2})
        self.assertEqual(event["map_scores"], {2: (27, 19)})

    def test_series_header_does_not_prove_map_results(self):
        with self.assertLogs("tips", "INFO"):
            event, = self.open_match("Prestige", "HAVU Gaming", lambda _: "Prestige\n0 - 2\nFinished\nHAVU Gaming",
                                     score=(0, 2), games=lambda _: 403, map_number=2)
        self.assertEqual(event.get("map_winners", {}), {})
        self.assertEqual(event.get("map_scores", {}), {})
        self.assertEqual(sports._visible_esports_maps("Map 1\nMap 2\nWinner: HAVU Gaming", event), {})

    def test_complete_api_scores_do_not_read_the_html(self):
        game = SofaEsportsMapTests.game
        with self.assertLogs("tips", "INFO"):
            event, = self.open_match("Prestige", "HAVU Gaming", lambda _: self.fail("read HTML with complete API"),
                                     score=(0, 2), games=lambda _: [game(1, 11, 22, 8, 13, 2), game(2, 11, 22, 7, 13, 2)],
                                     map_score_number=1)
        self.assertEqual(event["map_scores"], {1: (8, 13), 2: (7, 13)})

    def test_dota_map_and_series_picks_settle_on_first_check(self):
        from app import App

        game = SofaEsportsMapTests.game
        now = self.start + 3600
        app = App({}, logging.getLogger("tips"), None, Path(self.enterContext(TemporaryDirectory())) / "tips.db")
        self.addCleanup(app.store.close)
        data = {"home": "Hokori", "away": "Red John", "sport": "esports", "event_time": self.start}
        map_tip, _ = app.tips.upsert(1, 2, 0, "Dota", dict(data, market={"type": "map_result", "side": "away", "line": 2}),
                                     "", "", self.start, now)
        series_tip, _ = app.tips.upsert(1, 3, 0, "Dota", dict(data, market={"type": "1x2", "side": "home"}),
                                        "", "", self.start, now)
        self.assertEqual(app.tips.get(map_tip)["outcome"], "pending")
        self.assertEqual(app.tips.get(series_tip)["outcome"], "pending")

        # The header is final before the API status, and the second map's winner has fewer kills.
        def search(*args, map_number=None, **kwargs):
            return self.open_match("Hokori", "Red John", lambda _: "Hokori\n0:2\nFinished\nRed John",
                                   score=(0, 1), category="dota-2", status="inprogress",
                                   games=lambda _: [game(1, 11, 22, 24, 30, 2), game(2, 22, 11, 19, 27, 1)],
                                   map_number=map_number)

        with patch.object(sports, "_search_sofa", side_effect=search), self.assertLogs("tips", "INFO") as logs:
            self.assertCountEqual(app.tick(now), [(map_tip, "win"), (series_tip, "loss")])
        for tip, outcome in ((map_tip, "win"), (series_tip, "loss")):
            row = app.tips.get(tip)
            self.assertEqual((row["event_status"], row["outcome"]), ("Finished", outcome))
        self.assertIn("map scores={1: (24, 30), 2: (27, 19)}", "\n".join(logs.output))

    def test_missing_score_times_out_with_observed_header_and_remains_unconfirmed(self):
        with self.assertLogs("tips", "INFO") as logs:
            result, = self.open_match("Prestige", "HAVU Gaming", lambda _: "Prestige\nLoading\nHAVU Gaming")
        self.assertAlmostEqual(self.clock, 110.0, places=2)
        self.assertFalse(sports._has_esports_series_score(result))
        output = "\n".join(logs.output)
        self.assertIn("Timeout waiting for score element: expected finished series header", output)
        self.assertIn("Prestige\\nLoading\\nHAVU Gaming", output)

    def test_visible_header_without_provider_kickoff_requires_unambiguous_date(self):
        header = "KAMUI\n2:0\nFinished\nYoung TigeRES"
        self.assertIsNone(sports._finished_esports_card(header, "91", None))
        self.assertIsNone(sports._finished_esports_card(header + "\n11/12/2026 8:45 PM", "91", None))
        result = sports._finished_esports_card(header + "\nNov 18, 2026 • 8:45 PM", "91", date(2026, 11, 18))
        self.assertEqual(result["start"], self.start)

class SportsLookupTests(unittest.TestCase):
    def test_finished_football_retains_distinct_halftime_and_regulation_scores(self):
        event = {"id": 42, "homeTeam": {"name": "Arsenal"}, "awayTeam": {"name": "Chelsea"},
                 "status": {"type": "finished", "description": "After penalties"},
                 "homeScore": {"current": 3, "display": 7, "period1": 1, "normaltime": 2, "penalties": 4},
                 "awayScore": {"current": 3, "display": 6, "period1": 0, "normaltime": 2, "penalties": 3}}

        def parse():
            result, = sports._parse_sofa({"events": [event]}, "football")
            return result

        result = parse()
        self.assertEqual(result["halftime_score"], (1, 0))
        self.assertEqual(result["regulation_score"], (2, 2))
        self.assertEqual((result["home_score"], result["away_score"]), (7, 6))
        del event["homeScore"]["normaltime"], event["awayScore"]["normaltime"]
        self.assertEqual(parse()["regulation_score"], (None, None))
        event.update(status={"type": "finished", "description": "Ended"},
                     homeScore={"current": 2, "period1": 1}, awayScore={"display": 1, "period1": 0})
        self.assertEqual(parse()["regulation_score"], (2, 1))
        event["status"] = {"type": "inprogress", "description": "1st half"}
        self.assertNotIn("regulation_score", parse())

    def test_finished_football_penalties_keep_regulation_from_periods_not_final_score(self):
        event = {"id": 43, "homeTeam": {"name": "Tesla FC U20"}, "awayTeam": {"name": "Tapajos U20"},
                 "status": {"type": "finished", "description": "After penalties"},
                 "homeScore": {"current": 1, "display": 4, "period1": 1, "period2": 0, "penalties": 3},
                 "awayScore": {"current": 1, "display": 2, "period1": 0, "period2": 1, "penalties": 1}}

        result, = sports._parse_sofa({"events": [event]}, "football")

        self.assertTrue(result["extra_time"])
        self.assertEqual(result["regulation_score"], (1, 1))
        self.assertEqual((result["home_score"], result["away_score"]), (4, 2))

    def test_finished_basketball_keeps_all_quarter_positions_and_zero_scores(self):
        event = {"id": 44, "homeTeam": {"name": "Team A"}, "awayTeam": {"name": "Team B"},
                 "status": {"type": "finished"},
                 "homeScore": {"period1": 0, "period2": 10, "period4": 3},
                 "awayScore": {"period1": 0, "period2": 8, "period4": 4}}

        result, = sports._parse_sofa({"events": [event]}, "basketball")

        self.assertEqual(result["quarter_scores"], {1: (0, 0), 2: (10, 8), 3: (None, None), 4: (3, 4)})
        event["status"] = {"type": "inprogress"}
        live, = sports._parse_sofa({"events": [event]}, "basketball")
        self.assertNotIn("quarter_scores", live)

    def test_lookup_delegates_to_sofascore(self):
        aliases = {"arsenal": "Arsenal FC"}
        result = {"status": "Upcoming", "source": "SofaScore"}
        with patch.object(sports, "lookup_sofascore", return_value=result) as lookup:
            self.assertIs(sports.lookup("football", "Arsenal", "Chelsea", 1795032000, 1795032123, aliases), result)
        lookup.assert_called_once_with("football", "Arsenal", "Chelsea", 1795032000, 1795032123, aliases)

    def test_missing_teams_do_not_search(self):
        with patch.object(sports, "_search_sofa") as search:
            result = sports.lookup("football", None, None)
        self.assertEqual(result["status"], "Unknown")
        search.assert_not_called()


class SofaScoreTests(unittest.TestCase):
    day = datetime(2026, 11, 28, 15, tzinfo=timezone.utc)
    today = date(2026, 11, 29)
    captcha = "https://www.sofascore.com/captcha.html?redirectUrl=%2Fhandball"

    def setUp(self):
        self.original_search = sports._search_sofa
        self.cache = self.enterContext(patch.object(sports, "_sofa_cache", {}))
        self.search = self.enterContext(patch.object(sports, "_search_sofa", return_value=[]))

    def test_map_score_lookup_skips_cache_without_scores_and_requests_map_payload(self):
        now = int(self.day.timestamp())
        event = {"home": "Prestige", "away": "HAVU Gaming", "event_id": 91, "start": now,
                 "sport": "esports", "women": False, "status": "Finished", "home_score": 2,
                 "away_score": 0, "home_team_id": 11, "away_team_id": 22,
                 "map_winners": {1: 1}, "map_scores": {1: (13, 9)}}
        pair = tuple(sorted((sports._sofa_name("Prestige", sport="esports"),
                             sports._sofa_name("HAVU Gaming", sport="esports"))))
        self.cache[("esports", pair)] = (time.monotonic() + 60, dict(event, map_scores={}))
        self.search.return_value = [event]

        result = sports.lookup_sofascore("esports", "Prestige", "HAVU Gaming", now=now, map_score_number=1)

        self.assertEqual(result["map_scores"], {1: (13, 9)})
        self.assertEqual(self.search.call_args.kwargs["map_score_number"], 1)

    def search_in_browser(self, *args, **kwargs):
        return sports._search_sofa_page(*args, time.monotonic() + 60, **kwargs)

    def _mocked_search_and_lookup(self, sport, home, away, provider_home, provider_away, expected_query, rows=None,
                                  lookup_sport=None):
        now = int(self.day.timestamp())
        event = {"home": provider_home, "away": provider_away, "event_id": 42, "start": now,
                 "sport": sport, "women": False, "status": "Live", "home_score": 0, "away_score": 0}
        result = (f"{provider_home} vs {provider_away} Today",
                  f"/{sport}/match/provider-home-provider-away/event#id:42", ())
        links = rows or [result]
        page, box = Mock(url=sports.SOFA_HOME), Mock()
        queries = []

        def fill(_page, query, **_kwargs):
            queries.append(query)
            return box, []

        with (patch.object(sports, "_ensure_page", return_value=page),
              patch.object(sports, "_pw", {"show_browser": False}),
              patch.object(sports, "fill_sofa_search", side_effect=fill),
              patch.object(sports, "wait_for_sofa_results", return_value=(Mock(), links)),
              patch.object(sports, "_open_sofa_result", return_value=[event])):
            found = self.search_in_browser(sport, home, away, None, self.today, 42)

        self.assertEqual(queries, [expected_query])
        self.assertEqual(found, [event])
        self.search.return_value = [event]
        looked_up = sports.lookup_sofascore(lookup_sport, home, away, now=now)
        self.assertEqual(self.search.call_args.args[0], lookup_sport or sport)
        self.assertTrue(looked_up["fixture_verified"])
        self.assertEqual((looked_up["home"], looked_up["away"]), (provider_home, provider_away))
        return result

    def test_esports_lookup_ignores_gaming_suffix_in_query_and_fixture(self):
        self._mocked_search_and_lookup("esports", "Prestige", "HAVU Gaming", "Prestige", "HAVU",
                                       "Prestige HAVU", lookup_sport="esports")

    def test_cb_queluz_alias_uses_canonical_basketball_query_in_either_orientation(self):
        for provider_home, provider_away in (("AD Galomar", "Clube Basket Queluz"),
                                               ("Clube Basket Queluz", "AD Galomar")):
            with self.subTest(provider_home=provider_home):
                self.cache.clear()
                self._mocked_search_and_lookup(
                    "basketball", "AD Galomar", "CB Queluz", provider_home, provider_away,
                    "AD Galomar Clube Basket Queluz", lookup_sport="basketball")

    def test_ad_galomar_cb_queluz_infers_basketball_for_reversed_event(self):
        now = int(self.day.timestamp())
        self.assertEqual(sports._known_fixture_sport("AD Galomar", "CB Queluz", None), "basketball")
        self.search.return_value = sports._parse_sofa({"events": [{
            "id": 46, "startTimestamp": now, "status": {"type": "inprogress"},
            "homeTeam": {"name": "Clube Basket Queluz"}, "awayTeam": {"name": "AD Galomar"},
            "homeScore": {"display": 2}, "awayScore": {"display": 2},
        }]}, "basketball")

        result = sports.lookup_sofascore(None, "AD Galomar", "CB Queluz", now=now)

        self.assertEqual(self.search.call_args.args[0], "basketball")
        self.assertTrue(result["fixture_verified"])
        self.assertTrue(result["swapped"])

    def test_pcific_esports_alias_uses_provider_name_in_either_orientation(self):
        for provider_home, provider_away in (("WRAITH PCIFIC", "Revise"), ("Revise", "WRAITH PCIFIC")):
            with self.subTest(provider_home=provider_home):
                self.cache.clear()
                self._mocked_search_and_lookup(
                    "esports", "PCIFIC Esports", "Revise", provider_home, provider_away,
                    "WRAITH PCIFIC Revise", lookup_sport="esports")

    def test_esports_lookup_ignores_team_prefix_in_query_and_fixture(self):
        self._mocked_search_and_lookup("esports", "Leo Team", "Team Spirit Academy", "Leo Team",
                                       "Spirit Academy", "Leo Team Spirit", lookup_sport="esports")
        academy = ("Spirit Academy - Leo Team Today", "/esports/match/spirit-academy-leo-team/pair#id:43", ())
        self.assertEqual(sports._exact_search_link([academy], "esports", "Leo Team", "Team Spirit Academy",
                                                    None, self.today)[:2], academy[:2])
        self.assertEqual(sports._exact_search_link([academy], "esports", "Leo Team", "Team Spirit Acade...",
                                                    None, self.today)[:2], academy[:2])
        main_team = ("Leo Team - Spirit Today", "/esports/match/leo-team-spirit/main", ())
        self.assertIsNone(sports._exact_search_link([main_team], "esports", "Leo Team",
                                                    "Team Spirit Academy", None, self.today))

    def test_esports_team_v_alias_requires_both_teams_date_and_event_identity(self):
        self.assertEqual(sports._sofa_query_name("Team V", sport="esports"), "V")
        self.assertEqual(sports._sofa_name("Team V", sport="esports"), "v")
        row = ("Team Allied - V Today", "/esports/match/team-allied-v/pair#id:42", ())
        selected = sports._exact_search_link([row], "esports", "Team Allied", "Team V", None, self.today,
                                             event_id=42)
        self.assertEqual(selected[:2], row[:2])
        wrong_opponent = ("Team Allied - Vega Today", "/esports/match/team-allied-vega/pair#id:43", ())
        stale_date = ("Team Allied - V 11/20", "/esports/match/team-allied-v/pair#id:44", ())
        wrong_event = ("Team Allied - V Today", "/esports/match/team-allied-v/pair#id:43", ())
        for rejected in (wrong_opponent, stale_date, wrong_event):
            with self.subTest(row=rejected):
                self.assertIsNone(sports._exact_search_link([rejected], "esports", "Team Allied", "Team V",
                                                            None, self.today, event_id=42))
        self.assertEqual(sports._exact_search_link([wrong_event, row], "esports", "Team Allied", "Team V",
                                                   None, self.today, event_id=42)[:2], row[:2])

    def test_esports_oldblood_search_uses_spaced_name(self):
        self.assertEqual(sports._sofa_name("oldblood", sport="esports"), "old blood")
        row = ("Troll Division - old blood Today", "/esports/match/troll-division-old-blood/pair#id:42", ())
        page, box, scope = Mock(url=sports.SOFA_HOME), Mock(), Mock()
        queries = []
        event = {"event_id": 42}

        def fill(_page, query, **_kwargs):
            queries.append(query)
            return box, []

        def results(*_args, **_kwargs):
            return scope, [row] if queries[-1] == "Troll Division Old Blood" else []

        with (patch.object(sports, "_ensure_page", return_value=page),
              patch.object(sports, "_pw", {"show_browser": False}),
              patch.object(sports, "fill_sofa_search", side_effect=fill),
              patch.object(sports, "wait_for_sofa_results", side_effect=results),
              patch.object(sports, "_open_sofa_result", return_value=[event])):
            found = self.search_in_browser("esports", "Troll Division", "oldblood", None, self.today, 42)

        self.assertEqual(queries, ["Troll Division Old Blood"])
        self.assertEqual(found, [event])

    def test_browser_is_headless_by_default_and_visible_context_is_unconstrained(self):
        playwright = Mock()
        playwright.chromium.executable_path = "chromium"
        with (patch.object(sports.Path, "is_file", return_value=True), patch.object(sports.Path, "mkdir"),
              patch.object(sports, "_visible_profile", return_value=Path("dedicated")) as visible_profile):
            sports.launch_context(playwright)
            self.assertTrue(playwright.chromium.launch_persistent_context.call_args.kwargs["headless"])
            visible_profile.assert_not_called()
            sports.launch_context(playwright, headless=False, profile_path="dedicated")
            visible_profile.assert_called_once_with("dedicated")
            self.assertEqual(playwright.chromium.launch_persistent_context.call_args.args, ("dedicated",))
            options = playwright.chromium.launch_persistent_context.call_args.kwargs
            self.assertFalse(options["headless"])
            self.assertTrue(options["no_viewport"])
            self.assertEqual(options["args"], [
                "--start-maximized", "--window-position=100,100", "--disable-backgrounding-occluded-windows"])

    def test_visible_profile_reuses_its_own_directory(self):
        with TemporaryDirectory() as temp, patch.object(sports, "ROOT", Path(temp)):
            profile = sports._visible_profile(None)
            self.assertEqual(profile, Path(temp).resolve() / "chrome_profile")
            (profile / "Local State").touch()
            self.assertEqual(sports._visible_profile("./chrome_profile"), profile)

    def test_visible_profile_rejects_preexisting_chrome_directory(self):
        with TemporaryDirectory() as temp:
            existing = Path(temp) / "Local State"
            existing.write_text("profile data", encoding="utf-8")
            with self.assertRaisesRegex(sports.SofaBrowserError, "Do not use your everyday Chrome profile"):
                sports._visible_profile(temp)
            self.assertEqual(list(Path(temp).iterdir()), [existing])

    def test_headless_challenge_logs_instructions_and_returns_unresolved_without_waiting(self):
        page = Mock(url=self.captcha)
        page.goto.return_value.status = 200
        with (patch.object(sports, "_ensure_page", return_value=page),
              patch.object(self.search, "side_effect", self.search_in_browser),
              patch.object(sports, "_pw", {"show_browser": False}), self.assertLogs("tips", "WARNING") as logs):
            result = sports.lookup_sofascore("handball", "South Korea", "Kazakhstan", int(self.day.timestamp()))
        self.assertEqual(result["status"], "unresolved")
        self.assertIn("Set show_browser = true", result["detail"])
        self.assertIn("Cloudflare blocked", logs.output[0])
        page.wait_for_url.assert_not_called()
        page.goto.assert_not_called()
        page.keyboard.type.assert_not_called()

    def test_visible_challenge_waits_for_manual_verification_then_types_in_search_bar(self):
        page = Mock(url=self.captcha)
        page.goto.return_value.status = 200

        def user_completes_verification(matches, *, wait_until, timeout):
            self.assertFalse(matches(self.captcha))
            self.assertFalse(matches("https://example.com/"))
            self.assertTrue(matches(sports.SOFA_HOME))
            self.assertEqual(wait_until, "domcontentloaded")
            self.assertGreater(timeout, 0)
            self.assertLessEqual(timeout, sports.SOFA_VERIFICATION_TIMEOUT_MS)
            page.url = sports.SOFA_HOME

        page.wait_for_url.side_effect = user_completes_verification
        page.locator.return_value.first.count.return_value = 0
        trace = Mock()
        with patch.object(sports, "_visible_sofa_links", return_value=[]), self.assertLogs("tips", "WARNING"):
            box, before = sports.fill_sofa_search(page, "South Korea Kazakhstan", show_browser=True,
                                                  deadline=time.monotonic() + 60, trace=trace)
        self.assertEqual(before, set())
        page.wait_for_url.assert_called_once()
        page.goto.assert_not_called()
        page.locator.assert_called_once_with(sports.SOFA_FOCUSED_INPUT)
        page.keyboard.press.assert_called_once_with("Control+k")
        box.wait_for.assert_called_once()
        trace.assert_any_call("Opened SofaScore search with Ctrl+K.")
        page.keyboard.type.assert_called_once_with("South Korea Kazakhstan", delay=100)

    def test_search_overlay_falls_back_to_visible_trigger(self):
        from playwright.sync_api import TimeoutError as BrowserTimeout

        for fallback in ("search icon", '"Search Sofascore" label'):
            with self.subTest(fallback=fallback):
                page = Mock(url=sports.SOFA_HOME)
                box = page.locator.return_value.first
                box.count.return_value = 0
                box.wait_for.side_effect = [BrowserTimeout("shortcut did not focus an input"), None]
                icon = page.get_by_role.return_value.and_.return_value.first
                label = page.get_by_text.return_value.and_.return_value.first
                if fallback != "search icon":
                    icon.click.side_effect = BrowserTimeout("no visible icon")
                trace = Mock()
                with patch.object(sports, "_visible_sofa_links", return_value=[]):
                    sports.fill_sofa_search(page, "South Korea Kazakhstan", deadline=time.monotonic() + 15, trace=trace)
                page.keyboard.press.assert_called_once_with("Control+k")
                icon.click.assert_called_once()
                if fallback == "search icon":
                    label.click.assert_not_called()
                else:
                    label.click.assert_called_once()
                trace.assert_any_call(f"Opened SofaScore search with the {fallback}.")
                page.keyboard.type.assert_called_once_with("South Korea Kazakhstan", delay=100)
                page.goto.assert_not_called()

    def test_visible_challenge_timeout_is_unresolved(self):
        from playwright.sync_api import TimeoutError as BrowserTimeout

        page = Mock(url=self.captcha)
        page.goto.return_value.status = 200
        page.wait_for_url.side_effect = BrowserTimeout("manual verification timed out")
        with (patch.object(sports, "_ensure_page", return_value=page),
              patch.object(self.search, "side_effect", self.search_in_browser),
              patch.object(sports, "_pw", {"show_browser": True}), self.assertLogs("tips", "WARNING")):
            result = sports.lookup_sofascore("handball", "South Korea", "Kazakhstan", int(self.day.timestamp()))
        self.assertEqual((result["status"], result["detail"]),
                         ("unresolved", "Manual SofaScore verification did not complete in time."))
        page.keyboard.type.assert_not_called()
        page.goto.assert_not_called()

    def test_dropdown_selects_closest_two_team_match_of_the_requested_sport(self):
        label = "South Korea vs Kazakhstan"
        path = "/handball/match/south-korea-kazakhstan"
        exact = (f"{label}\nNov 28, 2026", f"{path}/closest", ())
        results = [
            ("South Korea vs Sweden", "/handball/match/south-korea-sweden/one", ("2026-11-29",)),
            ("South Korea U20 vs Kazakhstan", "/handball/match/south-korea-u20-kazakhstan/two", ("2026-11-29",)),
            (label, "/basketball/match/south-korea-kazakhstan/other-sport", ("2026-11-29",)),
            (label, f"{path}/old", ("2024-11-29",)),
            (label, f"{path}/too-early", ("2026-11-26",)),
            (f"{label}\n27.11.2026", f"{path}/earliest", ()),
            (label, f"{path}/unknown", ()),
            (label, f"{path}/future", ("2026-12-02",)),
            (f"{label}\nTomorrow", f"{path}/tomorrow", ()),
            exact,
        ]
        def select(links):
            return sports._exact_search_link(links, "handball", "South Korea (W)", "Kazakhstan (W)", None, self.today)
        self.assertEqual(select(results)[:2], results[8][:2])
        self.assertEqual(select(results[:6])[1], f"{path}/earliest")
        self.assertEqual(select(results[6:-1])[1], f"{path}/tomorrow")
        self.assertEqual(select(results[6:8])[1], f"{path}/unknown")
        self.assertIsNone(select(results[7:8]))

    def test_reserve_fixture_with_yesterday_label_and_unqualified_opponent(self):
        today = date(2026, 12, 1)
        start = int(datetime(2026, 11, 30, 12).timestamp())
        now = int(datetime(2026, 12, 1, 12).timestamp())
        home, away = "Sportivo San Lorenzo Reserves", "Sportivo Ameliano"
        provider_home, provider_away = "Sportivo San Lorenzo Reserve", "Sportivo Ameliano Reserve"
        row = (f"{provider_home} - {provider_away} (1:2) 11/30",
               "/football/match/sportivo-san-lorenzo-reserve-sportivo-ameliano-reserve/pair#id:56", ())
        self.assertEqual(sports._sofa_result_day(row[0], (), today), date(2026, 11, 30))
        self.assertEqual(sports._exact_search_link([row], "football", home, away, None, today)[:2], row[:2])
        self.search.return_value = sports._parse_sofa({"events": [{
            "id": 56, "startTimestamp": start, "status": {"type": "finished"},
            "homeTeam": {"name": provider_home}, "awayTeam": {"name": provider_away},
            "homeScore": {"display": 1}, "awayScore": {"display": 2},
        }]}, "football")
        result = sports.lookup_sofascore("football", home, away, now=now)
        self.assertTrue(result["fixture_verified"])
        self.assertEqual((result["status"], result["home_score"], result["away_score"]), ("Finished", 1, 2))
        self.assertEqual(sports.lookup_sofascore("football", "Sportivo San Lorenzo", away, now=now)["status"],
                         "unresolved")

    def test_squad_suffixes_normalize_without_matching_a_different_age_group(self):
        rank = sports._sofa_team_rank
        for suffix in ("reserve", "b", "ii"):
            with self.subTest(suffix=suffix):
                self.assertEqual(rank("san lorenzo reserves", f"san lorenzo {suffix}"), sports._SOFA_EXACT_TEAM)
        self.assertEqual(rank("ameliano u21", "ameliano u 21"), sports._SOFA_EXACT_TEAM)
        self.assertEqual(rank("ameliano u21", "ameliano u23"), 0)
        self.assertEqual(rank("ameliano reserve", "ameliano"), 0)

    def test_dropdown_dates_handle_scores_relative_labels_and_year_rollover(self):
        today = date(2026, 1, 1)
        for label, expected in (
            ("Club One - Club Two (2-2) 12/31", date(2025, 12, 31)),
            ("Club One - Club Two (2-2) Yesterday", date(2025, 12, 31)),
            ("Club One - Club Two (2-2) Today", today),
            ("Club One - Club Two (2-2) LIVE", today),
        ):
            with self.subTest(label=label):
                self.assertEqual(sports._sofa_result_day(label, (), today), expected)

    def test_dropdown_prefers_closest_current_time_and_keeps_first_ties(self):
        today = date(2026, 11, 29)
        now = int(datetime(2026, 11, 29, 12, tzinfo=timezone.utc).timestamp())
        path = "/football/match/team-one-team-two"

        def row(day, time, name):
            return ("Team One - Team Two", f"{path}/{name}", (f"{day}T{time}:00Z",))

        def select(*rows, **kwargs):
            return sports._exact_search_link(rows, "football", "Team One", "Team Two", None,
                                             today, now=now, **kwargs)

        yesterday_late = row("2026-11-28", "23:30", "yesterday")
        today_late = row("2026-11-29", "18:00", "today")
        self.assertEqual(select(yesterday_late, today_late)[:2], today_late[:2])

        earlier = row("2026-11-29", "10:00", "earlier")
        later = row("2026-11-29", "13:00", "later")
        self.assertEqual(select(earlier, later)[:2], later[:2])
        self.assertEqual(select(yesterday_late, today_late, start_day=date(2026, 11, 28))[:2], yesterday_late[:2])
        numeric_later = ("Team One - Team Two", f"{path}/numeric", (
            str(int(datetime(2026, 11, 29, 13, tzinfo=timezone.utc).timestamp())),))
        self.assertEqual(select(earlier, numeric_later)[:2], numeric_later[:2])
        tied = row("2026-11-29", "13:00", "tied")
        self.assertEqual(select(later, tied)[:2], later[:2])

        undated = ("Team One - Team Two", f"{path}/undated", ())
        other_undated = ("Team One - Team Two", f"{path}/other-undated", ())
        self.assertEqual(select(undated, other_undated)[:2], undated[:2])

        requested = ("Team One - Team Two", f"{path}/requested#id:42", ("2026-11-28T23:00:00Z",))
        nearer = ("Team One - Team Two", f"{path}/nearer#id:43", ("2026-11-29T12:01:00Z",))
        self.assertEqual(select(nearer, requested, event_id=42)[:2], requested[:2])

    def test_closest_date_uses_visible_kickoff_or_calendar_day(self):
        now = int(datetime(2026, 11, 29, 20).timestamp())
        today = date(2026, 11, 29)
        early = ("Team One - Team Two Today • 10:00", "/football/match/team-one-team-two/early", ())
        late = ("Team One - Team Two Today • 19:30", "/football/match/team-one-team-two/late", ())
        tomorrow = ("Team One - Team Two Tomorrow", "/football/match/team-one-team-two/tomorrow", ())
        day_only = ("Team One - Team Two Today", "/football/match/team-one-team-two/day-only", ())

        def select(*rows):
            return sports._exact_search_link(rows, "football", "Team One", "Team Two", None, today, now=now)

        self.assertEqual(select(early, late)[:2], late[:2])
        self.assertEqual(select(tomorrow, day_only)[:2], day_only[:2])

    def test_search_waits_for_same_day_dropdown_rows_to_settle(self):
        now = int(datetime(2026, 11, 29, 12, tzinfo=timezone.utc).timestamp())
        first = ("Team One - Team Two", "/football/match/team-one-team-two/first",
                 ("2026-11-29T16:00:00Z",))
        nearer = ("Team One - Team Two", "/football/match/team-one-team-two/nearer",
                  ("2026-11-29T12:30:00Z",))
        page, box = Mock(), Mock()

        def collect(_page, _box, _before, *, deadline, ready):
            self.assertFalse(ready([first]))
            self.assertFalse(ready([first, nearer]))
            self.assertTrue(ready([first, nearer]))
            return page, [first, nearer]

        with (patch.object(sports, "_ensure_page", return_value=page),
              patch.object(sports, "fill_sofa_search", return_value=(box, [])),
              patch.object(sports, "wait_for_sofa_results", side_effect=collect),
              patch.object(sports, "_open_sofa_result", return_value=[{"event_id": 1}]) as open_result,
              patch.object(sports.time, "monotonic", side_effect=[0.0, 0.2, 1.3, 1.3])):
            result = sports._search_sofa_page("football", "Team One", "Team Two", None, date(2026, 11, 29),
                                              None, 2.0, now=now)

        self.assertEqual(result, [{"event_id": 1}])
        self.assertEqual(open_result.call_args.args[2][:2], nearer[:2])

    def test_search_waits_for_requested_next_day_dropdown_rows_to_settle(self):
        now = int(datetime(2026, 11, 29, 12, tzinfo=timezone.utc).timestamp())
        tomorrow = date(2026, 11, 30)
        row = ("Team One - Team Two Tomorrow", "/football/match/team-one-team-two/tomorrow", ())
        page, box = Mock(), Mock()

        def collect(_page, _box, _before, *, deadline, ready):
            self.assertFalse(ready([row]))
            self.assertFalse(ready([row]))
            self.assertTrue(ready([row]))
            return page, [row]

        with (patch.object(sports, "_ensure_page", return_value=page),
              patch.object(sports, "fill_sofa_search", return_value=(box, [])),
              patch.object(sports, "wait_for_sofa_results", side_effect=collect),
              patch.object(sports, "_open_sofa_result", return_value=[{"event_id": 1}]) as open_result,
              patch.object(sports.time, "monotonic", side_effect=[0.0, 0.2, 1.3, 1.3])):
            result = sports._search_sofa_page("football", "Team One", "Team Two", None, date(2026, 11, 29),
                                              None, 2.0, start_day=tomorrow, now=now)

        self.assertEqual(result, [{"event_id": 1}])
        self.assertEqual(open_result.call_args.args[2][:2], row[:2])

    def test_exact_old_and_undated_rows_require_both_teams(self):
        path = "/football/match/other-slug/pair"
        label = "Hapoel Ashkelon - Hapoel Bnei Kuseife (2-2)"
        old = (f"{label} 10/29", f"{path}#id:10", ())
        yesterday = (f"{label} 11/28", f"{path}#id:15", ())
        today = (f"{label} Today", f"{path}#id:20", ())
        undated = (label, f"{path}#id:30", ())
        alias = ("H. Ashkelon - Hapoel Bnei Kuseife", f"{path}#id:40", ())

        def select(*rows, **kwargs):
            return sports._exact_search_link(rows, "football", "Hapoel Ashkelon", "Hapoel Bnei Kuseife",
                                             None, self.today, **kwargs)

        self.assertIsNone(select(old))
        self.assertEqual(select(old, event_id=10)[:2], old[:2])
        self.assertEqual(select(old, post_day=date(2026, 10, 29))[:2], old[:2])
        self.assertEqual(select(undated)[:2], undated[:2])
        self.assertIsNone(select(alias))
        self.assertEqual(select(undated, (label, f"{path}#id:31", ()))[:2], undated[:2])
        self.assertEqual(select(today, old)[:2], today[:2])
        self.assertEqual(select(today, old, start_day=date(2026, 10, 29))[:2], today[:2])
        self.assertEqual(select(today, yesterday, start_day=date(2026, 11, 28))[:2], yesterday[:2])

    def test_old_exact_match_can_verify_and_cache_but_old_abbreviated_match_cannot(self):
        now = int(self.day.timestamp())
        event = {"home": "Hapoel Ashkelon", "away": "Hapoel Bnei Kuseife", "event_id": 42,
                 "start": now - 30 * 86400, "sport": "football", "women": False,
                 "status": "Finished", "home_score": 2, "away_score": 2}
        self.search.return_value = [event]
        exact = ("football", event["home"], event["away"])
        self.assertEqual(sports.lookup_sofascore(*exact, now=now)["status"], "unresolved")
        self.assertTrue(sports.lookup_sofascore(*exact, post_ts=event["start"], now=now)["fixture_verified"])
        self.assertTrue(sports.lookup_sofascore(*exact, start_ts=event["start"], post_ts=event["start"], now=now + 1)["fixture_verified"])
        self.assertEqual(self.search.call_count, 2)
        self.assertEqual(sports.lookup_sofascore("football", "H. Ashkelon", event["away"], now=now)["status"],
                         "unresolved")
        self.assertEqual(sports.lookup_sofascore(*exact, start_ts=now, post_ts=now, now=now)["status"], "unresolved")
        self.search.return_value = [dict(event, event_id=43, start=now)]
        self.assertEqual(sports.lookup_sofascore(*exact, now=now)["event_id"], 43)

    def test_dropdown_accepts_abbreviation_and_exact_distinctive_team_word(self):
        path = "/football/match/h-ashkelon-kuseife/pair#id:42"
        row = ("H. Ashkelon vs Kuseife (2:2) Live", "/football/match/other-slug/pair#id:42", ())
        full_opponent = (row[0].replace("vs Kuseife", "vs Hapoel Bnei Kuseife"), *row[1:])
        slug_only = ("Live", path, ())
        def select(*rows):
            return sports._exact_search_link(rows, "football", "Hapoel Ashkelon", "Hapoel Bnei Kuseife",
                                            None, self.today)
        self.assertEqual(select(row)[:2], row[:2])
        self.assertEqual(select(full_opponent)[:2], full_opponent[:2])
        self.assertEqual(select(slug_only)[:2], slug_only[:2])
        for label, slug in (("M. Ashkelon", "m-ashkelon"), ("H. Ashkelon U19", "h-ashkelon-u19"),
                            ("H. Ashkelon Town", "h-ashkelon-town")):
            with self.subTest(label=label):
                self.assertIsNone(select((f"{label} vs Kuseife Live", f"/football/match/{slug}-kuseife/pair", ())))
        self.assertIsNone(select(("Ashkelon vs Kuseife Live", "/football/match/ashkelon-kuseife/pair", ())))
        exact = ("Hapoel Ashkelon vs Hapoel Bnei Kuseife Live",
                 "/football/match/hapoel-ashkelon-hapoel-bnei-kuseife/exact#id:43", ())
        self.assertEqual(select(row, exact)[:2], exact[:2])

    def test_club_suffix_variant_is_verified_with_the_same_opponent(self):
        now = int(self.day.timestamp())
        for tip_home, tip_away, home, away in (
            ("Team A FC", "Team B FC", "Team A United", "Team B"),
            ("Nakhon Pathom FC", "Songkhla FC", "Nakhon Pathom United", "Songkhla"),
        ):
            with self.subTest(team=tip_home):
                row = (f"{home} - {away} (0:1)", "/football/match/match-slug/pair#id:42", ())
                found = sports._exact_search_link([row], "football", tip_home, tip_away, None, self.today)
                self.assertIsNotNone(found)
                self.assertEqual(found[:2], row[:2])

                self.search.return_value = sports._parse_sofa({"events": [{
                    "id": 42, "startTimestamp": now - 2 * 3600, "status": {"type": "inprogress"},
                    "homeTeam": {"name": home}, "awayTeam": {"name": away},
                }]}, "football")
                result = sports.lookup_sofascore("football", tip_home, tip_away, now=now)
                self.assertTrue(result["fixture_verified"])
                self.assertEqual((result["home"], result["away"]), (home, away))

    def test_san_antonio_bulo_bulo_matches_cd_san_antonio_in_full_lookup(self):
        now = int(self.day.timestamp())
        self.search.return_value = sports._parse_sofa({"events": [{
            "id": 42, "startTimestamp": now - 2 * 3600, "status": {"type": "inprogress"},
            "homeTeam": {"name": "CD San Antonio"}, "awayTeam": {"name": "GV San Jose"},
            "homeScore": {"display": 2}, "awayScore": {"display": 1},
        }]}, "football")

        result = sports.lookup_sofascore("football", "San Antonio Bulo Bulo", "GV San Jose", now=now)

        self.assertTrue(result["fixture_verified"])
        self.assertEqual((result["home"], result["away"]), ("CD San Antonio", "GV San Jose"))
        self.assertEqual((result["home_score"], result["away_score"]), (2, 1))
        self.assertEqual(sports._sofa_query_name("San Antonio Villa"), "San Antonio Villa")

    def test_reported_handball_city_alias_matches_with_inferred_sport(self):
        now = int(self.day.timestamp())
        self.search.return_value = sports._parse_sofa({"events": [{
            "id": 45, "startTimestamp": now, "status": {"type": "inprogress"},
            "homeTeam": {"name": "Aruküla SK"}, "awayTeam": {"name": "HC Tallas"},
            "homeScore": {"display": 4}, "awayScore": {"display": 5},
        }]}, "handball")

        for name in ("Hc Tallas Tallinn", "He Tallas Tallinn"):
            with self.subTest(name=name):
                self.cache.clear()
                result = sports.lookup_sofascore(None, "Aruküla SK", name, now=now)
                self.assertTrue(result["fixture_verified"])
                self.assertEqual(self.search.call_args.args[0], "handball")
                self.assertEqual((result["home"], result["away"]), ("Aruküla SK", "HC Tallas"))
                self.assertEqual(sports._sofa_query_name(name, sport="handball"), "HC Tallas")
        self.assertEqual(sports._known_fixture_sport("Aruküla SK", "HC Tallas", None), None)
        self.assertNotEqual(sports._sofa_name("HC Tallas Tallinn", sport="football"),
                            sports._sofa_name("HC Tallas", sport="football"))

    def test_gv_san_jose_city_alias_matches_with_inferred_football_and_existing_san_antonio_alias(self):
        now = int(self.day.timestamp())
        self.search.return_value = sports._parse_sofa({"events": [{
            "id": 46, "startTimestamp": now, "status": {"type": "inprogress"},
            "homeTeam": {"name": "San Antonio"}, "awayTeam": {"name": "GV San José"},
            "homeScore": {"display": 0}, "awayScore": {"display": 0},
        }]}, "football")

        result = sports.lookup_sofascore(None, "San Antonio Bulo Bulo", "GV San Jose de Oruro", now=now)

        self.assertTrue(result["fixture_verified"])
        self.assertEqual(self.search.call_args.args[0], "football")
        self.assertEqual((result["home"], result["away"]), ("San Antonio", "GV San José"))
        self.assertEqual(sports._sofa_query_name("GV San Jose de Oruro", sport="football"), "GV San Jose")
        self.assertNotEqual(sports._sofa_name("GV San Jose de Oruro", sport="handball"),
                            sports._sofa_name("GV San Jose", sport="handball"))

    def test_tataouine_megrine_aliases_match_provider_names_in_mocked_search_and_lookup(self):
        row = ("US Tataouine - AS Mégrine (1:1) Today 45:00",
               "/football/match/us-tataouine-as-megrine/pair#id:42", ())
        selected = sports._exact_search_link(
            [row], "football", "Union Sportive Tataouine", "Megrine", None, self.today)

        self.assertEqual(selected[0], row[0])
        self.assertEqual(sports._known_fixture_sport("Union Sportive Tataouine", "Megrine", None), "football")
        for label, href in (
            ("US Tataouine - AS Menzah (1:1) Today",
             "/football/match/us-tataouine-as-menzah/pair#id:43"),
            ("US Tataouine - AS Mégrine U21 (1:1) Today",
             "/football/match/us-tataouine-as-megrine-u21/pair#id:43"),
            ("US Tataouine - AS Mégrine (1:1) 01/01/2025",
             "/football/match/us-tataouine-as-megrine/pair#id:43"),
            (row[0], "/basketball/match/us-tataouine-as-megrine/pair#id:43"),
        ):
            with self.subTest(label=label, href=href):
                self.assertIsNone(sports._exact_search_link(
                    [(label, href, ())], "football", "Union Sportive Tataouine", "Megrine", None, self.today))
        self._mocked_search_and_lookup(
            "football", "Union Sportive Tataouine", "Megrine", "US Tataouine", "AS Mégrine",
            "US Tataouine AS Mégrine", rows=[row], lookup_sport="football")

    def test_b8_pure_search_matches_punctuated_provider_names_and_opens_fixture(self):
        row = ("B8 - PURE (2:1) Today", "/esports/match/b8-pure/pair#id:42", ())
        selected = sports._exact_search_link([row], "esports", "B8", "Pure", None, self.today)

        self.assertEqual(selected[0], row[0])
        self._mocked_search_and_lookup(
            "esports", "B8", "Pure", "B8", "PURE", "B8 Pure", rows=[row], lookup_sport="esports")

    def test_san_antonio_variants_generate_core_search_query_and_select_fixture(self):
        row = ("CD San Antonio vs GV San Jose (2:1) Live",
               "/football/match/cd-san-antonio-gv-san-jose/pair#id:42", ())
        event = {"home": "CD San Antonio", "away": "GV San Jose", "event_id": 42}

        for home in ("San Antonio Bulo Bulo", "CD San Antonio"):
            with self.subTest(home=home):
                page, box = Mock(url=sports.SOFA_HOME), Mock()
                queries = []

                def fill(_page, query, **_kwargs):
                    queries.append(query)
                    return box, []

                with (patch.object(sports, "_ensure_page", return_value=page),
                      patch.object(sports, "_pw", {"show_browser": False}),
                      patch.object(sports, "fill_sofa_search", side_effect=fill),
                      patch.object(sports, "wait_for_sofa_results", return_value=(Mock(), [row])),
                      patch.object(sports, "_open_sofa_result", return_value=[event])):
                    found = sports._search_sofa_page(
                        "football", home, "GV San Jose", None, self.today, 42, time.monotonic() + 60)

                self.assertEqual(queries, ["San Antonio GV San Jose"])
                self.assertEqual(found, [event])

    def test_fondation_apejes_matches_apejes_de_mfou_in_mocked_search_and_lookup(self):
        self._mocked_search_and_lookup(
            "football", "Victoria United Limbe", "Fondation APEJES",
            "Victoria United Limbe", "Apejes de Mfou", "Victoria United Limbe Apejes de Mfou")

    def test_puskas_vasas_u19_aliases_are_pair_and_squad_scoped(self):
        home, away = "Puskas Academy U19", "Vasas SC U19"
        full_pair = ("Puskás Akadémia FC U19", "Vasas Kubala Akadémia U19")
        short_pair = ("Puskás U19", "Kubala U19")
        for provider_home, provider_away in (full_pair, short_pair):
            row = (f"{provider_home} vs {provider_away} Today",
                   "/football/match/puskas-vasas/event", ())
            self.assertEqual(
                sports._exact_search_link([row], "football", home, away, None, self.today)[:2], row[:2])

        self._mocked_search_and_lookup(
            "football", home, away, *full_pair, "Puskás U19 Kubala U19")

        unrelated = ("Puskás U19 vs Ferencvaros U19 Today",
                     "/football/match/puskas-ferencvaros/event", ())
        other_age = ("Puskás U17 vs Kubala U17 Today",
                     "/football/match/puskas-kubala-u17/event", ())
        only_shared_squad = ("Academy U19 vs Kubala U19 Today",
                             "/football/match/academy-kubala/event", ())
        for row in (unrelated, other_age, only_shared_squad):
            with self.subTest(row=row[0]):
                self.assertIsNone(sports._exact_search_link([row], "football", home, away, None, self.today))
        basketball_copy = (f"{full_pair[0]} vs {full_pair[1]} Today",
                           "/basketball/match/puskas-vasas/event", ())
        self.assertIsNone(sports._exact_search_link(
            [basketball_copy], "basketball", home, away, None, self.today))

        duplicate = (f"{full_pair[0]} vs {full_pair[1]} Today",
                     "/football/match/puskas-vasas/duplicate#id:43", ())
        selected = (f"{full_pair[0]} vs {full_pair[1]} Today",
                    "/football/match/puskas-vasas/primary#id:42", ())
        self.assertIsNone(sports._exact_search_link(
            [selected, duplicate], "football", home, away, None, self.today))

    def test_darussafaka_lassa_uses_basketball_results_and_turkish_normalization(self):
        self.assertEqual(sports.norm("Darüşşafaka"), "darussafaka")
        self.assertEqual(sports.norm("Darüşşafaka Lassa"), "darussafaka lassa")
        self.assertEqual(sports.norm("Çağdaş"), "cagdas")
        wrong_sport = ("Darüşşafaka vs Gaziantep Today",
                       "/football/match/darussafaka-gaziantep/wrong#id:42", ())
        basketball = ("Darüşşafaka Lassa vs Gaziantep Basketbol Today",
                      "/basketball/match/darussafaka-gaziantep/right#id:42", ())
        self._mocked_search_and_lookup(
            "basketball", "Darussafaka", "Gaziantep", "Darüşşafaka Lassa", "Gaziantep Basketbol",
            "Darüşşafaka Gaziantep", rows=[wrong_sport, basketball])

    def test_club_suffix_matching_preserves_exact_names_and_rejects_ties(self):
        def row(name, event_id):
            return (f"{name} - Team B (0:1) Today", f"/football/match/match-slug/pair#id:{event_id}", ())

        def select(*rows):
            return sports._exact_search_link(rows, "football", "Team A FC", "Team B FC", None, self.today)

        united, city, exact = row("Team A United", 42), row("Team A City", 43), row("Team A FC", 44)
        self.assertIsNone(select(united, city))
        self.assertEqual(select(united, city, exact)[:2], exact[:2])
        self.assertIsNone(select(row("Team A United U21", 45)))
        self.assertIsNone(select((united[0].replace("Team B", "Other Team"), *united[1:])))
        self.assertEqual(sports._sofa_team_rank("team a united", "team a city"), 0)

    def test_opened_live_fixture_verifies_abbreviated_teams_in_reverse_order(self):
        now = int(self.day.timestamp())
        self.search.return_value = sports._parse_sofa({"events": [{
            "id": 42, "startTimestamp": now - 2 * 3600, "status": {"type": "inprogress"},
            "homeTeam": {"name": "Kuseife"}, "awayTeam": {"name": "H. Ashkelon"},
            "homeScore": {"display": 2}, "awayScore": {"display": 2},
        }]}, "football")
        result = sports.lookup_sofascore("football", "Hapoel Ashkelon", "Hapoel Bnei Kuseife", now=now)
        self.assertTrue(result["fixture_verified"])
        self.assertTrue(result["swapped"])
        self.assertEqual((result["status"], result["home_score"], result["away_score"]), ("Live", 2, 2))

    def test_dropdown_accepts_abb_when_real_oruro_matches(self):
        path = "/football/match/cdt-real-oruro-academia-de-balompie-boliviano/pair#id:56"
        row = ("CDT Real Oruro - Academia de Balompié Boliviano\nToday", path, ())

        def select(home, away):
            return sports._exact_search_link([row], "football", home, away, None, self.today)

        self.assertEqual(select("Real Oruro", "ABB")[:2], row[:2])
        self.assertEqual(select("Real Oruro", "Academia de Balompié")[:2], row[:2])
        self.assertIsNone(select("Real Oruro", "ABC"))
        self.assertIsNone(select("Oruro", "ABB"))
        self.assertIsNone(select("Real Oruro U19", "ABB"))

    def test_opened_fixture_verifies_abb_against_full_team_name(self):
        now = int(self.day.timestamp())
        self.search.return_value = sports._parse_sofa({"events": [{
            "id": 56, "startTimestamp": now, "status": {"type": "inprogress"},
            "homeTeam": {"name": "CDT Real Oruro"}, "awayTeam": {"name": "Academia de Balompié Boliviano"},
            "homeScore": {"display": 1}, "awayScore": {"display": 2},
        }]}, "football")
        result = sports.lookup_sofascore("football", "Real Oruro", "ABB", now=now)
        self.assertTrue(result["fixture_verified"])
        self.assertEqual((result["status"], result["home_score"], result["away_score"]), ("Live", 1, 2))

    def test_dropdown_click_keeps_early_event_response_with_abbreviated_team(self):
        now = int(self.day.timestamp())
        href = "/football/match/hapoel-ashkelon-hapoel-bnei-kuseife/pair#id:42"
        canonical = sports.SOFA_HOME.rstrip("/") + "/football/match/h-ashkelon-hapoel-bnei-kuseife/pair#id:42"
        row = ("Hapoel Ashkelon - Hapoel Bnei Kuseife\nToday", href, ())
        page = Mock(url=sports.SOFA_HOME)
        callbacks = {}
        page.on.side_effect = lambda name, callback: callbacks.update({name: callback})
        request = Mock(url=sports.SOFA_HOME + "api/v1/event/42?locale=en")
        request.response.return_value.ok = True
        request.response.return_value.json.return_value = {"event": {
            "id": 42, "startTimestamp": now - 2 * 3600, "status": {"type": "finished"},
            "homeTeam": {"name": "H. Ashkelon"}, "awayTeam": {"name": "Hapoel Bnei Kuseife"},
            "homeScore": {"display": 2}, "awayScore": {"display": 2},
        }}

        def open_link(**_kwargs):
            callbacks["request"](request)
            callbacks["requestfinished"](request)
            page.url = canonical

        page.locator.return_value.first.click.side_effect = open_link
        def wait_for_url(predicate, **_kw):
            self.assertFalse(predicate(canonical.replace("#id:42", "#id:43")))
            self.assertTrue(predicate(page.url))

        page.wait_for_url.side_effect = wait_for_url
        with (patch.object(sports, "_ensure_page", return_value=page),
              patch.object(sports, "fill_sofa_search", return_value=(Mock(), set())),
              patch.object(sports, "wait_for_sofa_results", return_value=(page, [row])),
              patch.object(self.search, "side_effect", self.search_in_browser)):
            result = sports.lookup_sofascore("football", "Hapoel Ashkelon", "Hapoel Bnei Kuseife", now=now)
        self.assertEqual((result["status"], result["home_score"], result["away_score"]), ("Finished", 2, 2))
        self.assertEqual(result["match_url"], canonical)
        self.assertTrue(result["fixture_verified"])
        page.locator.return_value.first.click.assert_called_once()
        page.keyboard.press.assert_not_called()

    def test_screenshot_team_spellings_match_undated_dropdown_rows(self):
        for sport, short, canonical, opponent in (
            ("basketball", "Nagariya", "Ironi Nahariya", "Elitzur Netanya"),
            ("esports", "АВТ", "ABT", "Tulpar"),
        ):
            with self.subTest(sport=sport):
                row = (f"{canonical} - {opponent} (1:2)", f"/{sport}/match/other-slug/pair#id:56", ())
                self.assertEqual(
                    sports._exact_search_link([row], sport, short, opponent, None, self.today)[:2], row[:2])
                self.assertEqual(sports._sofa_event_names(short, canonical, None, False)[0],
                                 sports._sofa_name(canonical))

    def test_counter_strike_category_matches_esports_rows_and_canonical_cache(self):
        now = int(datetime(2026, 11, 29, 12, tzinfo=timezone.utc).timestamp())
        row = ("Sangal - Iberian Soul Today", "/esports/match/sangal-iberian-soul/pair", ())
        selected = sports._exact_search_link([row], "Counter-Strike", "Sangal Esports", "Iberian Soul",
                                             None, date(2026, 11, 29))
        self.assertEqual(selected[:2], row[:2])
        wrong_opponent = ("Sangal - Iberian Team Today", "/esports/match/sangal-iberian-team/pair", ())
        self.assertIsNone(sports._exact_search_link([wrong_opponent], "Counter-Strike", "Sangal Esports",
                                                    "Iberian Soul", None, date(2026, 11, 29)))

        self.search.return_value = [{"home": "Sangal", "away": "Iberian Soul", "event_id": 57,
                                     "start": now, "sport": "esports", "women": False,
                                     "status": "Live", "home_score": 0, "away_score": 0}]
        result = sports.lookup_sofascore("Counter-Strike", "Sangal Esports", "Iberian Soul", now=now,
                                         time_assumed=True)
        self.assertTrue(result["fixture_verified"])
        self.assertEqual(result["sport"], "esports")
        cached = sports.lookup_sofascore("esports", "Sangal", "Iberian Soul", now=now, time_assumed=True)
        self.assertEqual(cached["event_id"], 57)
        self.search.assert_called_once()


    def test_opened_cached_fixture_fetches_only_the_selected_event_id(self):
        href = "/football/match/hapoel-ashkelon-hapoel-bnei-kuseife/pair#id:42"
        url = sports.SOFA_HOME.rstrip("/") + href
        page = Mock(url=url)
        page.locator.return_value.first.evaluate.return_value = True
        page.request.get.return_value.ok = True
        page.request.get.return_value.json.return_value = {"event": {
            "id": 42, "status": {"type": "finished"},
            "homeTeam": {"name": "H. Ashkelon"}, "awayTeam": {"name": "Hapoel Bnei Kuseife"},
            "homeScore": {"display": 2}, "awayScore": {"display": 2},
        }}
        event, = sports._open_sofa_result(page, page, ("Today", href, url, "football"),
                                         time.monotonic() + 5, show_browser=False)
        page.request.get.assert_called_once()
        self.assertEqual(page.request.get.call_args.args, (sports.SOFA_HOME + "api/v1/event/42",))
        self.assertEqual((event["event_id"], event["home"], event["status"]), (42, "H. Ashkelon", "Finished"))

    def test_scored_dropdown_label_matches_punctuation_and_live_date(self):
        path = "/football/match/not-the-team-slugs"
        older = ("Philippine Army – Mendiola FC (1:2) Yesterday", f"{path}/old", ())
        for date_text in ("Today", "LIVE"):
            with self.subTest(date_text=date_text):
                label = f"Mendiola FC - Philippine Army (7:1) {date_text} Philippines Football League"
                row = (label, f"{path}/current", ("2024-09-14",))
                result = sports._exact_search_link([older, row], "football", "Mendiola/FC",
                                                   "Philippine—Army", None, self.today)
                self.assertEqual(result[1], row[1])
        self.assertEqual(sports._sofa_result_day(
            "Mendiola FC - Philippine Army (0:1) 11/22/2026", (), self.today), date(2026, 11, 22))

    def test_missing_search_bar_saves_screenshot_without_reloading(self):
        from playwright.sync_api import TimeoutError as BrowserTimeout

        page = Mock(url=sports.SOFA_HOME)
        page.locator.return_value.first.count.return_value = 0
        page.locator.return_value.first.wait_for.side_effect = BrowserTimeout("search field is missing")
        with self.assertLogs("tips", "WARNING"), self.assertRaisesRegex(sports.SofaBrowserError, "not reloaded"):
            sports.fill_sofa_search(page, "South Korea Kazakhstan", deadline=time.monotonic() + 15)
        self.assertEqual(page.screenshot.call_args.kwargs["path"].name, "debug_no_searchbar.png")
        page.keyboard.type.assert_not_called()
        page.goto.assert_not_called()
        page.reload.assert_not_called()

    def test_search_page_failure_returns_unresolved(self):
        self.search.side_effect = sports.SofaBrowserError("Result page timed out.")
        result = sports.lookup_sofascore("handball", "South Korea", "Kazakhstan", int(self.day.timestamp()))
        self.assertEqual((result["status"], result["detail"]), ("unresolved", "Result page timed out."))
        self.search.assert_called_once()

    def test_browser_does_not_click_an_unrelated_dropdown_result(self):
        page, box, dropdown = Mock(), Mock(), Mock()
        wrong = [("South Korea vs Sweden", "/handball/match/south-korea-sweden/one", ("2026-11-29",))]
        with (patch.object(sports, "_ensure_page", return_value=page),
              patch.object(sports, "fill_sofa_search", return_value=(box, set())) as fill,
              patch.object(sports, "wait_for_sofa_results", return_value=(dropdown, wrong))):
            with self.assertRaisesRegex(sports.SofaBrowserError, "не совпали обе команды"):
                sports._search_sofa_page(None, "South-Korea (W)", "Kazakhstan (W)", None,
                                         self.today, None, time.monotonic() + 60)
        self.assertEqual(fill.call_args.args, (page, "South Korea Kazakhstan"))
        dropdown.locator.assert_not_called()

    def test_missing_playwright_and_chromium_fail_at_startup(self):
        with patch.dict(sys.modules, {"playwright.sync_api": None}), patch.object(sports, "_pw", {"page": None}):
            with self.assertRaisesRegex(sports.SofaBrowserError, "Playwright не установлен"):
                sports.warm_up()
        with patch.object(sports.Path, "is_file", return_value=False):
            class Browser:
                class chromium:
                    executable_path = "missing"
            with self.assertRaisesRegex(sports.SofaBrowserError, "playwright install chromium"):
                sports.launch_context(Browser())

    def test_browser_failure_never_pauses_next_search(self):
        failed = Future()
        failed.set_exception(TimeoutError())
        succeeded = Future()
        succeeded.set_result([{"event_id": 1}])
        with patch.object(sports._pw_ex, "submit", side_effect=[failed, succeeded]):
            with self.assertLogs("tips", "WARNING"), self.assertRaisesRegex(sports.SofaBrowserError, "60-second search limit"):
                self.original_search("basketball", "Mongolia", "Malaysia", None, self.today, None)
            self.assertEqual(self.original_search("basketball", "Mongolia", "Malaysia", None, self.today, None), [{"event_id": 1}])

    def test_closed_playwright_target_reopens_and_retries_once(self):
        from playwright._impl._errors import TargetClosedError

        event = [{"event_id": 1}]

        def run_inline(fn, *args, **kwargs):
            future = Future()
            try:
                future.set_result(fn(*args, **kwargs))
            except BaseException as exc:
                future.set_exception(exc)
            return future

        with (patch.object(sports._pw_ex, "submit", side_effect=run_inline),
              patch.object(sports, "_search_sofa_page",
                           side_effect=[TargetClosedError("Target page was closed"), event]) as search,
              patch.object(sports, "_close_browser_on_worker") as close):
            with self.assertLogs("tips", "WARNING"):
                self.assertEqual(self.original_search("esports", "Troll Division", "oldblood", None,
                                                       self.today, None), event)

        self.assertEqual(search.call_count, 2)
        close.assert_called_once_with()

    def test_non_target_browser_errors_are_not_retried(self):
        def run_inline(fn, *args, **kwargs):
            future = Future()
            try:
                future.set_result(fn(*args, **kwargs))
            except BaseException as exc:
                future.set_exception(exc)
            return future

        with (patch.object(sports._pw_ex, "submit", side_effect=run_inline),
              patch.object(sports, "_search_sofa_page", side_effect=RuntimeError("browser error")) as search,
              patch.object(sports, "_close_browser_on_worker") as close):
            with self.assertRaisesRegex(sports.SofaBrowserError, "RuntimeError"):
                self.original_search("esports", "Troll Division", "oldblood", None, self.today, None)

        search.assert_called_once()
        close.assert_not_called()

    def test_browser_cleanup_tolerates_a_target_closed_during_page_close(self):
        from playwright._impl._errors import TargetClosedError

        page, context, playwright = Mock(), Mock(), Mock()
        page.is_closed.return_value = False
        page.close.side_effect = TargetClosedError("Target page was closed")
        state = {"page": page, "context": context, "playwright": playwright,
                 "cdp_connected": True, "cdp_target_id": "target"}
        with patch.object(sports, "_pw", state):
            sports._close_browser_on_worker()

        page.close.assert_called_once_with()
        context.close.assert_not_called()
        playwright.stop.assert_called_once_with()
        self.assertIsNone(state["page"])
        self.assertIsNone(state["playwright"])

    def test_empty_dropdown_is_unresolved_after_one_search(self):
        result = sports.lookup_sofascore(None, "Mongolia", "Malaysia", now=int(self.day.timestamp()), time_assumed=True)
        self.assertEqual((result["status"], result["source"]), ("unresolved", None))
        self.search.assert_called_once_with(None, "Mongolia", "Malaysia", None, self.day.date(), None,
                                            post_day=self.day.date(), start_day=None, now=int(self.day.timestamp()))

    def test_handball_women_match_bare_team_names_only_with_tournament_evidence(self):
        start = int(self.day.timestamp())
        data = {"events": [{"id": 42, "startTimestamp": start, "status": {"type": "finished"},
                            "homeTeam": {"name": "South Korea"}, "awayTeam": {"name": "Kazakhstan"},
                            "homeScore": {"current": 34}, "awayScore": {"current": 20},
                            "tournament": {"uniqueTournament": {"name": "Asian Women's Handball Championship"}}}]}
        self.search.return_value = sports._parse_sofa(data, "handball")
        r = sports.lookup_sofascore(None, "South Korea (W)", "Kazakhstan (W)", start + 14 * 86400,
                                   now=start, time_assumed=True)
        self.assertEqual((r["status"], r["home_score"], r["away_score"]), ("Finished", 34, 20))
        r = sports.lookup_sofascore(None, "South Korea (W)", "Kazakhstan (W)", start + 14 * 86400, now=start)
        self.assertEqual(r["status"], "unresolved")
        self.cache.clear()
        data["events"][0].pop("tournament")
        self.search.return_value = sports._parse_sofa(data, "handball")
        r = sports.lookup_sofascore(None, "South Korea (W)", "Kazakhstan (W)", start, now=start)
        self.assertEqual(r["status"], "unresolved")

    def test_opened_match_ignores_other_event_responses_and_uses_displayed_score(self):
        path = "/football/match/mendiola-philippine-army/pair#id:42"
        page = Mock(url=sports.SOFA_HOME)
        link = page.locator.return_value.first
        link.evaluate.return_value = True
        callbacks = {}
        page.on.side_effect = lambda name, callback: callbacks.update({name: callback})

        def got_event(request_id, payload_id, score, *, started=True, display=None):
            request = Mock(url=f"https://www.sofascore.com/api/v1/event/{request_id}")
            h, a = ({"current": v} for v in score)
            if display:
                h["display"], a["display"] = display
            request.response.return_value.ok = True
            request.response.return_value.json.return_value = {"event": {
                "id": payload_id, "status": {"type": "finished"},
                "homeTeam": {"name": "Mendiola FC"}, "awayTeam": {"name": "Philippine Army"},
                "homeScore": h, "awayScore": a}}
            if started:
                callbacks["request"](request)
            callbacks["requestfinished"](request)
            return request.response.return_value

        def open_link(**_kwargs):
            page.url = sports.SOFA_HOME.rstrip("/") + path
            stale = got_event(42, 42, (7, 1), started=False)
            wrong_fixture = got_event(7, 7, (7, 1))
            got_event(42, 7, (7, 1))
            got_event(42, 42, (7, 1), display=(0, 1))
            stale.json.assert_not_called()
            wrong_fixture.json.assert_not_called()

        link.click.side_effect = open_link
        match = ("Mendiola FC - Philippine Army (7:1) Today", path, sports.SOFA_HOME.rstrip("/") + path, "football")
        event, = sports._open_sofa_result(page, page, match, time.monotonic() + 5, show_browser=False)
        self.assertEqual((event["event_id"], event["home_score"], event["away_score"]), (42, 0, 1))
        self.assertEqual(event["match_url"], match[2])

    def test_cache_reuses_normalized_pair_and_respects_expiry_and_event_identity(self):
        start = int(self.day.timestamp())
        event = {"home": "Mendiola FC", "away": "Philippine Army", "event_id": 42, "start": start,
                 "sport": "football", "women": False, "status": "Finished", "home_score": 0, "away_score": 1}
        self.search.return_value = [event]
        with patch.object(sports.time, "monotonic", return_value=1000) as clock:
            result = sports.lookup_sofascore(None, "Mendiola FC", "Philippine Army", now=start)
            self.assertEqual(result["event_id"], 42)
            clock.return_value += 100
            result = sports.lookup_sofascore("football", "Philippine–Army", "Mendiola/FC", now=start + 100)
            self.assertTrue(result["swapped"])
            self.assertEqual(result["checked_at"], start)
            self.search.assert_called_once()
            different = sports.lookup_sofascore("football", "Mendiola FC", "Philippine Army", now=start, event_id=88)
            self.assertEqual(different["status"], "unresolved")
            clock.return_value = 4601
            self.search.return_value = [dict(event, home_score=1)]
            result = sports.lookup_sofascore("football", "Mendiola FC", "Philippine Army", now=start + 3601)
            self.assertEqual((result["home_score"], result["checked_at"]), (1, start + 3601))
            self.assertEqual(self.search.call_count, 3)

    def test_live_cache_refreshes_without_caching_a_final_score_that_is_missing(self):
        start = int(self.day.timestamp())
        event = {"home": "Mendiola FC", "away": "Philippine Army", "event_id": 42, "start": start,
                 "sport": "football", "women": False, "status": "Live", "home_score": 0, "away_score": 1}
        self.search.side_effect = [[event], [dict(event, status="Finished", home_score=None)],
                                   [dict(event, status="Finished")]]
        def lookup(offset):
            return sports.lookup_sofascore("football", "Mendiola FC", "Philippine Army", now=start + offset)
        with patch.object(sports.time, "monotonic", return_value=1000) as clock:
            self.assertEqual(lookup(0)["status"], "Live")
            clock.return_value += 30
            self.assertEqual(lookup(30)["status"], "Live")
            self.search.assert_called_once()
            clock.return_value += 31
            self.assertIsNone(lookup(61)["home_score"])
            self.assertEqual(lookup(62)["home_score"], 0)
            self.assertEqual(self.search.call_count, 3)

if __name__ == "__main__":
    unittest.main()
