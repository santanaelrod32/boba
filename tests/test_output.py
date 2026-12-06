import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from translate import detect_lang, machine_translate, market_ru
from ocr import rebuild
from notify import format_ocr_failure, format_pending, format_sofascore_failure, format_tip, format_result, post_link

class OutputTests(unittest.TestCase):
    def test_pending_message_escapes_and_limits_names_and_uses_status_without_a_start(self):
        text = format_pending({"home": "<" * 500, "away": "B & C"}, "VIP <tips>", {"status": "Live"}, 3600, "UTC")
        self.assertIn(f"{'&lt;' * 120}… — B &amp; C. Канал: VIP &lt;tips&gt;.", text)
        self.assertIn("Начало: 🔴 Идёт (лайв). Проверка запланирована на 01.01.1970 01:00.", text)

    def test_ocr_failure_message_format(self):
        self.assertEqual(
            format_ocr_failure("VIP <Ставки> & новости", 42, post_link(-1001234567890, 42, username="vip_tips")),
            '⚠️ Не удалось распознать прогноз в канале VIP &lt;Ставки&gt; &amp; новости. Пост №42. '
            'Ссылка: <a href="https://t.me/vip_tips/42">https://t.me/vip_tips/42</a>',
        )
        self.assertEqual(post_link(-1001234567890, 42), "https://t.me/c/1234567890/42")
        self.assertEqual(post_link(1234567890, 42, is_channel=True), "https://t.me/c/1234567890/42")
        self.assertEqual(
            format_ocr_failure("Личный чат", 42, post_link(-123456, 42)),
            "⚠️ Не удалось распознать прогноз в канале Личный чат. Пост №42.",
        )

    def test_sofascore_failure_message_format(self):
        self.assertEqual(
            format_sofascore_failure("VIP <Ставки> & новости", 42,
                                     post_link(-1001234567890, 42, username="vip_tips")),
            '⚠️ Не удалось найти матч на SofaScore в канале VIP &lt;Ставки&gt; &amp; новости. Пост №42. '
            'Ссылка: <a href="https://t.me/vip_tips/42">https://t.me/vip_tips/42</a>',
        )
        self.assertEqual(
            format_sofascore_failure("Личный чат", 42, post_link(-123456, 42)),
            "⚠️ Не удалось найти матч на SofaScore в канале Личный чат. Пост №42.",
        )

    def test_lang(self):
        self.assertEqual(detect_lang("\u041f1 \u043a\u0444 1.85"), "ru")
        self.assertEqual(detect_lang("\u041f\u0435\u0440\u0435\u043c\u043e\u0433\u0430 \u0457"), "uk")
        self.assertEqual(detect_lang("Over 2.5", "es"), "es")

    def test_translation_falls_back_honestly(self):
        txt, note = machine_translate("Over 2.5 goals", "en")
        self.assertIsNone(txt)  # Argos is not installed in the test sandbox
        self.assertIn("\u043d\u0435\u0434\u043e\u0441\u0442\u0443\u043f\u0435\u043d", note)

    def test_market_ru(self):
        self.assertEqual(market_ru({"type": "total", "side": "over", "line": 2.5}), "\u0422\u043e\u0442\u0430\u043b \u0431\u043e\u043b\u044c\u0448\u0435 2.5 (\u0422\u0411 2.5)")
        self.assertIn("\u041f1", market_ru({"type": "1x2", "side": "home"}, "Arsenal", "Chelsea"))
        self.assertIn("-1.5", market_ru({"type": "handicap", "side": "home", "line": -1.5}, "A", "B"))

    def test_ocr_low_confidence_becomes_unknown(self):
        d = {"text": ["Napoli", "vs", "Roma", "Over", "2.5", "@1.9O"], "conf": [95, 90, 93, 88, 91, 41],
             "block_num": [1] * 6, "par_num": [1] * 6, "line_num": [1, 1, 1, 2, 2, 2]}
        self.assertEqual(rebuild(d), "Napoli vs Roma\nOver 2.5 [?]")

    def test_tip_uses_saved_fixture_without_guessing_odds(self):
        t = {"event": "Arsenal — Chelsea", "event_time": 1795000000, "time_assumed": True,
             "sofa_fixtures": [{"sport": "football", "start": 1795023900}],
             "missing": ["sport", "event_time", "odds"]}
        msg = format_tip(t, "Channel", {"status": "Unknown", "odds": 1.50}, "Europe/Minsk")
        self.assertIn("Футбол", msg)
        self.assertIn("Начало: 18.11.2026 20:45", msg)
        self.assertIn("Не распознано: коэффициент", msg)
        self.assertNotIn("1.5", msg)

    def test_tip_message(self):
        t = {"sport": "football", "event": "Arsenal \u2014 Chelsea", "home": "Arsenal", "away": "Chelsea",
             "market": {"type": "total", "side": "over", "line": 2.5, "period": None}, "odds": 1.9, "stake": "3%",
             "event_time": 1795034700, "time_assumed": False, "missing": [], "is_acca": False, "legs": [],
             "original_text": "Arsenal vs Chelsea <b> Over 2.5 @1.90 join t.me/secretchan https://x.y/z"}
        msg = format_tip(t, "Channel A", {"status": "Upcoming", "checked_at": 1795000000, "source": "ESPN soccer/eng.1"},
                         "Europe/Minsk", "\u0410\u0440\u0441\u0435\u043d\u0430\u043b \u2014 \u0427\u0435\u043b\u0441\u0438", "Argos", stats_text="stats")
        for part in ("Channel A", "\u0422\u0411 2.5", "1.9", "3%", "\u041f\u0440\u0435\u0434\u0441\u0442\u043e\u0438\u0442", "18.11.2026"):
            self.assertIn(part, msg)
        self.assertTrue(msg.startswith("Match found (Upcoming): Arsenal vs Chelsea at "))
        self.assertIn("Waiting for result.", msg)
        self.assertNotIn("t.me", msg); self.assertNotIn("https", msg); self.assertNotIn("<b> Over", msg)
        self.assertLessEqual(len(msg), 4000)

    def test_result_message(self):
        t = {"event": "A \u2014 B", "market": {"type": "1x2", "side": "home"}, "home": "A", "away": "B"}
        msg = format_result(t, "C", "win", "", {"home": "A", "away": "B", "home_score": 2, "away_score": 0,
                                               "source": "ESPN", "checked_at": 1795000000}, "Europe/Minsk", "s")
        self.assertIn("2:0", msg); self.assertIn("ESPN", msg)

if __name__ == "__main__":
    unittest.main()
