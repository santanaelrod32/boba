import json, logging, os, sys, tempfile, unittest
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import App, H
import backup
import monitor

T0 = 1795000000  # 18.11.2026

class FakeBot:
    def __init__(self): self.sent = []
    def send(self, text, markup=None): self.sent.append(text)

class Feed:
    """Stands in for the sports sources: returns whatever the test sets."""
    def __init__(self): self.state = {}
    def __call__(self, sport, home, away, start, now, aliases):
        r = dict(self.state.get(home, {"status": "Unknown", "source": None}))
        r.setdefault("checked_at", now)
        return r

def up(start=T0 + 10 * H): return {"status": "Upcoming", "source": "ESPN", "start": start, "home": "Arsenal", "away": "Chelsea"}
def fin(h, a, **kw): return dict({"status": "Finished", "source": "ESPN", "home_score": h, "away_score": a, "home": "Arsenal", "away": "Chelsea"}, **kw)

TIP = "Premier League \u26bd\nArsenal vs Chelsea 18.11 20:45\nOver 2.5 @1.90\nStake 3%"
SLIP = (
    "[?]\nХ Hapoel Bnei Kuseife or Draw 4.00\nDouble Chance\nHapoel Ashkelon v Hapoel Bnei Kuseife\n"
    "Israel Liga Bet South\n[?] 62:46\nBet Builder [?] Half Asian Lines\n"
    "[?] Hapoel Bnei Kuseife or Draw\nHapoel Ashkelon у Hapoel Bnei [?]\nODDS: ? | 4.0"
)
SOFA_LIVE = {
    "source": "SofaScore (football)", "event_id": "42", "fixture_verified": True, "sport": "football",
    "home": "Hapoel Ashkelon", "away": "Hapoel Bnei Kuseife", "match_score": 1,
    "status": "Live", "start": int(datetime(2026, 11, 18, 17, 45, tzinfo=timezone.utc).timestamp()),
    "home_score": 2, "away_score": 2,
}

