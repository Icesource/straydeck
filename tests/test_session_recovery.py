from __future__ import annotations

import json
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
import _session_recovery as recovery


def rollout(path: Path, sid: str, cwd: str, timestamp: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "type": "session_meta",
        "payload": {"id": sid, "cwd": cwd, "timestamp": timestamp},
    }) + "\n")
    return path


def test_unique_same_cwd_launch_window_candidate_is_recoverable(tmp_path):
    wanted = rollout(
        tmp_path / "rollout-wanted.jsonl", "sid-wanted", str(tmp_path / "repo"),
        "2026-07-24T02:00:03Z",
    )
    other = rollout(
        tmp_path / "rollout-other.jsonl", "sid-other", str(tmp_path / "other"),
        "2026-07-24T02:00:04Z",
    )
    result = recovery.unique_codex_candidate(
        [wanted, other], cwd=str(tmp_path / "repo"),
        launch_started_at="2026-07-24T02:00:00Z",
        now_epoch=1784858460,
    )
    assert result.status == "unique"
    assert result.candidate.sid == "sid-wanted"


def test_claimed_old_and_out_of_window_rollouts_are_ignored(tmp_path):
    claimed = rollout(
        tmp_path / "claimed.jsonl", "sid-claimed", str(tmp_path / "repo"),
        "2026-07-24T02:00:03Z",
    )
    late = rollout(
        tmp_path / "late.jsonl", "sid-late", str(tmp_path / "repo"),
        "2026-07-24T02:03:00Z",
    )
    result = recovery.unique_codex_candidate(
        [claimed, late], cwd=str(tmp_path / "repo"),
        launch_started_at="2026-07-24T02:00:00Z",
        claimed_sids={"sid-claimed"}, now_epoch=1784858460,
    )
    assert result.status == "none"


def test_multiple_matching_rollouts_remain_explicitly_ambiguous(tmp_path):
    paths = [
        rollout(
            tmp_path / f"{sid}.jsonl", sid, str(tmp_path / "repo"),
            f"2026-07-24T02:00:0{index}Z",
        )
        for index, sid in enumerate(("sid-a", "sid-b"), start=2)
    ]
    result = recovery.unique_codex_candidate(
        paths, cwd=str(tmp_path / "repo"),
        launch_started_at="2026-07-24T02:00:00Z",
        now_epoch=1784858460,
    )
    assert result.status == "ambiguous"
    assert result.candidate is None
    assert result.candidate_sids == ("sid-a", "sid-b")
