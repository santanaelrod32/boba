import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from secrets_store import ask_api_keys

def feeder(values):
    it = iter(values)
    return lambda prompt="": next(it)

class KeyTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(ask_api_keys(feeder(["12345"]), feeder([" 0123456789ABCDEF0123456789abcdef "])),
                         ("12345", "0123456789abcdef0123456789abcdef"))

    def test_ctrl_v_garbage_rejected_then_fixed(self):
        ids, hashes = feeder(["12345", "12345"]), feeder(["\x16", "0123456789abcdef0123456789abcdef"])
        self.assertEqual(ask_api_keys(ids, hashes)[0], "12345")

    def test_bad_id_and_gives_up(self):
        with self.assertRaises(SystemExit):
            ask_api_keys(feeder(["abc", "12a", ""]), feeder([]))

if __name__ == "__main__":
    unittest.main()
