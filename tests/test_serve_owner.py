import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import _serve_owner


@unittest.skipIf(_serve_owner.fcntl is None, "serve ownership requires POSIX flock")
class TestServeOwner(unittest.TestCase):
    def test_same_cache_rejects_second_live_owner(self):
        with tempfile.TemporaryDirectory() as raw:
            cache = Path(raw)
            first = _serve_owner.acquire(cache)
            try:
                self.assertTrue(first.owned_by_current_process())
                with self.assertRaises(_serve_owner.ServeOwnerBusy):
                    _serve_owner.acquire(cache)
                identity = json.loads(first.path.read_text())
                self.assertEqual(identity["pid"], os.getpid())
                self.assertEqual(identity["cache_dir"], str(cache.resolve()))
            finally:
                first.close()

    def test_released_cache_can_be_owned_again(self):
        with tempfile.TemporaryDirectory() as raw:
            cache = Path(raw)
            first = _serve_owner.acquire(cache)
            first.close()
            self.assertFalse(first.owned_by_current_process())
            second = _serve_owner.acquire(cache)
            second.close()

    def test_different_cache_directories_are_independent(self):
        with tempfile.TemporaryDirectory() as left, tempfile.TemporaryDirectory() as right:
            first = _serve_owner.acquire(Path(left))
            second = _serve_owner.acquire(Path(right))
            first.close()
            second.close()
