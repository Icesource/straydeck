"""Resolve a parent Card's exact Codex history for an isolated child launch."""
from __future__ import annotations

from _fork_sessions import ForkError, transcript_identity


def source(parent: dict, *, agent: str, launcher: str) -> dict:
    """Use the current persisted Conversation; never guess from cwd or aliases."""
    if not parent or parent.get("deleted_at") or parent.get("work_state") != "active":
        raise ForkError("请先继续主卡，再创建继承上下文的子卡")
    if parent.get("agent") != "codex" or agent != "codex":
        raise ForkError("继承上下文的子卡目前仅支持 Codex", 400)
    if launcher != (parent.get("launcher") or "codex"):
        raise ForkError("继承上下文时须使用主卡的 Codex 命令", 400)
    conversation = next((row for row in parent.get("conversations", [])
                         if row["id"] == parent.get("current_conversation_id")), {})
    proof = transcript_identity(conversation.get("transcript_path") or "")
    if not proof or conversation.get("canonical_upstream_id") != "codex::" + proof["sid"]:
        raise ForkError("主卡尚无可继承的对话，请先在主卡完成首次输入")
    return {"parent_card_id": parent["id"],
            "source_conversation_id": conversation["id"],
            "source_session_id": proof["sid"]}


def record(store, child_id: str, origin: dict) -> None:
    """Keep provenance on the child without claiming the parent's Conversation."""
    with store.transaction() as con:
        store._event(con, "SubcardContextForkRequested", card_id=child_id,
                     payload=origin)
