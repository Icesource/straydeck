"""A sub-card is organizationally nested but keeps normal Git capabilities."""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))

import _subcard_api  # noqa: E402


def test_identity_allows_user_directed_push_without_guessing_main():
    prompt = _subcard_api.subcard_identity_prompt(
        parent_name="main", branch="worktree-child")
    assert "父子关系只用于任务组织" in prompt
    assert "用户让你推进 MR/远端分支或 push 时" in prompt
    assert "确认目标 remote/branch 后执行" in prompt
    assert "不要自行猜测或推送 main" in prompt
    assert "你自己不要 git merge / push" not in prompt


if __name__ == "__main__":
    test_identity_allows_user_directed_push_without_guessing_main()
    print("1/1 passed")
