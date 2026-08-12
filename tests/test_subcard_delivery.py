"""Sub-card delivery policy: organization is separate from Git authority."""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))

import _subcard_api  # noqa: E402


def test_merge_back_prompt_keeps_push_forbidden():
    delivery = _subcard_api.normalize_delivery("merge_back", "origin", "ignored")
    prompt = _subcard_api.subcard_identity_prompt(
        parent_name="main", branch="worktree-child", delivery=delivery)
    assert delivery == {"mode": "merge_back", "remote": None, "branch": None}
    assert "交付方式是合回主卡" in prompt
    assert "不要 push" in prompt


def test_branch_owner_prompt_grants_only_exact_push_destination():
    delivery = _subcard_api.normalize_delivery(
        "branch-owner", "origin", "feature/hsf-heartbeat")
    prompt = _subcard_api.subcard_identity_prompt(
        parent_name="main", branch="worktree-child", delivery=delivery)
    assert "不需要合回主卡" in prompt
    assert "git push origin HEAD:feature/hsf-heartbeat" in prompt
    assert "不要 push 其它远端/分支" in prompt


def test_branch_owner_requires_explicit_target():
    try:
        _subcard_api.normalize_delivery("branch_owner", "origin", "")
    except ValueError as error:
        assert "需要填写远端和目标分支" in str(error)
    else:
        raise AssertionError("missing branch target must be rejected")


if __name__ == "__main__":
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print("  ok  ", test.__name__)
    print(f"\n{len(tests)}/{len(tests)} passed")