class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.bot, self.feed = FakeBot(), Feed()
        self.app = App({"timezone": "Europe/Minsk"}, logging.getLogger("t"), self.bot, self.dir / "tips.db",
                       lookup=self.feed, ocr_fn=lambda p: (None, "OCR not installed"))
        self.app.channel_names = ["Chan A"]

    def post(self, photo_text, msg_id=1, now=T0, image=None, forwarded=False, *, caption="", startup=False):
        if image:
            return self.app.handle_post(-100, "Chan A", msg_id, caption, image, "d", now,
                                        now=now, forwarded=forwarded, startup=startup)
        digest = sha256(photo_text.encode()).hexdigest()
        with patch.object(self.app, "ocr", return_value=(photo_text, None)):
            return self.app.handle_post(-100, "Chan A", msg_id, caption, "photo.jpg", digest, now,
                                        now=now, forwarded=forwarded, startup=startup)

    def reopen_app(self):
        self.app.store.close()
        self.app = App({"timezone": "Europe/Minsk"}, logging.getLogger("t"), self.bot, self.dir / "tips.db",
                       lookup=self.feed, ocr_fn=lambda p: (None, "OCR not installed"))
        self.app.channel_names = ["Chan A"]
        self.addCleanup(self.app.store.close)

    def test_new_tip_is_sent_once(self):
        self.feed.state["Arsenal"] = up()
        res, sent = self.post(TIP)
        self.assertEqual((res, len(sent), len(self.bot.sent)), ("new", 1, 2))
        self.assertIn("\u041f\u0440\u0435\u0434\u0441\u0442\u043e\u0438\u0442", self.bot.sent[0])
        self.assertEqual(self.post(TIP)[0], "unchanged"); self.assertEqual(len(self.bot.sent), 2)
        tip = self.app.tips.get(sent[0]); self.assertEqual(tip["next_check_at"], T0 + 5 * H)

    def test_pending_notice_is_sent_once_per_tip_with_the_saved_schedule(self):
        from notify import when

        kickoff = T0 + 10 * H
        self.feed.state["Arsenal"] = up(kickoff)
        _, (tid,) = self.post(TIP)
        schedule = self.app.tips.get(tid)["next_check_at"]

        self.reopen_app()
        self.assertEqual(self.app.tick(schedule), [(tid, "pending")])
        self.post(TIP.replace("1.90", "1.95"), now=schedule + 1)

        pending = [text for text in self.bot.sent if text.startswith("⏳ Прогноз добавлен в ожидание:")]
        self.assertEqual(pending, [
            "⏳ Прогноз добавлен в ожидание: Arsenal — Chelsea. Канал: Chan A. "
            f"Начало: {when(kickoff, self.app.tz)}. Проверка запланирована на {when(schedule, self.app.tz)}."
        ])

    def test_distinct_pending_tips_for_the_same_fixture_each_send_an_alert(self):
        self.feed.state["Arsenal"] = dict(up(), event_id=42, fixture_verified=True, sport="football")
        self.post(TIP)
        self.post(TIP.replace("Over 2.5", "Under 3.5"), msg_id=2)
        pending = [text for text in self.bot.sent if text.startswith("⏳ Прогноз добавлен в ожидание:")]
        self.assertEqual(len(pending), 2)
        self.assertEqual(sum("Новый прогноз" in text for text in self.bot.sent), 1)

    def test_text_only_post_does_not_run_ocr_or_search(self):
        with (patch.object(self.app, "ocr") as ocr, patch.object(self.app, "lookup") as lookup,
              self.assertLogs("t", level="INFO") as logs):
            self.assertEqual(self.app.handle_post(-100, "Chan A", 1, TIP, None, "", T0), ("no_photo", []))
        ocr.assert_not_called()
        lookup.assert_not_called()
        self.assertEqual(self.app.store.count(), 0)
        self.assertIn("Post skipped: no photo", "\n".join(logs.output))

    def test_telegram_link_preview_is_not_an_attached_photo(self):
        from telethon.tl.types import MessageMediaPhoto

        self.assertFalse(monitor._has_attached_photo(SimpleNamespace(media=object(), photo=object())))
        self.assertTrue(monitor._has_attached_photo(SimpleNamespace(media=MessageMediaPhoto(), photo=object())))

    def test_photo_teams_and_bet_override_caption_before_search(self):
        calls = []
        def read_photo(path):
            calls.append(("ocr", path))
            return SLIP, None

        def lookup(sport, home, away, *_):
            calls.append(("lookup", home, away))
            return SOFA_LIVE

        self.app.ocr = read_photo
        self.app.lookup = lookup
        tid, = self.post("", caption=TIP, image="slip.jpg")[1]
        data = self.app.tips.get(tid)["data"]
        self.assertEqual(calls, [("ocr", "slip.jpg"), ("lookup", "Hapoel Ashkelon", "Hapoel Bnei Kuseife")])
        self.assertEqual((data["market"]["side"], data["odds"]), ("X2", 4))

    def test_slip_notification_uses_verified_sport_and_kickoff_and_slip_odds(self):
        self.app.ocr = lambda path: (SLIP, "")
        self.feed.state["Hapoel Ashkelon"] = SOFA_LIVE
        tid, = self.post("", image="slip.jpg")[1]
        msg, pending = self.bot.sent
        self.assertTrue(pending.startswith("⏳ Прогноз добавлен в ожидание:"))
        self.assertIn("Футбол", msg)
        self.assertIn("Начало: 18.11.2026 20:45", msg)
        self.assertIn("Двойной шанс X2 (Hapoel Bnei Kuseife или ничья)", msg)
        self.assertIn("Коэффициент: <b>4</b>", msg)
        self.assertNotIn("Не распознано:", msg)
        self.assertEqual(self.app.tips.get(tid)["outcome"], "pending")

    def test_refresh_repairs_saved_draw_and_settles_only_after_final_score(self):
        self.feed.state["Hapoel Ashkelon"] = SOFA_LIVE
        tid, = self.post("Hapoel Ashkelon v Hapoel Bnei Kuseife\nDraw @1.90")[1]
        old = self.app.tips.get(tid)["data"]
        self.assertEqual(old["market"]["type"], "1x2")
        old["original_text"] = SLIP
        self.app.tips.update(tid, data=json.dumps(old))

        refreshed = self.app.refresh_tip(tid, T0 + H)
        self.assertIn("Двойной шанс X2", refreshed["text"])
        self.assertFalse(refreshed["closed"])
        self.assertEqual(self.app.tips.get(tid)["outcome"], "pending")

        self.feed.state["Hapoel Ashkelon"] = dict(SOFA_LIVE, status="Finished", away_score=3)
        self.assertEqual(self.app.tick(T0 + 5 * H), [(tid, "win")])

    def test_edit_updates_not_duplicates(self):
        self.feed.state["Arsenal"] = up()
        self.post(TIP)
        res, sent = self.post(TIP.replace("1.90", "1.95"))
        self.assertEqual(res, "edited"); self.assertEqual(self.app.tips.db.execute("SELECT COUNT(*) FROM tips").fetchone()[0], 1)
        self.assertIn("\u0438\u0437\u043c\u0435\u043d\u0451\u043d", self.bot.sent[-1])

    def test_repost_is_ignored_but_unreadable_photo_alerts(self):
        self.feed.state["Arsenal"] = up()
        self.post(TIP)
        self.assertEqual(self.post(TIP, msg_id=2, now=T0 + H)[0], "repost")
        with self.assertLogs("t", level="WARNING"):
            self.assertEqual(self.post("Good luck everyone!", msg_id=3)[1], [])
        self.assertEqual(len(self.bot.sent), 3)
        self.assertIn("Не удалось распознать прогноз", self.bot.sent[-1])

    def test_finished_event_sends_result_not_a_new_tip(self):
        self.feed.state["Arsenal"] = fin(2, 1)
        _, ids = self.post(TIP)
        self.assertEqual(len(ids), 1)
        self.assertEqual(self.app.tips.get(ids[0])["outcome"], "win")
        self.assertEqual(len(self.bot.sent), 1)
        self.assertTrue(self.bot.sent[0].startswith(
            "Match finished: Arsenal vs Chelsea — 2:1. Tip: Win. Channel stats updated."))
        self.assertNotIn("Новый прогноз", self.bot.sent[0])

    def test_forwarded_finished_match_is_skipped_and_not_replayed(self):
        self.feed.state["Arsenal"] = fin(2, 1)
        with self.assertLogs("t", level="INFO") as logs:
            _, ids = self.post(TIP, forwarded=True)
        self.assertEqual(ids, [])
        self.assertIn("Forwarded finished match; skipped stats", "\n".join(logs.output))
        self.assertEqual(self.app.tips.db.execute("SELECT COUNT(*) FROM tips").fetchone()[0], 0)
        self.assertEqual(self.app.store.db.execute(
            "SELECT stage FROM messages WHERE channel_id=? AND msg_id=?", (-100, 1)).fetchone()[0],
            "forwarded_finished")
        self.reopen_app()
        with patch.object(self.app, "check_status", wraps=self.app.check_status) as check:
            self.post(TIP, startup=True, forwarded=True)
            check.assert_not_called()

    def test_forwarded_live_match_still_settles_and_updates_stats(self):
        self.feed.state["Arsenal"] = up(T0 + 2 * H)
        tid = self.post(TIP, forwarded=True)[1][0]
        self.feed.state["Arsenal"] = fin(3, 1)
        self.assertEqual(self.app.tick(T0 + 5 * H), [(tid, "win")])
        self.assertEqual(self.app.tips.get(tid)["outcome"], "win")
        self.assertIn("100.0%", self.app.stats_text("Chan A"))

    def test_forwarded_pending_match_rechecked_on_startup_can_finish(self):
        self.feed.state["Arsenal"] = up()
        tid = self.post(TIP, forwarded=True)[1][0]
        self.feed.state["Arsenal"] = fin(3, 1)
        self.reopen_app()
        self.post(TIP, now=T0 + 5 * H, startup=True, forwarded=True)
        self.assertEqual(self.app.tips.get(tid)["outcome"], "win")
        self.assertIn("100.0%", self.app.stats_text("Chan A"))

    def test_monitor_uses_telethon_forward_header(self):
        self.assertFalse(monitor._is_forwarded(SimpleNamespace(fwd_from=None)))
        self.assertTrue(monitor._is_forwarded(SimpleNamespace(fwd_from=object())))

    def test_finished_unknown_tip_is_recorded_without_a_notification(self):
        self.feed.state["Arsenal"] = fin(2, 1, fixture_verified=True, event_id=42, sport="football")
        with self.assertLogs("t", level="WARNING") as logs:
            _, (tid,) = self.post("Arsenal vs Chelsea\nOver 9.5 corners @1.90")
        self.assertEqual(self.app.tips.get(tid)["outcome"], "unknown")
        self.assertIn("не поддерживается", "\n".join(logs.output))
        self.assertEqual(self.bot.sent, [])

    def test_san_antonio_first_half_three_way_handicap_uses_halftime(self):
        self.feed.state["San Antonio Bulo Bulo"] = fin(
            3, 1, home="CD San Antonio", away="GV San José", halftime_score=(1, 0),
            fixture_verified=True, event_id=42, sport="football",
        )
        _, (tip_id,) = self.post("""SLIP: San Antonio Bulo Bulo -1.0 2.50
1st Half 3-Way Handicap
San Antonio Bulo Bulo v GV San Jose""")
        row = self.app.tips.get(tip_id)
        self.assertEqual(row["data"]["market"], {"type": "handicap_eu", "side": "home", "line": -1.0, "period": "Half 1"})
        self.assertEqual(row["outcome"], "loss")

    def test_no_eighth_goal_tip_settles_through_app_outcome(self):
        tip = {"sport": "football", "home": "Singburi Warriors", "away": "Prime Bangkok",
               "market": {"type": "next_goal", "side": "none", "line": 8, "period": "Next Goal"}}
        final = {"sport": "football", "status": "Finished", "home_score": 0, "away_score": 7}
        self.assertEqual(self.app._outcome(tip, {"legs": [final]})[0], "win")
        final.update(home_score=1, away_score=7)
        self.assertEqual(self.app._outcome(tip, {"legs": [final]})[0], "loss")

    def test_basketball_quarter_handicap_tips_use_selected_quarter_in_app(self):
        final = {"sport": "basketball", "status": "Finished", "home_score": 12, "away_score": 90,
                 "quarter_scores": {2: (10, 0), 3: (3, 0)}}
        for number, line in ((2, -9.5), (3, -2.5)):
            tip = {"sport": "basketball", "home": "KK Mornar Bar", "away": "KK Kotor",
                   "market": {"type": "handicap", "side": "home", "line": line,
                              "period": f"Quarter {number}"}}
            self.assertEqual(self.app._outcome(tip, {"legs": [final]})[0], "win")

    def test_football_total_uses_regulation_score_after_extra_time(self):
        tip = {"sport": "football", "home": "Tesla FC PA U20", "away": "Tapajos U20",
               "market": {"type": "total", "side": "over", "line": 2.5}}
        final = {"sport": "football", "status": "Finished", "home_score": 2, "away_score": 1,
                 "regulation_score": (1, 1), "extra_time": True}
        self.assertEqual(self.app._outcome(tip, {"legs": [final]})[0], "loss")
        displayed = self.app._message_result(tip, {"legs": [final]}, T0)
        self.assertEqual((displayed["home_score"], displayed["away_score"]), (1, 1))

    def test_selected_map_handicap_fetches_and_displays_the_round_score(self):
        card = ("Counter-Strike\nSCORE_TEAMS: Eternal Fire | Lynn Vision\n"
                "1st map handicap\nESPORTS_BUTTON: market=round_handicap odds=1.70 selection=1 line=-2.5 map=1")
        provider_result = {
            "sport": "esports", "status": "Finished", "source": "SofaScore",
            "home_score": 2, "away_score": 0, "map_scores": {1: (13, 9)},
            "home": "Eternal Fire", "away": "Lynn Vision", "event_id": 42, "fixture_verified": True,
        }
        self.app.custom_lookup = False
        with patch("app.sports.lookup_sofascore", return_value=provider_result) as lookup:
            _, (tip_id,) = self.post(card)
        self.assertEqual(lookup.call_args.kwargs["map_score_number"], 1)
        row = self.app.tips.get(tip_id)
        self.assertEqual(row["outcome"], "win")
        notice = self.app._message_result(row["data"], {"legs": [provider_result]}, T0)
        self.assertEqual((notice["home_score"], notice["away_score"]), (13, 9))

    def test_total_maps_under_is_distinct_from_result_and_round_totals(self):
        self.feed.state["KAMUI"] = fin(2, 0, home="KAMUI", away="Young TigeRES", sport="esports")
        card = ("Counter-Strike\nSCORE_TEAMS: KAMUI | Young TigeRES\n"
                "Total maps\nESPORTS_BUTTON: market=map_total odds=1.85 selection=UNDER line=2.5")
        _, (tip_id,) = self.post(card)
        self.assertEqual(self.app.tips.get(tip_id)["outcome"], "win")

    def test_arukula_uses_handball_final_goals_and_table_tennis_uses_match_sets(self):
        self.feed.state["Aruküla SK"] = fin(24, 25, home="Aruküla SK", away="HC Tallas", sport="handball")
        tip = "SCORE_TEAMS: Aruküla SK | HC Tallas\nHandicap\nBUTTON: odds=1.75 selection=1 line=+1.5"
        _, (tip_id,) = self.post(tip)
        self.assertEqual(self.app.tips.get(tip_id)["outcome"], "win")

        self.feed.state["Team Alpha"] = fin(2, 3, home="Team Alpha", away="Team Beta", sport="table_tennis")
        tip = ("Table tennis\nSCORE_TEAMS: Team Alpha | Team Beta\nSets Handicap\n"
               "BUTTON: odds=1.75 selection=1 line=+1.5")
        _, (tip_id,) = self.post(tip, msg_id=2)
        row = self.app.tips.get(tip_id)
        self.assertEqual(row["data"]["market"]["period"], "Match sets")
        self.assertEqual(row["outcome"], "win")

    def test_split_in_play_handicap_keeps_bets_placed_at_different_margins(self):
        self.feed.state["Arsenal"] = fin(2, 0, fixture_verified=True, event_id=42, sport="football")
        slip = """SLIP: ({score}) Arsenal -2.0,-2.5 1.825
Asian Handicap In-Play
Arsenal v Chelsea"""
        _, (first,) = self.post(slip.format(score="0-0"), msg_id=1)
        _, (second,) = self.post(slip.format(score="1-0"), msg_id=2)
        self.assertEqual(self.app.tips.get(first)["outcome"], "half_loss")
        self.assertEqual(self.app.tips.get(second)["outcome"], "loss")

    def test_photo_without_a_readable_market_does_not_search(self):
        with patch.object(self.app, "lookup") as lookup, self.assertLogs("t", level="WARNING") as logs:
            self.assertEqual(self.post("Arsenal vs Chelsea\nOdds 1.90")[1], [])
        lookup.assert_not_called()
        self.assertIn("поиск на SofaScore не запущен", "\n".join(logs.output))
        self.assertEqual(self.bot.sent, ["⚠️ Не удалось распознать прогноз в канале Chan A. Пост №1."])

    def test_ocr_failure_alert_is_not_repeated_on_restart_or_edit(self):
        chat_id = -1001234567890
        with self.assertLogs("t", level="WARNING"):
            self.app.handle_post(chat_id, "Chan A", 7, "", "fail.jpg", "stamp", T0, now=T0)
        self.assertIn("https://t.me/c/1234567890/7", self.bot.sent[0])
        self.reopen_app()
        with patch.object(self.app, "ocr", return_value=(None, "")) as ocr:
            self.app.handle_post(chat_id, "Chan A", 7, "", "fail.jpg", "stamp", T0, startup=True, now=T0 + H)
            ocr.assert_not_called()
            with self.assertLogs("t", level="WARNING"):
                self.app.handle_post(chat_id, "Chan A", 7, "Edited caption", "fail.jpg", "stamp", T0, now=T0 + H)
            ocr.assert_called_once()
        self.assertEqual(len(self.bot.sent), 1)
        self.assertEqual(self.app.store.db.execute("SELECT stage FROM messages").fetchone()[0], "ocr_alerted")

    def test_ocr_failure_is_only_marked_alerted_after_delivery(self):
        with patch.object(self.bot, "send", side_effect=OSError), self.assertLogs("t", level="WARNING"):
            self.post("", image="bad.jpg")
        self.assertEqual(self.app.store.db.execute("SELECT stage FROM messages").fetchone()[0], "retry")
        with patch.object(self.bot, "send", return_value={"ok": False}), self.assertLogs("t", level="WARNING"):
            self.post("", image="bad.jpg")
        self.assertEqual(self.app.store.db.execute("SELECT stage FROM messages").fetchone()[0], "retry")
        with self.assertLogs("t", level="WARNING"):
            self.post("", image="bad.jpg")
        self.assertEqual(len(self.bot.sent), 1)
        self.assertEqual(self.app.store.db.execute("SELECT stage FROM messages").fetchone()[0], "ocr_alerted")

    def test_same_fixture_alert_is_not_sent_twice_after_app_reopens(self):
        now = T0
        event = {"home": "Arsenal", "away": "Chelsea", "event_id": 42, "sport": "football", "women": False,
                 "status": "Finished", "start": T0 + 10 * H, "home_score": 2, "away_score": 1, "source": "SofaScore"}
        self.app.custom_lookup = False
        with patch("sports._sofa_cache", {}), patch("sports._search_sofa", return_value=[event]) as search:
            _, (first,) = self.post(TIP)
            self.assertEqual(self.app.tips.get(first)["outcome"], "win")
            self.app.store.close()
            self.app = App({}, logging.getLogger("t"), self.bot, self.dir / "tips.db")
            self.addCleanup(self.app.store.close)
            _, (second,) = self.post("Arsenal vs Chelsea\nOver 3.5 @1.90", msg_id=2, now=now + 10)
            self.assertEqual(self.app.tips.get(second)["outcome"], "loss")
            search.assert_called_once()
        self.assertEqual(len(self.bot.sent), 1)
        self.assertIn("— 2:1. Tip: Win.", self.bot.sent[0])

    def test_ocr_headings_do_not_reach_the_match_lookup(self):
        self.app.custom_lookup = False
        self.app.ocr = lambda _: ("TEAMS: Pre match Esports Counter Strike PGL Major Singapore | Real Team\n"
                                  "Live Counter Strike vs Real Team\nOver 2.5 @1.90", None)
        with patch("app.sports.lookup_sofascore") as lookup, self.assertLogs("t", level="WARNING"):
            self.assertEqual(self.post("", image="ocr.png")[1], [])
        lookup.assert_not_called()
        self.assertEqual(self.bot.sent, ["⚠️ Не удалось распознать прогноз в канале Chan A. Пост №1."])

    def test_scoreboard_without_a_selected_bet_does_not_search(self):
        examples = (
            ("esports", "Hokori", "Red John", "Live > Esports / Dota 2\n2nd map result\n2 1.68"),
            ("esports", "Tulpar", "ABT", "European Pro League Qualifier\nПобедитель\nTulpar 1.57 ABT 2.25"),
            ("basketball", "Ironi Nagariya", "Elitzur Netanya", "Live > Basketball\nTotal points\nOver 1.85 Under 1.85"),
            ("football", "Unisport Bafang", "Gazelle Garoua", "Football / Cameroon\nOver 0.5 Under 0.5"),
        )
        self.app.custom_lookup = False
        for msg_id, (sport, home, away, ocr) in enumerate(examples, start=1):
            with self.subTest(home=home):
                self.app.ocr = lambda _: (f"{ocr}\nSCORE_TEAMS: {home} | {away}", None)
                with (patch("app.sports.lookup_sofascore", return_value={"status": "Live", "source": "SofaScore"}) as lookup,
                      self.assertLogs("t", level="WARNING")):
                    self.assertEqual(self.app.handle_post(-100, "Chan A", msg_id, "", "ocr.png",
                                                          f"image-{msg_id}", T0, now=T0)[1], [])
                lookup.assert_not_called()
        self.assertEqual(self.app.tips.outcomes(), [])

    def test_unmarked_result_table_needs_exact_team_and_price_in_caption(self):
        photo = ("Dota 2\nSCORE_TEAMS: Team Allied | Team V\n"
                 "ESPORTS_RESULT_TABLE: Team Allied @ 2.35 | Team V @ 1.52")
        captions = ("", "Team V", "1.52", "Team V @ 2.35", "Team Allied @ 1.52", "Team @ 1.52")
        for msg_id, caption in enumerate(captions, 1):
            with self.subTest(caption=caption):
                self.assertEqual(self.post(photo, caption=caption, msg_id=msg_id)[1], [])
        _, (tid,) = self.post(photo, caption="Pick: Team V @ 1,52", msg_id=100)
        pick = self.app.tips.get(tid)["data"]
        self.assertEqual((pick["event"], pick["market"]["side"], pick["odds"]), ("Team Allied — Team V", "away", 1.52))
        _, (tid,) = self.post(photo + "\nESPORTS_BUTTON: market=result odds=1.52 selection=2",
                               caption="Team Allied @ 2.35", msg_id=101)
        self.assertEqual(self.app.tips.get(tid)["data"]["market"]["side"], "away")

    def test_short_sofascore_team_name_does_not_break_the_next_result_lookup(self):
        photo = ("Dota 2\nSCORE_TEAMS: Team Allied | Team V\n"
                 "ESPORTS_BUTTON: market=result odds=1.52 selection=2")
        event = dict(home="Team Allied", away="V", sport="esports", status="Live", match_score=1.0,
                     source="SofaScore", event_id=42, fixture_verified=True, start=T0)
        final = dict(event, status="Finished", home_score=0, away_score=2)
        self.app.custom_lookup = False
        with patch("app.sports.lookup_sofascore", side_effect=[event, final]) as lookup:
            _, (tid,) = self.post(photo)
            self.assertEqual(self.app.tips.get(tid)["data"]["away"], "Team V")
            self.assertEqual(self.app.run_result_check(tid, T0 + 5 * H), "win")
        self.assertEqual(lookup.call_args.args[2], "Team V")
        self.assertEqual(lookup.call_args.kwargs["event_id"], "42")

    def test_scoreboard_does_not_use_a_bet_from_the_caption(self):
        self.app.ocr = lambda _: ("Live > Basketball\nOver 1.85 Under 1.85\n"
                                  "SCORE_TEAMS: Ironi Nagariya | Elitzur Netanya", None)
        with patch.object(self.app, "lookup") as lookup, self.assertLogs("t", level="WARNING"):
            self.assertEqual(self.post("", image="ocr.png", caption="Under 157.5 @1.85")[1], [])
        lookup.assert_not_called()

    def test_scoreboard_still_accepts_marked_odds(self):
        self.feed.state["Ironi Nagariya"] = up()
        self.app.ocr = lambda _: ("Live > Basketball\nSpread Total Money\n157.5\n"
                                  "SCORE_TEAMS: Ironi Nagariya | Elitzur Netanya\nMARK: col=Total row=2 odds=1.85",
                                  None)
        tid, = self.post("", image="ocr.png")[1]
        tip = self.app.tips.get(tid)["data"]
        self.assertEqual((tip["home"], tip["away"]), ("Ironi Nagariya", "Elitzur Netanya"))
        self.assertEqual((tip["market"]["side"], tip["market"]["line"], tip["odds"]), ("under", 157.5, 1.85))

    def test_successful_startup_retry_announces_live_once_then_sends_final_result(self):
        self.app.custom_lookup = False
        teams = {"home": "Mendiola FC", "away": "Philippine Army", "start": T0 - H,
                 "fixture_verified": True, "event_id": 42, "sport": "football", "source": "SofaScore"}
        failed = {"status": "unresolved", "source": None, "detail": "Match not found"}
        live = dict(teams, status="Live", home_score=0, away_score=1)
        finished = dict(teams, status="Finished", home_score=0, away_score=1)
        ocr = "X Philippine Army 2.00\nFulltime Result\nMendiola FC v Philippine Army\nPhilippines PFL"
        self.app.ocr = lambda _: (ocr, None)
        with patch("app.sports.lookup_sofascore", side_effect=[failed, live, live, finished]):
            with self.assertLogs("t", level="WARNING"):
                _, ids = self.post("", image="mendiola.png")
            tid, = ids
            self.app.tips.reset_unresolved(T0 + H)
            self.bot.sent.clear()
            self.app.handle_post(-100, "Chan A", 1, "", "mendiola.png", "d", T0, False, T0 + H, startup=True)
            self.app.run_result_check(tid, now=T0 + 2 * H, startup=True)
            self.assertEqual(len(self.bot.sent), 1)
            self.assertTrue(self.bot.sent[0].startswith(
                "Match found (LIVE): Mendiola FC vs Philippine Army — Current score 0:1. Status: In progress."))
            self.assertEqual(self.app.run_result_check(tid, now=T0 + 5 * H, startup=True), "win")
            self.assertEqual(len(self.bot.sent), 2)
            self.assertTrue(self.bot.sent[1].startswith(
                "Match finished: Mendiola FC vs Philippine Army — 0:1. Tip: Win. Channel stats updated."))
            self.assertIn("100.0%", self.bot.sent[1])

    def test_unreadable_image_only_post(self):
        with patch.object(self.app, "lookup") as lookup, self.assertLogs("t", level="WARNING"):
            self.assertEqual(self.post("", image="x.jpg", caption=TIP)[1], [])
        lookup.assert_not_called()

    def test_result_win_updates_stats(self):
        self.feed.state["Arsenal"] = up(T0 + 2 * H)
        tid = self.post(TIP)[1][0]
        self.feed.state["Arsenal"] = fin(3, 1)
        self.assertEqual(self.app.tick(T0 + 5 * H), [(tid, "win")])
        self.assertIn("\u0412\u044b\u0438\u0433\u0440\u044b\u0448", self.bot.sent[-1]); self.assertIn("100.0%", self.bot.sent[-1])
        kinds = [c["kind"] for c in self.app.tips.checks(tid)]
        self.assertEqual(kinds, ["status", "result", "outcome"])

    def test_live_retries_then_unknown(self):
        self.feed.state["Arsenal"] = up(T0)
        tid = self.post(TIP)[1][0]
        self.feed.state["Arsenal"] = {"status": "Live", "source": "ESPN"}
        now, outcome = T0 + 5 * H, None
        for _ in range(10):
            out = self.app.tick(now)
            if out and out[0][1] != "pending":
                outcome = out[0][1]; break
            now = self.app.tips.get(tid)["next_check_at"]
        self.assertEqual(outcome, "unknown")
        self.assertEqual(len([c for c in self.app.tips.checks(tid) if c["kind"] == "result"]), 5)
        self.assertIn("нет рассчитанных", self.app.stats_text("Chan A"))

    def test_unresolved_fixture_is_not_retried_after_edit_or_restart(self):
        self.app.custom_lookup = False
        failed = {"status": "unresolved", "source": None, "detail": "Матч не найден."}
        with patch("app.sports.lookup_sofascore", side_effect=[failed, up()]) as lookup:
            with self.assertLogs("t", level="WARNING") as logs:
                tid = self.post(TIP)[1][0]
                self.post(TIP.replace("1.90", "1.95"))
            self.assertTrue(any("unresolved" in msg for msg in logs.output))
            row = self.app.tips.get(tid)
            self.assertEqual((row["event_status"], row["outcome"], row["next_check_at"]),
                             ("unresolved", "unknown", None))
            self.assertEqual(self.app.tick(T0 + 48 * H), [])
            self.assertTrue(self.app.refresh_tip(tid)["closed"])
            restarted = App({"timezone": "Europe/Minsk"}, logging.getLogger("t"), self.bot, self.dir / "tips.db")
            self.addCleanup(restarted.store.close)
            edited = TIP.replace("1.90", "1.95")
            with patch.object(restarted, "ocr", return_value=(edited, None)):
                restarted.handle_post(-100, "Chan A", 1, "", "photo.jpg", sha256(edited.encode()).hexdigest(), T0,
                                      now=T0 + 48 * H, startup=True)
            self.assertEqual(lookup.call_count, 1)
            tid = self.post(TIP.replace("Arsenal", "Liverpool"))[1][0]
            self.assertEqual(self.app.tips.get(tid)["outcome"], "pending")
            self.assertEqual(lookup.call_count, 2)

    def test_sofascore_result_check_failure_is_terminal(self):
        self.app.custom_lookup = False
        failed = {"status": "unresolved", "source": None, "detail": "Истёк лимит поиска."}
        with patch("app.sports.lookup_sofascore", side_effect=[up(), failed]) as lookup:
            tid = self.post(TIP)[1][0]
            with self.assertLogs("t", level="WARNING"):
                self.assertEqual(self.app.tick(T0 + 5 * H), [(tid, "unknown")])
            self.assertEqual(self.app.tips.get(tid)["event_status"], "unresolved")
            self.assertEqual(self.app.tick(T0 + 48 * H), [])
            self.assertEqual(lookup.call_count, 2)

    def test_reset_unresolved_cli_rechecks_an_old_tip_without_losing_history(self):
        self.app.custom_lookup = False
        failed = {"status": "unresolved", "source": None, "detail": "Матч не найден."}
        now = T0 + 72 * H
        with patch("app.sports.lookup_sofascore", side_effect=[failed, fin(3, 1)]) as lookup:
            with self.assertLogs("t", "WARNING"):
                tid = self.post(TIP, msg_id=403)[1][0]
            original_checks = self.app.tips.checks(tid)
            row = self.app.tips.get(tid)
            self.app.tips.update(tid, data=json.dumps(dict(row["data"], silent_result=True)))
            self.app.store.record(-100, "Chan A", 408, "", "photo", "photo.jpg", T0, now=T0)
            self.app.store.set_stage(-100, 408, "parse_unresolved")
            unchanged = {}
            for msg_id, outcome, status, active in [
                (404, "win", "Finished", 1), (405, "unknown", "Unknown", 1), (406, "unknown", "unresolved", 0),
                (407, "pending", "Upcoming", 1),
            ]:
                other, _ = self.app.tips.upsert(-100, msg_id, 0, "Chan A", {}, "", "", T0, T0)
                self.app.tips.update(other, outcome=outcome, event_status=status, active=active)
                unchanged[other] = self.app.tips.get(other)
            self.app.store.close()

            with (patch.object(monitor, "DATA", self.dir), patch.object(sys, "argv", ["monitor.py", "reset-unresolved"]),
                  patch.object(monitor.time, "time", return_value=now), patch.object(monitor, "load_config", return_value={}),
                  patch.object(monitor, "setup_logging", return_value=logging.getLogger("tips")),
                  patch.object(monitor, "_saved_bot_pair", return_value=("123:test", "456")),
                  patch("app.sports.warm_up"), patch("app.sports.close_browser"),
                  patch("notify.Bot._call", return_value={"ok": True}) as telegram, self.assertLogs("tips", "INFO") as logs):
                monitor.main()
                monitor.main()

            self.assertIn("поставлено прогнозов: 1.", "\n".join(logs.output))
            self.assertIn("поставлено прогнозов: 0.", "\n".join(logs.output))
            telegram.assert_called_once()
            method, params = telegram.call_args.args
            self.assertEqual((method, params["chat_id"]), ("sendMessage", "456"))
            self.assertIn("Выигрыш", params["text"])

            restarted = App({}, logging.getLogger("t"), self.bot, self.dir / "tips.db")
            self.addCleanup(restarted.store.close)
            row = restarted.tips.get(tid)
            self.assertEqual((row["event_status"], row["outcome"], row["settled_at"]), ("Finished", "win", now))
            self.assertEqual(restarted.tips.checks(tid)[:len(original_checks)], original_checks)
            self.assertEqual(restarted.store.queued_unresolved_posts(-100), [408])
            for other, previous in unchanged.items():
                self.assertEqual(restarted.tips.get(other), previous)
            self.assertEqual(lookup.call_count, 2)

    def test_check_now_cli_processes_only_active_pending_and_unresolved_tips(self):
        self.addCleanup(self.app.store.close)
        self.feed.state["Arsenal"] = up()
        pending = self.post(TIP)[1][0]
        unresolved = self.post(TIP.replace("Over 2.5", "Under 3.5"), msg_id=2)[1][0]
        tips = self.app.tips
        tips.update(unresolved, event_status="unresolved", outcome="unknown", next_check_at=None)
        earlier_checks = tips.checks(unresolved)
        now = T0 + H
        self.assertGreater(tips.get(pending)["next_check_at"], now)

        unchanged = {}
        for msg_id, outcome, status, active in [
            (3, "win", "Finished", 1), (4, "unknown", "Finished", 1), (5, "pending", "Upcoming", 0),
        ]:
            tid, _ = tips.upsert(-100, msg_id, 0, "Chan A", {}, "", "", T0, T0)
            tips.update(tid, outcome=outcome, event_status=status, active=active)
            unchanged[tid] = tips.get(tid)

        tick = App.tick

        def check_due(app, at, **kwargs):
            warm_up.assert_called()
            client.start.assert_awaited()
            self.assertEqual(at, now)
            self.assertCountEqual(kwargs["tip_ids"], [pending, unresolved])
            for tid in (pending, unresolved):
                self.assertEqual(app.tips.get(tid)["next_check_at"], now)
            return tick(app, at, **kwargs)

        client = Mock(start=AsyncMock(), disconnect=AsyncMock())
        client.session.save.return_value = "test-session"
        cfg = {"show_browser": True, "chrome_profile_path": "shared-profile", "channels": ["not-scanned"]}
        with (patch.object(monitor, "DATA", self.dir), patch.object(sys, "argv", ["monitor.py", "check-now"]),
              patch.object(monitor.time, "time", return_value=now), patch.object(monitor, "load_config", return_value=cfg),
              patch.object(monitor.ss, "get", side_effect={"api_id": "1", "api_hash": "test-hash"}.get),
              patch.object(monitor.ss, "put"),
              patch("telethon.TelegramClient", return_value=client) as connect,
              patch.object(monitor, "setup_logging", return_value=logging.getLogger("tips")),
              patch.object(monitor, "_saved_bot_pair", return_value=("123:test", "456")),
              patch("app.sports.warm_up") as warm_up, patch("app.sports.close_browser") as close_browser,
              patch("app.sports.lookup_sofascore", return_value=fin(3, 1, event_id=42, fixture_verified=True)) as lookup,
              patch("notify.Bot._call", return_value={"ok": True}) as telegram,
              patch("notify.Bot.updates") as poll_bot,
              patch.object(App, "tick", check_due), self.assertLogs("tips", "INFO") as logs):
            monitor.main()
            monitor.main()

        self.assertTrue(any("поставлено прогнозов: 2." in msg for msg in logs.output))
        self.assertTrue(any("поставлено прогнозов: 0." in msg for msg in logs.output))
        self.assertEqual(warm_up.call_args_list, [call(show_browser=True, profile_path="shared-profile")] * 2)
        self.assertEqual(close_browser.call_count, 2)
        self.assertEqual([c.kwargs["receive_updates"] for c in connect.call_args_list], [False, False])
        self.assertEqual(client.start.await_count, 2)
        self.assertEqual(client.disconnect.await_count, 2)
        for method in ("get_dialogs", "get_entity", "iter_messages", "get_messages", "add_event_handler"):
            getattr(client, method).assert_not_called()
        poll_bot.assert_not_called()
        self.assertEqual(lookup.call_count, 2)
        self.assertEqual(tips.get(pending)["outcome"], "win")
        self.assertEqual(tips.get(unresolved)["outcome"], "loss")
        self.assertEqual(telegram.call_count, 2)
        for request in telegram.call_args_list:
            self.assertEqual((request.args[0], request.args[1]["chat_id"]), ("sendMessage", "456"))
        messages = [request.args[1]["text"] for request in telegram.call_args_list]
        self.assertTrue(any("Выигрыш" in message for message in messages))
        self.assertTrue(any("Проигрыш" in message for message in messages))
        self.assertEqual(tips.checks(unresolved)[:len(earlier_checks)], earlier_checks)
        for tid, row in unchanged.items():
            self.assertEqual(tips.get(tid), row)

    def test_check_now_closes_telegram_and_browser_when_result_pass_fails(self):
        self.addCleanup(self.app.store.close)
        client = Mock(disconnect=AsyncMock())
        with (patch.object(monitor, "DATA", self.dir), patch.object(sys, "argv", ["monitor.py", "check-now"]),
              patch.object(monitor, "load_config", return_value={}), patch.object(monitor, "_saved_bot_pair", return_value=None),
              patch.object(monitor.ss, "get", return_value=None),
              patch.object(monitor, "client_start", return_value=(client, [])),
              patch.object(monitor, "setup_logging", return_value=logging.getLogger("tips")),
              patch("app.sports.warm_up"), patch("app.sports.close_browser") as close_browser,
              patch.object(monitor, "_check_saved_tips", side_effect=RuntimeError("check failed")),
              self.assertRaisesRegex(RuntimeError, "check failed")):
            monitor.main()
        client.disconnect.assert_awaited_once()
        close_browser.assert_called_once()

    def test_legacy_unresolved_photo_is_rechecked_only_when_ocr_finds_a_bet(self):
        self.app.custom_lookup = False
        self.app.store.record(-100, "Chan A", 406, "", "d", "photo.jpg", T0, now=T0)
        self.app.store.set_stage(-100, 406, "parse_unresolved")
        self.assertEqual(self.app.store.queue_unresolved_posts(), 1)
        self.assertEqual(self.app.store.queued_unresolved_posts(-100), [406])
        with (patch("app.sports.lookup_sofascore", return_value=up()) as lookup,
              patch.object(self.app, "ocr", return_value=(TIP, None))):
            self.app.handle_post(-100, "Chan A", 406, "", "photo.jpg", "d", T0,
                                 startup=True, notify_ok=False, now=T0 + 72 * H)
        self.assertEqual(self.app.store.queued_unresolved_posts(-100), [])
        lookup.assert_called_once()
        self.assertEqual(self.bot.sent, [])

    def test_upcoming_later_waits_without_using_retries(self):
        self.feed.state["Arsenal"] = up(T0 + 30 * H)
        tid = self.post(TIP)[1][0]
        self.app.tick(T0 + 5 * H)
        t = self.app.tips.get(tid)
        self.assertEqual((t["retries"], t["next_check_at"]), (0, T0 + 30 * H + int(2.5 * H)))

    def test_acca_settles_as_one_tip(self):
        txt = "Express\nArsenal - Chelsea\nW1 @1.50\nBarcelona - Sevilla\nOver 2.5 @1.70"
        self.feed.state["Arsenal"] = up(T0 + H); self.feed.state["Barcelona"] = dict(up(T0 + H), home="Barcelona", away="Sevilla")
        tid = self.post(txt)[1][0]
        self.feed.state["Arsenal"] = fin(2, 0); self.feed.state["Barcelona"] = fin(1, 0, home="Barcelona", away="Sevilla")
        self.assertEqual(self.app.tick(T0 + 5 * H), [(tid, "loss")])

    def test_daily_backup_and_restore(self):
        self.feed.state["Arsenal"] = up()
        self.post(TIP)
        key = backup.new_key()
        made = []
        self.app.tick(T0, backup_fn=lambda: made.append(backup.make_backup(self.dir / "tips.db", self.dir / "b", key, now=T0)))
        self.app.tick(T0 + H, backup_fn=lambda: made.append("again"))
        self.assertEqual(len(made), 1)
        self.assertNotIn(b"Arsenal", made[0].read_bytes())  # encrypted at rest
        target = self.dir / "restored.db"
        backup.restore_backup(made[0], target, key)
        import sqlite3
        self.assertEqual(sqlite3.connect(target).execute("SELECT COUNT(*) FROM tips").fetchone()[0], 1)
        with self.assertRaises(Exception):
            backup.restore_backup(made[0], self.dir / "x.db", backup.new_key())

    def test_backup_rotation(self):
        key = backup.new_key()
        for i in range(5):
            backup.make_backup(self.dir / "tips.db", self.dir / "r", key, keep=3, now=T0 + i * 86400)
        self.assertEqual(len(list((self.dir / "r").glob("tips-*"))), 3)

if __name__ == "__main__":
    unittest.main()
