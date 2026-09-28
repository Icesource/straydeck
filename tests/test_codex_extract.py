"""DD-045 Phase 2 — codex rollout → SessionSummary."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))

import _codex_extract as cx  # noqa: E402
import extract as extract_mod  # noqa: E402


def _write_rollout(tmp_path, lines):
    f = tmp_path / "rollout-2026-07-13T00-00-00-019f-aaaa-bbbb-cccc-dddd.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in lines))
    return f


# --------------------------------------------------------------------------- #
# apply_patch path extraction (the DD-045 §2.7 grammar)
# --------------------------------------------------------------------------- #

def test_edited_files_from_patch_all_markers():
    patch = (
        "*** Begin Patch\n"
        "*** Add File: a/new.py\n+x = 1\n"
        "*** Update File: b/old.py\n@@\n-y\n+z\n"
        "*** Delete File: c/gone.py\n"
        "*** Update File: d/src.py\n*** Move to: d/dst.py\n@@\n+q\n"
        "*** End Patch\n"
    )
    assert cx.edited_files_from_patch(patch) == [
        "a/new.py", "b/old.py", "c/gone.py", "d/src.py", "d/dst.py",
    ]


def test_edited_files_dedup_and_empty():
    assert cx.edited_files_from_patch("") == []
    assert cx.edited_files_from_patch("no markers here") == []
    assert cx.edited_files_from_patch(
        "*** Add File: x\n*** Add File: x\n") == ["x"]


def test_edited_files_from_exec_wrapped_patch():
    js = ('const patch = "*** Begin Patch\\n*** Update File: docs/guide.md\\n'
          '@@\\n-old\\n+new\\n*** Move to: docs/manual.md\\n*** End Patch"; '
          'text(await tools.apply_patch(patch));')
    assert cx.edited_files_from_exec(js) == ["docs/guide.md", "docs/manual.md"]


def test_mentioned_files_from_user_and_agent_text():
    text = (
        "请查看 docs/resource-intelligence-experience.md 和普通名词。\n"
        "完成：`/workspace/sandbox/prototypes/resource-intelligence-experience.html`。\n"
        "同一路径 docs/resource-intelligence-experience.md 不重复。"
    )
    assert cx.mentioned_files_from_text(text) == [
        "docs/resource-intelligence-experience.md",
        "/workspace/sandbox/prototypes/resource-intelligence-experience.html",
    ]


# --------------------------------------------------------------------------- #
# full rollout parse (synthetic, mirrors the real schema)
# --------------------------------------------------------------------------- #

def test_summarize_rollout_core_fields(tmp_path):
    f = _write_rollout(tmp_path, [
        {"type": "session_meta", "timestamp": "2026-07-13T00:00:00Z",
         "payload": {"id": "SID-1", "cwd": "/work", "timestamp": "2026-07-13T00:00:00Z"}},
        {"type": "event_msg", "timestamp": "2026-07-13T00:00:01Z",
         "payload": {"type": "user_message", "message": "do the thing"}},
        {"type": "response_item", "timestamp": "2026-07-13T00:00:02Z",
         "payload": {"type": "function_call", "name": "shell_command",
                     "arguments": '{"command":"ls"}'}},
        {"type": "response_item", "timestamp": "2026-07-13T00:00:03Z",
         "payload": {"type": "custom_tool_call", "name": "apply_patch",
                     "input": "*** Begin Patch\n*** Add File: f.py\n+1\n*** End Patch"}},
        {"type": "event_msg", "timestamp": "2026-07-13T00:00:04Z",
         "payload": {"type": "agent_message", "message": "done."}},
    ])
    s = cx.summarize_rollout(f)
    assert s["session_id"] == "SID-1"
    assert s["cwd"] == "/work"
    assert s["started_at"] == "2026-07-13T00:00:00Z"
    assert s["last_activity_at"] == "2026-07-13T00:00:04Z"
    assert s["user_message_count"] == 1
    assert s["first_user_prompt"] == "do the thing"
    assert s["last_assistant_summary"] == "done."
    assert s["tools_used"] == ["shell_command", "apply_patch"]
    assert s["edited_files"] == ["f.py"]
    assert s["mentioned_files"] == []
    # These remain empty without their corresponding structured events.
    assert s["task_events"] == [] and s["sent_files"] == [] and s["recap"] is None
    assert s["is_automation"] is False


def test_summarize_current_item_completed_messages_and_ignores_injected_context(tmp_path):
    f = _write_rollout(tmp_path, [
        {"type": "session_meta", "timestamp": "2026-08-12T00:00:00Z",
         "payload": {"id": "SID-CURRENT", "cwd": "/work"}},
        # Current Codex persists injected repository context as a user-role
        # response item. It is not a human turn and must not name the Card.
        {"type": "response_item", "timestamp": "2026-08-12T00:00:01Z",
         "payload": {"type": "message", "role": "user", "content": [
             {"type": "input_text", "text": "# AGENTS.md instructions"}
         ]}},
        {"type": "event_msg", "timestamp": "2026-08-12T00:00:02Z",
         "payload": {"type": "item_completed", "item": {
             "type": "UserMessage", "content": [
                 {"type": "text", "text": "修复嵌套泛型 Mock"}
             ]}}},
        {"type": "event_msg", "timestamp": "2026-08-12T00:00:03Z",
         "payload": {"type": "item_completed", "item": {
             "type": "AgentMessage", "phase": "final", "content": [
                 {"type": "Text", "text": "已定位类型擦除边界。"}
             ]}}},
    ])

    summary = cx.summarize_rollout(f)
    assert summary["message_count"] == 2
    assert summary["user_message_count"] == 1
    assert summary["first_user_prompt"] == "修复嵌套泛型 Mock"
    assert summary["last_assistant_summary"] == "已定位类型擦除边界。"
    assert cx.turns_from_rollout(f) == [
        ("user", "2026-08-12T00:00:02Z", "修复嵌套泛型 Mock"),
        ("assistant", "2026-08-12T00:00:03Z", "已定位类型擦除边界。"),
    ]


def test_summarize_deduplicates_transition_rollout_with_both_message_events(tmp_path):
    f = _write_rollout(tmp_path, [
        {"type": "event_msg", "timestamp": "2026-08-12T00:00:01.000Z",
         "payload": {"type": "user_message", "message": "same prompt"}},
        {"type": "event_msg", "timestamp": "2026-08-12T00:00:01.001Z",
         "payload": {"type": "item_completed", "item": {
             "type": "UserMessage", "content": [
                 {"type": "text", "text": "same prompt"}
             ]}}},
        # The same words later are a legitimate second user turn.
        {"type": "event_msg", "timestamp": "2026-08-12T00:10:00Z",
         "payload": {"type": "item_completed", "item": {
             "type": "UserMessage", "content": [
                 {"type": "text", "text": "same prompt"}
             ]}}},
    ])

    summary = cx.summarize_rollout(f)
    assert summary["user_message_count"] == 2
    assert summary["recent_user_prompts"] == ["same prompt", "same prompt"]


def test_summarize_rollout_exec_apply_patch(tmp_path):
    f = _write_rollout(tmp_path, [{
        "type": "response_item", "payload": {
            "type": "custom_tool_call", "name": "exec",
            "input": 'const patch = "*** Begin Patch\\n*** Add File: design/demo.html\\n+x\\n*** End Patch";'
        }
    }])
    assert cx.summarize_rollout(f)["edited_files"] == ["design/demo.html"]


def test_summarize_rollout_keeps_existing_files_named_in_final_answer(tmp_path):
    f = _write_rollout(tmp_path, [
        {"type": "event_msg", "payload": {"type": "user_message",
         "message": "阅读 docs/guide.md"}},
        {"type": "event_msg", "payload": {"type": "agent_message",
         "message": "完成：`/work/prototypes/demo.html`"}},
    ])
    assert cx.summarize_rollout(f)["mentioned_files"] == [
        "docs/guide.md", "/work/prototypes/demo.html",
    ]


def test_summarize_rollout_collects_completed_generated_image(tmp_path):
    image_path = "/Users/test/.codex/generated_images/SID-1/exec-image.png"
    f = _write_rollout(tmp_path, [
        {"type": "session_meta", "payload": {"id": "SID-1"}},
        {"type": "event_msg", "timestamp": "2026-08-04T09:32:18Z",
         "payload": {"type": "image_generation_end", "status": "completed",
                     "saved_path": image_path,
                     "revised_prompt": "wide pixel art\nwith a campfire",
                     "result": "base64-is-not-a-path"}},
    ])
    assert cx.summarize_rollout(f)["sent_files"] == [{
        "paths": [image_path],
        "caption": "wide pixel art with a campfire",
        "status": "normal",
        "at": "2026-08-04T09:32:18Z",
    }]


def test_summarize_rollout_does_not_guess_sent_files_from_text_or_failed_events(tmp_path):
    f = _write_rollout(tmp_path, [
        {"type": "event_msg", "payload": {"type": "agent_message",
         "message": "An ordinary mentioned file: /work/reference.png"}},
        {"type": "event_msg", "payload": {"type": "image_generation_end",
         "status": "failed", "saved_path": "/work/failed.png"}},
        {"type": "event_msg", "payload": {"type": "image_generation_end",
         "status": "completed", "saved_path": "/work/not-an-image.txt"}},
    ])
    summary = cx.summarize_rollout(f)
    assert summary["mentioned_files"] == ["/work/reference.png"]
    assert summary["sent_files"] == []


def test_process_codex_file_rebuilds_unchanged_legacy_summary_once(tmp_path, monkeypatch):
    image_path = tmp_path / "generated.png"
    image_path.write_bytes(b"\x89PNG\r\n\x1a\n")
    rollout = _write_rollout(tmp_path, [
        {"type": "session_meta", "payload": {"id": "SID-BACKFILL"}},
        {"type": "event_msg", "payload": {"type": "image_generation_end",
         "status": "completed", "saved_path": str(image_path)}},
    ])
    stat = rollout.stat()
    state = {str(rollout): {
        "mtime": stat.st_mtime, "size": stat.st_size, "offset": stat.st_size,
        "summary_version": 2,
    }}
    sessions = tmp_path / "sessions"
    monkeypatch.setattr(extract_mod, "SESSIONS_DIR", sessions)

    assert extract_mod.process_codex_file(rollout, state) is True
    saved = json.loads((sessions / "SID-BACKFILL.json").read_text())
    assert saved["sent_files"][0]["paths"] == [str(image_path)]
    assert state[str(rollout)]["summary_version"] == extract_mod._CODEX_SUMMARY_VERSION
    assert extract_mod.process_codex_file(rollout, state) is False


def test_process_codex_file_reads_only_appended_records(tmp_path, monkeypatch):
    rollout = _write_rollout(tmp_path, [
        {"type": "session_meta", "payload": {"id": "SID-INCREMENTAL", "cwd": "/work"}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": "first"}},
    ])
    sessions = tmp_path / "sessions"
    monkeypatch.setattr(extract_mod, "SESSIONS_DIR", sessions)
    state = {}
    assert extract_mod.process_codex_file(rollout, state) is True
    first_offset = state[str(rollout)]["offset"]

    with rollout.open("a") as stream:
        stream.write("\n" + json.dumps({
            "type": "event_msg",
            "payload": {"type": "agent_message", "message": "second"},
        }))

    seen = []
    original = cx.apply_rollout_record

    def record(accumulator, row, record_index):
        seen.append((row.get("type"), record_index))
        return original(accumulator, row, record_index)

    monkeypatch.setattr(cx, "apply_rollout_record", record)
    assert extract_mod.process_codex_file(rollout, state) is True
    # The inserted separator is a real blank JSONL record position; only the
    # one appended non-empty record is parsed.
    assert seen == [("event_msg", 3)]
    assert state[str(rollout)]["offset"] > first_offset
    saved = json.loads((sessions / "SID-INCREMENTAL.json").read_text())
    assert saved["message_count"] == 2
    assert saved["first_user_prompt"] == "first"
    assert saved["last_assistant_summary"] == "second"


def test_v3_state_seeds_incremental_accumulator_without_full_rollout_rebuild(
        tmp_path, monkeypatch):
    rollout = _write_rollout(tmp_path, [
        {"type": "session_meta", "payload": {"id": "019f-aaaa-bbbb-cccc-dddd", "cwd": "/work"}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": "existing"}},
    ])
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    summary = extract_mod.SessionSummary(
        session_id="019f-aaaa-bbbb-cccc-dddd",
        agent="codex",
        cwd="/work",
        source_file=str(rollout),
        message_count=1,
        user_message_count=1,
        first_user_prompt="existing",
        recent_user_prompts=["existing"],
    )
    (sessions / f"{summary.session_id}.json").write_text(json.dumps(
        extract_mod.asdict(summary)))
    monkeypatch.setattr(extract_mod, "SESSIONS_DIR", sessions)
    stat = rollout.stat()
    state = {str(rollout): {
        "mtime": stat.st_mtime,
        "size": stat.st_size,
        "offset": stat.st_size,
        "summary_version": 3,
    }}

    assert extract_mod.process_codex_file(rollout, state) is False
    upgraded = state[str(rollout)]
    assert upgraded["summary_version"] == extract_mod._CODEX_SUMMARY_VERSION
    assert upgraded["offset"] == stat.st_size
    assert upgraded["codex_accumulator"]["first_user_prompt"] == "existing"
    assert upgraded["codex_accumulator"]["previous_visible"][2] == "existing"


def test_targeted_main_never_enumerates_unrelated_rollouts(tmp_path, monkeypatch):
    target = _write_rollout(tmp_path, [
        {"type": "session_meta", "payload": {"id": "target", "cwd": "/work"}},
        {"type": "event_msg", "payload": {"type": "user_message", "message": "only me"}},
    ])
    unrelated = tmp_path / "rollout-2026-08-17T00-00-00-unrelated.jsonl"
    unrelated.write_text(json.dumps({
        "type": "session_meta", "payload": {"id": "unrelated"},
    }))
    cache = tmp_path / "cache"

    class NoClaudeTranscript:
        def find_session(self, sid):
            return None

        def iter_sessions(self):
            raise AssertionError("targeted extraction must not enumerate Claude history")

    class TargetCodexTranscript:
        def find_session(self, sid):
            return target if sid == "target" else None

        def iter_sessions(self):
            raise AssertionError("targeted extraction must not enumerate Codex history")

    monkeypatch.setattr(extract_mod, "CACHE_DIR", cache)
    monkeypatch.setattr(extract_mod, "SESSIONS_DIR", cache / "sessions")
    monkeypatch.setattr(extract_mod, "STATE_FILE", cache / "state.json")
    monkeypatch.setattr(extract_mod, "_TRANSCRIPT", NoClaudeTranscript())
    monkeypatch.setattr(extract_mod, "_CODEX_TRANSCRIPT", TargetCodexTranscript())
    monkeypatch.setattr(extract_mod, "_codex_ingest_enabled", lambda: True)
    from _control_plane import Store
    store = Store(cache / 'control-plane.sqlite')
    card = store.create_card(agent='codex', cwd='/work', idempotency_key='target')
    store.bind_session(sid='target', card_id=card['card_id'], agent='codex')

    assert extract_mod.main(["--sid", "target"]) == 0
    assert (cache / "sessions" / "target.json").exists()
    assert not (cache / "sessions" / "unrelated.json").exists()


def test_codex_only_main_does_not_require_claude_projects_dir(tmp_path, monkeypatch):
    rollout = _write_rollout(tmp_path, [
        {"type": "session_meta", "timestamp": "2026-08-07T02:00:00Z",
         "payload": {"id": "SID-CODEX-ONLY", "cwd": str(tmp_path),
                     "timestamp": "2026-08-07T02:00:00Z"}},
        {"type": "event_msg", "timestamp": "2026-08-07T02:00:01Z",
         "payload": {"type": "user_message", "message": "finish onboarding"}},
    ])
    cache = tmp_path / "cache"

    class EmptyClaudeTranscript:
        def find_session(self, sid):
            return None

        def iter_sessions(self):
            return []

    class OneCodexTranscript:
        def find_session(self, sid):
            return rollout if sid == 'SID-CODEX-ONLY' else None

        def iter_sessions(self):
            return [rollout]

    monkeypatch.setattr(extract_mod, "PROJECTS_DIR", tmp_path / "missing-claude-projects")
    monkeypatch.setattr(extract_mod, "CACHE_DIR", cache)
    monkeypatch.setattr(extract_mod, "SESSIONS_DIR", cache / "sessions")
    monkeypatch.setattr(extract_mod, "STATE_FILE", cache / "state.json")
    monkeypatch.setattr(extract_mod, "_TRANSCRIPT", EmptyClaudeTranscript())
    monkeypatch.setattr(extract_mod, "_CODEX_TRANSCRIPT", OneCodexTranscript())
    monkeypatch.setattr(extract_mod, "_codex_ingest_enabled", lambda: True)
    from _control_plane import Store
    store = Store(cache / 'control-plane.sqlite')
    card = store.create_card(agent='codex', cwd=str(tmp_path), idempotency_key='codex-only')
    store.bind_session(sid='SID-CODEX-ONLY', card_id=card['card_id'], agent='codex')

    assert extract_mod.main() == 0
    saved = json.loads((cache / "sessions" / "SID-CODEX-ONLY.json").read_text())
    assert saved["agent"] == "codex"
    assert saved["first_user_prompt"] == "finish onboarding"

def test_edited_files_keep_recent_materials_on_long_lived_card(tmp_path, monkeypatch):
    monkeypatch.setattr(cx, "_EDITED_FILES_LIMIT", 3)
    calls = []
    for path in ("old.md", "one.py", "two.py", "three.py", "old.md"):
        calls.append({"type": "response_item", "payload": {
            "type": "custom_tool_call", "name": "apply_patch",
            "input": f"*** Begin Patch\n*** Update File: {path}\n*** End Patch",
        }})
    summary = cx.summarize_rollout(_write_rollout(tmp_path, calls))
    assert summary["edited_files"] == ["two.py", "three.py", "old.md"]


def test_session_id_falls_back_to_filename(tmp_path):
    f = _write_rollout(tmp_path, [
        {"type": "event_msg", "payload": {"type": "user_message", "message": "hi"}},
    ])
    # no session_meta.id → derive from filename's trailing uuid groups
    assert cx.summarize_rollout(f)["session_id"] == "019f-aaaa-bbbb-cccc-dddd"


def test_assistant_summary_truncated(tmp_path):
    big = "x" * 3000
    f = _write_rollout(tmp_path, [
        {"type": "session_meta", "payload": {"id": "S"}},
        {"type": "event_msg", "payload": {"type": "agent_message", "message": big}},
    ])
    assert len(cx.summarize_rollout(f)["last_assistant_summary"]) == 1500


def test_malformed_lines_skipped(tmp_path):
    f = tmp_path / "rollout-2026-07-13T00-00-00-019f-a-b-c-d.jsonl"
    f.write_text('{"type":"session_meta","payload":{"id":"S"}}\nNOT JSON\n\n'
                 '{"type":"event_msg","payload":{"type":"user_message","message":"ok"}}')
    s = cx.summarize_rollout(f)
    assert s["session_id"] == "S"
    assert s["first_user_prompt"] == "ok"


def test_resources_come_from_agent_messages_not_tool_source_output(tmp_path):
    real = "https://code.example.com/team/repo/codereview/28591661"
    fake = "https://code.example.com/demo/repo/codereview/11111111"
    f = _write_rollout(tmp_path, [
        {"type": "response_item", "payload": {"type": "custom_tool_call_output",
         "output": [{"type": "input_text", "text": "source fixture " + fake}]}},
        {"type": "event_msg", "timestamp": "2026-07-15T07:04:52Z",
         "payload": {"type": "agent_message", "message": "MR created: " + real}},
    ])
    arts = cx.summarize_rollout(f)["artifacts"]
    assert [a["ref_id"] for a in arts] == ["28591661"]
    assert arts[0]["url"] == real


# --------------------------------------------------------------------------- #
# mixed-schema fixture: deterministic and isolated from user rollout history
# --------------------------------------------------------------------------- #

def test_mixed_rollout_schema_parses_without_user_history(tmp_path):
    f = _write_rollout(tmp_path, [
        {"type": "session_meta", "payload": {"id": "MIXED", "cwd": "/work"}},
        {"type": "event_msg", "payload": {
            "type": "user_message", "message": "legacy prompt"}},
        {"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "AgentMessage", "content": [
                {"type": "Text", "text": "current reply"},
            ],
        }}},
        {"type": "response_item", "payload": {
            "type": "custom_tool_call", "name": "apply_patch",
            "input": "*** Begin Patch\n*** Update File: mixed.py\n*** End Patch",
        }},
    ])
    summary = cx.summarize_rollout(f)
    assert summary["session_id"] == "MIXED"
    assert summary["message_count"] == 2
    assert summary["edited_files"] == ["mixed.py"]
    assert summary["tools_used"] == ["apply_patch"]
