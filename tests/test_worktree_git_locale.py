import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))

import _worktree


def test_stray_git_subprocesses_force_stable_english_diagnostics():
    env = _worktree._git_env()
    assert env["LANG"] == "C.UTF-8"
    assert env["LC_ALL"] == "C.UTF-8"
    assert "LANGUAGE" not in env


if __name__ == "__main__":
    test_stray_git_subprocesses_force_stable_english_diagnostics()
    print("1/1 passed")
