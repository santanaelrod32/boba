import logging, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from storage import Store
from logutil import RedactFilter

H = 3600

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "t.db")
        self.s = Store(self.path)

    def test_new_then_unchanged(self):
        self.assertEqual(self.s.record(1, "A", 10, "Real Madrid win @1.85", posted_at=1000), "new")
        self.assertEqual(self.s.record(1, "A", 10, "Real Madrid win @1.85", posted_at=1000), "unchanged")
        self.assertEqual(self.s.count(), 1)

    def test_edit_updates_same_row(self):
        self.s.record(1, "A", 10, "Over 2.5 @1.90", posted_at=1000)
        self.assertEqual(self.s.record(1, "A", 10, "Over 2.5 @1.95", posted_at=1000), "edited")
        self.assertEqual(self.s.count(), 1)

    def test_whitespace_or_case_change_is_not_edit(self):
        self.s.record(1, "A", 10, "Over 2.5  @1.90", posted_at=1000)
        self.assertEqual(self.s.record(1, "A", 10, "over 2.5 @1.90 ", posted_at=1000), "unchanged")

    def test_image_change_is_edit(self):
        self.s.record(1, "A", 10, "", image_digest="aaa", posted_at=1000)
        self.assertEqual(self.s.record(1, "A", 10, "", image_digest="bbb", posted_at=1000), "edited")

    def test_repost_inside_window(self):
        self.s.record(1, "A", 10, "BTTS yes @1.70", posted_at=1000)
        self.assertEqual(self.s.record(1, "A", 11, "BTTS yes @1.70", posted_at=1000 + 5 * H), "repost")
        self.assertEqual(self.s.count("duplicate_of IS NULL"), 1)

    def test_same_text_outside_window_is_new(self):
        self.s.record(1, "A", 10, "BTTS yes @1.70", posted_at=1000)
        self.assertEqual(self.s.record(1, "A", 12, "BTTS yes @1.70", posted_at=1000 + 72 * H), "new")

    def test_same_text_other_channel_is_new(self):
        self.s.record(1, "A", 10, "BTTS yes @1.70", posted_at=1000)
        self.assertEqual(self.s.record(2, "B", 10, "BTTS yes @1.70", posted_at=1000), "new")

    def test_survives_restart(self):
        self.s.record(1, "A", 10, "Under 3.5 @1.60", posted_at=1000)
        self.s.close()
        s2 = Store(self.path)
        self.assertEqual(s2.record(1, "A", 10, "Under 3.5 @1.60", posted_at=1000), "unchanged")
        self.assertEqual(s2.db.execute("SELECT COUNT(*) FROM history").fetchone()[0], 1)

class RedactTests(unittest.TestCase):
    def test_masks_secret_and_phone(self):
        rec = logging.LogRecord("t", 20, "", 0, "hash %s phone %s", ("0123456789abcdef", "+375 29 123 45 67"), None)
        RedactFilter(["0123456789abcdef"]).filter(rec)
        self.assertNotIn("0123456789abcdef", rec.getMessage())
        self.assertNotIn("123 45 67", rec.getMessage())

    def test_odds_not_masked(self):
        rec = logging.LogRecord("t", 20, "", 0, "odds 1.85 post 4521", (), None)
        RedactFilter([]).filter(rec)
        self.assertEqual(rec.getMessage(), "odds 1.85 post 4521")

if __name__ == "__main__":
    unittest.main()
