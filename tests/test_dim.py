"""手动「降为闲置」overlay (用户 2026-06-22): _attach_dimmed stamps dimmed_at onto
matching cards from the overrides file, by id OR shared session (survives a
re-minted card id). The band decision (dimmed → idle, auto-expire on newer
activity, 7-day stale-needs → idle) lives in bandFor (JS, verified via the live
cockpit); this locks the Python overlay half.
"""
import importlib.util
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
_spec = importlib.util.spec_from_file_location("serve", os.path.join(REPO, "bin", "serve.py"))
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


def _mm(*cards):
    return {"workspaces": [{"initiatives": list(cards)}]}


class TestAttachDimmed(unittest.TestCase):
    def setUp(self):
        self._orig = serve._load_parked

    def tearDown(self):
        serve._load_parked = self._orig

    def _patch(self, dimmed):
        serve._load_parked = lambda: {"dimmed": dimmed}

    def test_stamps_by_id(self):
        self._patch([{"id": "card::A", "dimmed_at": "2026-06-22T00:00:00Z"}])
        mm = _mm({"id": "card::A", "sessions": ["a"]}, {"id": "card::B", "sessions": ["b"]})
        n = serve._attach_dimmed(mm)
        cards = mm["workspaces"][0]["initiatives"]
        self.assertEqual(n, 1)
        self.assertEqual(cards[0]["dimmed_at"], "2026-06-22T00:00:00Z")
        self.assertIsNone(cards[1].get("dimmed_at"))   # untouched

    def test_stamps_by_shared_session_when_id_changed(self):
        # a re-minted card id must still match via its session
        self._patch([{"id": "card::OLD", "sessions": ["s1"], "dimmed_at": "2026-06-22T00:00:00Z"}])
        mm = _mm({"id": "card::NEW", "sessions": ["s1"]})
        n = serve._attach_dimmed(mm)
        self.assertEqual(n, 1)
        self.assertEqual(mm["workspaces"][0]["initiatives"][0]["dimmed_at"], "2026-06-22T00:00:00Z")

    def test_no_entries_is_noop(self):
        self._patch([])
        mm = _mm({"id": "card::A", "sessions": ["a"]})
        self.assertEqual(serve._attach_dimmed(mm), 0)
        self.assertIsNone(mm["workspaces"][0]["initiatives"][0].get("dimmed_at"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
