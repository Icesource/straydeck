"""A child inherits only the parent's current owned Conversation."""
import json

import pytest

from _subcard_fork import source, ForkError


@pytest.fixture
def parent(tmp_path):
    sid = "12345678-1234-4234-8234-123456789abc"
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text(json.dumps({"type": "session_meta", "payload": {"id": sid}}) + "\n")
    return {"id": "parent", "agent": "codex", "launcher": "codex", "work_state": "active",
            "current_conversation_id": "current", "current_session_id": "resumed-alias",
            "conversations": [{"id": "old", "transcript_path": "/absent"},
                              {"id": "current", "transcript_path": str(rollout),
                               "canonical_upstream_id": "codex::" + sid}]}


def test_resumed_parent_uses_current_canonical_rollout(parent):
    origin = source(parent, agent="codex", launcher="codex")
    assert origin == {"parent_card_id": "parent", "source_conversation_id": "current",
                      "source_session_id": "12345678-1234-4234-8234-123456789abc"}


@pytest.mark.parametrize('changes', [
    {"deleted_at": "now"}, {"work_state": "snoozed"}, {"agent": "claude"},
    {"current_conversation_id": None}, {"current_conversation_id": "old"},
    {"launcher": "codex-home"},
])
def test_invalid_source_never_falls_back_to_old_or_blank_history(parent, changes):
    with pytest.raises(ForkError):
        source({**parent, **changes}, agent="codex", launcher="codex")


def test_rollout_from_another_conversation_is_rejected(parent):
    parent['conversations'][-1]['canonical_upstream_id'] = 'codex::another-session'
    with pytest.raises(ForkError):
        source(parent, agent="codex", launcher="codex")
