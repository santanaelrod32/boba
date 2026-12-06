import hashlib, logging, os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import App

T0 = 1795000000
TIP = "Premier League ⚽\nArsenal vs Chelsea 18.11 20:45\nOver 2.5 @1.90\nStake 3%"
CHANNEL_ID = -1001234567890
CHANNEL_NAME = "Chan A"
MISS_DETAIL = "Не удалось однозначно найти матч SofaScore по обеим командам и дате."
ALERT_PREFIX = "⚠️ Не удалось найти матч на SofaScore в канале Chan A."


class FakeBot:
    def __init__(self, responses=()):
        self.sent = []
        self.responses = list(responses)

    def send(self, text, markup=None):
        self.sent.append(text)
        return self.responses.pop(0) if self.responses else None


class MatchAlertTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(tempfile.mkdtemp())
        self.db_path = self.directory / "tips.db"
        self.bot = FakeBot()
        self.lookup_patch = patch("app.sports.lookup_sofascore", return_value={
            "status": "unresolved", "detail": MISS_DETAIL, "source": None, "checked_at": T0,
        })
        self.lookup = self.lookup_patch.start()
        self.addCleanup(self.lookup_patch.stop)
        self.app = self.make_app()
        self.addCleanup(self.app.store.close)

    def make_app(self):
        return App({"timezone": "Europe/Minsk"}, logging.getLogger("match-alert-test"), self.bot,
                   self.db_path, ocr_fn=lambda _: (TIP, None))

    def post(self, msg_id=7, *, caption="", startup=False, now=T0):
        return self.app.handle_post(CHANNEL_ID, CHANNEL_NAME, msg_id, caption, "photo.jpg",
                                    hashlib.sha256(TIP.encode()).hexdigest(), T0,
                                    now=now, startup=startup)

    def alert_messages(self):
        return [message for message in self.bot.sent if message.startswith(ALERT_PREFIX)]

    def test_terminal_miss_alert_is_deduplicated_across_restart_edit_and_repost(self):
        self.post()
        self.assertEqual(len(self.alert_messages()), 1)
        self.assertIn("https://t.me/c/1234567890/7", self.alert_messages()[0])
        self.assertEqual(self.lookup.call_count, 1)

        self.app.store.close()
        self.app = self.make_app()
        self.post(startup=True, now=T0 + 3600)
        self.post(caption="Edited caption", now=T0 + 7200)
        self.post(msg_id=8, caption="Edited caption", now=T0 + 7200)

        self.assertEqual(len(self.alert_messages()), 1)
        self.assertEqual(self.lookup.call_count, 1)

    def test_failed_delivery_retries_alert_without_repeating_lookup(self):
        self.bot.responses = [{"ok": False}]
        self.post()
        self.assertEqual(self.app.store.db.execute("SELECT stage FROM messages").fetchone()[0], "retry")
        self.assertEqual(len(self.alert_messages()), 1)
        self.assertEqual(self.lookup.call_count, 1)

        self.post(startup=True, now=T0 + 3600)
        self.assertEqual(len(self.alert_messages()), 2)
        self.assertEqual(self.lookup.call_count, 1)
        self.assertEqual(self.app.store.db.execute("SELECT stage FROM messages").fetchone()[0], "processed")

        self.post(startup=True, now=T0 + 7200)
        self.assertEqual(len(self.alert_messages()), 2)

    def test_retryable_unknown_does_not_send_terminal_miss_alert(self):
        self.lookup.return_value = {
            "status": "Unknown", "detail": "Временный сбой поиска.", "source": None, "checked_at": T0,
        }
        self.post()
        self.assertEqual(self.alert_messages(), [])
        self.assertEqual(self.lookup.call_count, 1)

    def test_result_check_alerts_when_lookup_becomes_unresolved(self):
        miss = self.lookup.return_value
        self.lookup.return_value = {"status": "Unknown", "source": None, "checked_at": T0}
        _, [tip_id] = self.post()
        self.lookup.return_value = miss
        self.app.run_result_check(tip_id, T0 + 3600)
        self.app.run_result_check(tip_id, T0 + 7200)
        self.assertEqual(len(self.alert_messages()), 1)
        self.assertEqual(self.lookup.call_count, 2)


if __name__ == "__main__":
    unittest.main()
