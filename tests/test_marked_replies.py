"""A saved reply belongs to its Card and comes from visible transcript text."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bin"))
import _marked_replies  # noqa: E402
import _marked_reply_terminal  # noqa: E402

_spec = importlib.util.spec_from_file_location("serve_marked_replies", ROOT / "bin" / "serve.py")
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


def _write(path, rows):
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n")


def _handler(path="/"):
    handler = object.__new__(serve.Handler)
    handler.path = path
    handler._reply = lambda status, body: (status, body)
    return handler


def test_claude_groups_full_reply_and_skips_tool_output(tmp_path):
    path = tmp_path / "claude.jsonl"
    _write(path, [
        {"type": "user", "message": {"content": "走读代码"}},
        {"type": "assistant", "uuid": "a1", "message": {"content": [
            {"type": "text", "text": "先读入口"}, {"type": "tool_use", "name": "Read"}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "secret"}]}},
        {"type": "assistant", "uuid": "a2", "message": {"content": [
            {"type": "text", "text": "再读状态机"}]}},
        {"type": "user", "message": {"content": "为什么？"}},
        {"type": "assistant", "uuid": "a3", "message": {"content": [
            {"type": "text", "text": "因为状态由 SQLite 拥有"}]}},
    ])
    rows = _marked_replies.replies(path, "claude")
    assert rows == [
        {"source_index": 1, "text": "先读入口\n\n再读状态机", "question": "走读代码"},
        {"source_index": 5, "text": "因为状态由 SQLite 拥有", "question": "为什么？"},
    ]
    assert _marked_replies.questions_at_sources(path, "claude", {1, 5}) == {
        1: "走读代码", 5: "为什么？"}
    assert _marked_replies.candidates(rows, "再读 状态机") == ([rows[0]], True, 1)
    duplicate = rows + [{"source_index": 9, "text": "再读状态机，继续"}]
    matches, matched, total = _marked_replies.candidates(duplicate, "再读状态机")
    assert matched and total == 2 and [row["source_index"] for row in matches] == [9, 1]
    recent, matched, total = _marked_replies.candidates(duplicate, "终端格式与原文不同")
    assert not matched and total == 3 and recent[0]["source_index"] == 9


def test_reply_choices_page_back_to_the_first_answer():
    rows = [{"source_index": i, "text": f"reply {i}"} for i in range(30)]
    first, matched, total = _marked_replies.candidates(rows, "")
    oldest, _, _ = _marked_replies.candidates(rows, "", offset=24)
    assert not matched and total == 30
    assert [row["source_index"] for row in first] == list(range(29, 17, -1))
    assert [row["source_index"] for row in oldest] == list(range(5, -1, -1))


def test_codex_visible_messages_exclude_response_item_and_dedupe(tmp_path):
    path = tmp_path / "rollout.jsonl"
    _write(path, [
        {"type": "event_msg", "payload": {"type": "user_message", "message": "带我走读"}},
        {"type": "event_msg", "payload": {"type": "agent_message", "message": "先看入口"}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [
            {"type": "output_text", "text": "不应重复"}]}},
        {"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "AgentMessage", "content": [{"type": "Text", "text": "先看入口"}]}}},
        {"type": "event_msg", "payload": {"type": "agent_message", "message": "然后看状态"}},
    ])
    assert _marked_replies.replies(path, "codex") == [
        {"source_index": 1, "text": "先看入口\n\n然后看状态", "question": "带我走读"}]
    assert _marked_replies.questions_at_sources(path, "codex", {1}) == {1: "带我走读"}


def test_large_codex_context_is_not_decoded_and_source_lines_stay_exact(tmp_path, monkeypatch):
    path = tmp_path / "large-rollout.jsonl"
    answer = "完整回答" * 20000  # Visible replies may themselves span read chunks.
    _write(path, [
        {"timestamp": "2026-11-13", "ordinal": 0, "type": "compacted",
         "payload": {"text": "context" * 100000}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": "问题"}},
        {"type": "response_item", "payload": {"output": "tool" * 100000}},
        # A different key order must fall back to JSON, not mistake payload.type
        # for the envelope type and drop this visible reply.
        {"payload": {"type": "agent_message", "message": answer}, "type": "event_msg"},
    ])
    loads = json.loads
    parsed = []

    def visible_only(text):
        row = loads(text)
        assert row["type"] == "event_msg", "large context/tool record was decoded"
        parsed.append(row)
        return row

    monkeypatch.setattr(_marked_replies.json, "loads", visible_only)
    assert _marked_replies.replies(path, "codex") == [
        {"source_index": 3, "text": answer, "question": "问题"}]
    assert len(parsed) == 2
    assert _marked_replies.questions_at_sources(path, "codex", {3}) == {3: "问题"}


def test_reply_cache_reuses_only_unchanged_files_and_does_not_share_mutable_rows(tmp_path, monkeypatch):
    path = tmp_path / "claude.jsonl"
    _write(path, [{"type": "assistant", "message": {"content": "first"}}])
    reads = []
    read = _marked_replies._read_replies

    def counted(path, agent):
        reads.append(path)
        return read(path, agent)

    monkeypatch.setattr(_marked_replies, "_read_replies", counted)
    first = _marked_replies.replies(path, "claude")
    first[0]["text"] = "client mutation"
    assert _marked_replies.replies(path, "claude")[0]["text"] == "first"
    assert len(reads) == 1

    # An incomplete appended row must not make a later completed reply vanish.
    with path.open("a") as stream:
        stream.write('{"type":"assistant","message":{"content":"sec')
    assert _marked_replies.replies(path, "claude")[0]["text"] == "first"
    with path.open("a") as stream:
        stream.write('ond"}}\n')
    assert _marked_replies.replies(path, "claude")[0]["text"] == "first\n\nsecond"
    assert len(reads) == 3

    _write(path, [{"type": "assistant", "message": {"content": "short"}}])
    assert _marked_replies.replies(path, "claude")[0]["text"] == "short"
    stamp = path.stat()
    replacement = tmp_path / "replacement.jsonl"
    _write(replacement, [{"type": "assistant", "message": {"content": "other"}}])
    os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    replacement.replace(path)
    assert _marked_replies.replies(path, "claude")[0]["text"] == "other"
    # Even an in-place rewrite with the same size/mtime is a different input.
    _write(path, [{"type": "assistant", "message": {"content": "third"}}])
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert _marked_replies.replies(path, "claude")[0]["text"] == "third"
    path.unlink()
    import pytest
    with pytest.raises(FileNotFoundError):
        _marked_replies.replies(path, "claude")


def test_changed_during_read_is_not_cached(tmp_path, monkeypatch):
    path = tmp_path / "changing.jsonl"
    _write(path, [{"type": "assistant", "message": {"content": "old"}}])
    read = _marked_replies._read_replies

    def append_after_read(path, agent):
        rows = read(path, agent)
        _write(path, [{"type": "assistant", "message": {"content": "new"}}])
        return rows

    monkeypatch.setattr(_marked_replies, "_read_replies", append_after_read)
    assert _marked_replies.replies(path, "claude")[0]["text"] == "old"
    monkeypatch.setattr(_marked_replies, "_read_replies", read)
    assert _marked_replies.replies(path, "claude")[0]["text"] == "new"


def test_reply_cache_limits_retention_without_limiting_history(tmp_path, monkeypatch):
    monkeypatch.setattr(_marked_replies, "_CACHE_ENTRIES", 2)
    monkeypatch.setattr(_marked_replies, "_CACHE_TEXT_LIMIT", 200)
    monkeypatch.setattr(_marked_replies, "_REPLY_CACHE", _marked_replies.OrderedDict())
    read = _marked_replies._read_replies
    reads = []

    def counted(path, agent):
        reads.append(path)
        return read(path, agent)

    monkeypatch.setattr(_marked_replies, "_read_replies", counted)
    paths = [tmp_path / f"{i}.jsonl" for i in range(3)]
    for path in paths:
        _write(path, [{"type": "assistant", "message": {"content": "reply"}}])
        _marked_replies.replies(path, "claude")
    _marked_replies.replies(paths[1], "claude")
    assert len(reads) == 3
    _marked_replies.replies(paths[0], "claude")
    assert len(reads) == 4
    large = "large reply" * 100
    _write(paths[2], [{"type": "assistant", "message": {"content": large}}])
    for _ in range(2):
        assert _marked_replies.replies(paths[2], "claude")[0]["text"] == large
    assert len(reads) == 6


def test_marked_reply_http_saves_source_snapshot_across_clear(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    store = serve._control_store()
    created = store.create_card(agent="claude", idempotency_key="mark-reply",
                                launch_token="mark-token", open_tab=False)
    card_id = created["card_id"]
    path = tmp_path / "original.jsonl"
    full = "阅读顺序：\n" + "状态机、资源、界面。\n" * 180
    question = "走读\n\n" + "请保留问题中的全部内容和换行。\n" * 40 + "最后说明边界"
    preview = _marked_replies.question_preview(question)
    _write(path, [{"type": "user", "message": {"content": question}},
                  {"type": "assistant", "uuid": "reply-one", "message": {
                      "content": [{"type": "text", "text": full}]}}])
    bound = store.bind_session(sid="conversation-one", agent="claude",
                               launch_token="mark-token", transcript_path=str(path))
    conversation_id = bound["conversation_id"]
    reads = []
    read = _marked_replies._read_replies

    def counted(path, agent):
        reads.append(path)
        return read(path, agent)

    monkeypatch.setattr(_marked_replies, "_read_replies", counted)
    status, found = _handler()._marked_reply_candidates({
        "card_id": card_id, "selection": "状态机、资源、界面。"})
    assert status == 200 and found["matched"]
    assert found["total"] == 1 and found["next_offset"] is None
    assert found["reply_count"] == 1
    assert found["candidates"][0]["source_index"] == 1
    assert found["candidates"][0]["reply_number"] == 1
    assert found["candidates"][0]["question_preview"] == preview
    assert len(found["candidates"][0]["preview"]) == 500

    body = {"card_id": card_id, "conversation_id": conversation_id, "source_index": 1,
            "text": "client text must not be stored", "question_text": "forged question"}
    assert _handler()._mark_reply(body)[0] == 200
    assert _handler()._mark_reply(body)[0] == 200
    assert len(reads) == 1, "saving must reuse the unchanged transcript read by the chooser"
    saved = store.marked_replies(card_id)
    assert len(saved) == 1 and saved[0]["text"] == full
    assert saved[0]["question_preview"] == preview
    assert "question_text" not in saved[0], "list reads must stay compact"
    question_body = {"card_id": card_id, "reply_id": saved[0]["id"]}
    assert _handler()._marked_reply_question(question_body) == (
        200, {"reply_id": saved[0]["id"], "question": question})
    assert _handler()._marked_reply_question({**question_body, "card_id": "another-card"})[0] == 404

    # Marks saved before question snapshots can still show the prompt while
    # their original Conversation is readable; the GET does not write state.
    with store.transaction() as con:
        con.execute("UPDATE marked_replies SET question_preview=NULL WHERE id=?", (saved[0]["id"],))
    status, listed = _handler(f"/api/marked-replies?card_id={card_id}")._handle_marked_replies()
    assert status == 200 and listed["replies"][0]["question_preview"] == preview
    assert store.marked_replies(card_id)[0]["question_preview"] is None
    assert _handler()._mark_reply(body)[0] == 200
    assert store.marked_replies(card_id)[0]["question_preview"] == preview

    second = tmp_path / "cleared.jsonl"
    _write(second, [{"type": "user", "message": {"content": "新话题"}}])
    store.bind_session(sid="conversation-two", agent="claude", card_id=card_id,
                       source="clear", transcript_path=str(second))
    # Legacy previews expand from the original Conversation, even after /clear.
    # This read must not quietly backfill SQLite or borrow the new prompt.
    with store.transaction() as con:
        con.execute("UPDATE marked_replies SET question_text=NULL WHERE id=?", (saved[0]["id"],))
    assert _handler()._marked_reply_question(question_body)[1]["question"] == question
    assert store.marked_reply_question(card_id, saved[0]["id"])["question_text"] is None
    assert _handler()._mark_reply(body)[0] == 200
    path.unlink()
    assert store.marked_replies(card_id)[0]["question_preview"] == preview
    assert store.marked_replies(card_id)[0]["text"] == full
    store.set_work_state(card_id, "archived")
    assert store.marked_replies(card_id)[0]["text"] == full
    assert _handler()._marked_reply_question(question_body)[1]["question"] == question
    with store.transaction() as con:
        con.execute("UPDATE marked_replies SET question_text=NULL WHERE id=?", (saved[0]["id"],))
    status, missing = _handler()._marked_reply_question(question_body)
    assert status == 410 and "仅保留问题摘要" in missing["error"]
    assert _handler()._unmark_reply({"card_id": card_id,
                                     "reply_id": saved[0]["id"]}) == (200, {"removed": True})
    assert store.marked_replies(card_id) == []
    assert _handler()._marked_reply_question(question_body)[0] == 404


def test_candidate_numbers_follow_conversation_order_after_filtering(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    store = serve._control_store()
    card_id = store.create_card(agent="claude", idempotency_key="numbered-replies",
                                launch_token="numbered-token", open_tab=False)["card_id"]
    transcript = tmp_path / "numbered.jsonl"
    rows = []
    long_question = "请先确认入口 " + "中间说明 " * 50 + "最后说明资源边界"
    for number, text in enumerate(("走读步骤：入口", "解释状态", "走读步骤：资源"), start=1):
        question = long_question if number == 3 else f"问题 {number}"
        rows.extend(({"type": "user", "message": {"content": question}},
                     {"type": "assistant", "message": {"content": text}}))
    _write(transcript, rows)
    store.bind_session(sid="numbered-conversation", agent="claude",
                       launch_token="numbered-token", transcript_path=str(transcript))

    status, result = _handler()._marked_reply_candidates({
        "card_id": card_id, "selection": "走读步骤"})
    assert status == 200 and result["matched"]
    assert result["total"] == 2 and result["reply_count"] == 3
    assert [(item["reply_number"], item["preview"]) for item in result["candidates"]] == [
        (3, "走读步骤：资源"), (1, "走读步骤：入口")]
    assert result["candidates"][1]["question_preview"] == "问题 1"
    question_preview = result["candidates"][0]["question_preview"]
    assert len(question_preview) < 180
    assert question_preview.startswith("请先确认入口")
    assert " … " in question_preview
    assert question_preview.endswith("最后说明资源边界")


def test_terminal_colors_are_saved_only_for_matching_complete_reply(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    store = serve._control_store()
    card_id = store.create_card(agent="claude", idempotency_key="colored-mark",
                                launch_token="colored-token", open_tab=False)["card_id"]
    transcript = tmp_path / "colored.jsonl"
    _write(transcript, [{"type": "user", "message": {"content": "read"}},
                        {"type": "assistant", "message": {
                            "content": "## 阅读顺序\n先看入口，再看状态机。"}}])
    conversation_id = store.bind_session(
        sid="colored-sid", agent="claude", launch_token="colored-token",
        transcript_path=str(transcript))["conversation_id"]
    snapshot = {"source": "xterm-buffer", "rows": [
        [["阅读顺序", "#00ff00", "#000000", True, False, False]],
        [["先看入口，再看状态机。", "#ffcc00", "#000000", False, False, False]],
    ]}
    body = {"card_id": card_id, "conversation_id": conversation_id,
            "source_index": 1, "terminal_snapshot": snapshot}
    status, result = _handler()._mark_reply(body)
    assert status == 200
    assert result["reply"]["terminal_render_json"]
    assert "#00ff00" in store.marked_replies(card_id)[0]["terminal_render_json"]
    assert store.marked_replies(card_id)[0]["text"] == "## 阅读顺序\n先看入口，再看状态机。"
    bad = {"source": "xterm-buffer", "rows": [
        [["different terminal text", "#00ff00", "#000000", False, False, False]]
    ]}
    assert _marked_reply_terminal.verified_snapshot("## 阅读顺序\n先看入口，再看状态机。", bad) is None
    bad["rows"][0][0][1] = "red;position:fixed"
    assert _marked_reply_terminal.verified_snapshot("different terminal text", bad) is None
    bad["rows"][0][0][1] = "#ffffff"
    bad["rows"][0][0][0] = "different\x1b[31m terminal text"
    assert _marked_reply_terminal.verified_snapshot("different terminal text", bad) is None
    growing = {"source": "xterm-buffer", "rows": [
        [["先看入口", "#ffffff", "#000000", False, False, False]],
        [["先看入口，再看状态机。", "#ffcc00", "#000000", False, False, False]],
    ]}
    complete = _marked_reply_terminal.verified_snapshot("先看入口，再看状态机。", growing)
    assert complete and "#ffffff" not in complete and "#ffcc00" in complete


def test_physical_snapshot_keeps_final_table_spacing_blank_and_repeated_rows():
    reply = "## 用法\n\n| 类型 | 行为 |\n| --- | --- |\n| Order | 正常还原 |\n\n重复说明\n\n重复说明"
    def row(text, color="#ffffff"):
        return [[text.ljust(60), color, "#101418", False, False, False,
                 False, False, False, False]]
    final = [row("  用法", "#ffcc00"), row(""), row("  类型          行为"),
             row("  ─────────────────────────"), row("  Order         正常还原"),
             row(""), row("  重复说明"), row(""), row("  重复说明")]
    terminal = {"cols": 60, "fontFamily": "Menlo, monospace", "fontSize": 13,
                "lineHeight": 1.2, "letterSpacing": 0, "fontWeight": "normal",
                "fontWeightBold": "bold", "drawBoldTextInBrightColors": True,
                "minimumContrastRatio": 1,
                "theme": {"foreground": "#ffffff", "background": "#101418"}}
    candidate = {"version": 2, "source": "xterm-buffer", "terminal": terminal,
                 "rows": [row(line, "#777777") for line in reply.splitlines()]
                         + [row("用户提问的其他内容")] + final + [row("下一条问题")]
                 }
    saved = json.loads(_marked_reply_terminal.verified_snapshot(reply, candidate))
    assert saved == {"version": 2, "terminal": terminal, "rows": final}
    # A partial or discontinuous screen cannot be called an exact rendering.
    candidate["rows"] = final[:-1]
    assert _marked_reply_terminal.verified_snapshot(reply, candidate) is None
    candidate["rows"] = final[:5] + [row("无关的终端输出")] + final[5:]
    assert _marked_reply_terminal.verified_snapshot(reply, candidate) is None
    candidate["rows"] = final
    terminal["fontSize"] = 1000000
    assert _marked_reply_terminal.verified_snapshot(reply, candidate) is None
    terminal["fontSize"] = 13
    final[0][0][1] = "red;position:fixed"
    assert _marked_reply_terminal.verified_snapshot(reply, candidate) is None


def test_physical_snapshot_retains_table_outer_rules_and_displayed_link_label():
    reply = "| 内容 |\n| --- |\n| [查看完整说明](https://example.com/doc) |"
    def row(text):
        return [[text, "#ffffff", "#000000", False, False, False,
                 False, False, False, False]]
    rows = [row("┌────────────┐"), row("│ 内容       │"), row("├────────────┤"),
            row("│ 查看完整说明 │"), row("└────────────┘")]
    candidate = {"version": 2, "source": "xterm-buffer", "rows": rows,
                 "terminal": {"cols": 40, "theme": {
                     "foreground": "#ffffff", "background": "#000000"}}}
    assert json.loads(_marked_reply_terminal.verified_snapshot(reply, candidate))["rows"] == rows


def test_delete_tombstone_removes_saved_reply_bytes(tmp_path):
    from _control_plane import Store

    store = Store(tmp_path / "control-plane.sqlite")
    card_id = store.create_card(agent="claude", idempotency_key="delete-mark",
                                launch_token="delete-mark-token", open_tab=False)["card_id"]
    transcript = tmp_path / "reply.jsonl"
    _write(transcript, [{"type": "user", "message": {"content": "hi"}},
                        {"type": "assistant", "message": {"content": "keep this"}}])
    conversation_id = store.bind_session(
        sid="delete-mark-sid", agent="claude", launch_token="delete-mark-token",
        transcript_path=str(transcript))["conversation_id"]
    store.save_marked_reply(card_id, conversation_id, 1, "keep this")
    store.set_work_state(card_id, "deleted")
    with store.connection() as con:
        assert con.execute("SELECT count(*) FROM marked_replies WHERE card_id=?",
                           (card_id,)).fetchone()[0] == 0


def test_schema_13_requires_serve_migration_for_marked_replies(tmp_path):
    from _control_plane import ControlPlaneError, Store, SCHEMA_VERSION

    store = Store(tmp_path / "control-plane.sqlite")
    store.initialize(allow_migrate=True)
    with store.transaction() as con:
        con.execute("DROP TABLE marked_replies")
        con.execute("PRAGMA user_version=13")
    try:
        store.initialize()
    except ControlPlaneError:
        pass
    else:
        assert False, "ordinary hooks must not migrate production schema"
    store.initialize(allow_migrate=True)
    with store.connection() as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert con.execute("SELECT count(*) FROM marked_replies").fetchone()[0] == 0


def test_schema_21_preserves_legacy_marks_and_gates_full_question_migration(tmp_path):
    import pytest
    from _control_plane import ControlPlaneError, Store, SCHEMA_VERSION

    store = Store(tmp_path / "control-plane.sqlite")
    store.initialize(allow_migrate=True)
    card = store.create_card(agent="claude", idempotency_key="legacy-question", launch_token="old-mark")
    path = tmp_path / "old.jsonl"
    _write(path, [{"type": "user", "message": {"content": "the original question"}},
                  {"type": "assistant", "message": {"content": "saved answer"}}])
    conversation = store.bind_session(sid="old-question", agent="claude", launch_token="old-mark",
                                      transcript_path=str(path))
    saved = store.save_marked_reply(card["card_id"], conversation["conversation_id"], 1,
                                    "saved answer", question_preview="only a preview")
    assert saved
    with store.transaction() as con:
        con.execute("ALTER TABLE marked_replies DROP COLUMN question_text")
        con.execute("PRAGMA user_version=21")
    with pytest.raises(ControlPlaneError, match="explicit migration"):
        store.initialize()
    store.initialize(allow_migrate=True)
    store.initialize(allow_migrate=True)  # Startup is idempotent.
    assert store.marked_replies(card["card_id"])[0]["text"] == "saved answer"
    assert store.marked_replies(card["card_id"])[0]["question_preview"] == "only a preview"
    assert store.marked_reply_question(card["card_id"], saved["id"])["question_text"] is None
    with store.connection() as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


def test_schema_15_adds_question_snapshot_only_at_serve_migration(tmp_path):
    from _control_plane import ControlPlaneError, Store, SCHEMA_VERSION

    store = Store(tmp_path / "control-plane.sqlite")
    store.initialize(allow_migrate=True)
    with store.transaction() as con:
        con.execute("DROP TABLE marked_replies")
        con.execute("""CREATE TABLE marked_replies (
            id TEXT PRIMARY KEY, card_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
            source_index INTEGER NOT NULL, text TEXT NOT NULL,
            terminal_render_json TEXT, created_at TEXT NOT NULL,
            UNIQUE(card_id, conversation_id, source_index))""")
        con.execute("PRAGMA user_version=15")
    try:
        store.initialize()
    except ControlPlaneError:
        pass
    else:
        assert False, "ordinary hooks must not migrate the question column"
    store.initialize(allow_migrate=True)
    with store.connection() as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert "question_preview" in {row["name"] for row in con.execute(
            "PRAGMA table_info(marked_replies)")}


def test_existing_marks_survive_terminal_render_column_migration(tmp_path):
    from _control_plane import ControlPlaneError, Store

    store = Store(tmp_path / "control-plane.sqlite")
    store.initialize(allow_migrate=True)
    with store.transaction() as con:
        con.execute("ALTER TABLE marked_replies DROP COLUMN terminal_render_json")
        con.execute("PRAGMA user_version=14")
    try:
        store.initialize()
    except ControlPlaneError:
        pass
    else:
        assert False, "ordinary hook must not migrate a live database"
    store.initialize(allow_migrate=True)
    with store.connection() as con:
        columns = {row[1] for row in con.execute("PRAGMA table_info(marked_replies)")}
        assert "terminal_render_json" in columns
