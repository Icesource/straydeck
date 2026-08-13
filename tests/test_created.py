"""DD-030: the unified created-cards registry.
Run: python3 tests/test_created.py   (or via bin/test / pytest)
"""
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
import _created  # noqa: E402


def test_register_capture_remove():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "created-cards.json")
        _created.register(p, "tok-1", name="改鉴权", cwd="/r", parent="P", _now=100)
        got = _created.load(p)
        assert got["tok-1"]["sid"] is None and got["tok-1"]["parent"] == "P"
        _created.capture_sid(p, "tok-1", "sid-A")
        assert _created.load(p)["tok-1"]["sid"] == "sid-A"
        assert _created.remove_by_sid(p, "sid-A") is True
        assert _created.load(p) == {}


def test_capture_sid_is_first_write_wins():
    """Inherited launch tokens must not let a later Codex worker steal a card."""
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "created-cards.json")
        _created.register(p, "tok-1", name="真实会话", cwd="/r")
        _created.capture_sid(p, "tok-1", "interactive-sid")
        _created.capture_sid(p, "tok-1", "background-worker-sid")
        assert _created.load(p)["tok-1"]["sid"] == "interactive-sid"


def test_by_sid_and_registered_sids():
    doc = {"t1": {"sid": "s1", "parent": "P"}, "t2": {"sid": None}, "t3": {"sid": "s3"}}
    assert set(_created.registered_sids(doc)) == {"s1", "s3"}   # t2 (no sid) excluded
    assert _created.by_sid(doc)["s1"]["parent"] == "P"


def test_base_branch_prefers_sid_then_falls_back_to_stable_worktree():
    doc = {
        "a": {"sid": "old-codex-sid", "worktree_path": "/repo/w/a",
              "base_branch": "feature/parent"},
        "b": {"sid": "exact", "worktree_path": "/repo/w/b",
              "base_branch": "main"},
    }
    assert _created.base_branch_for(doc, sid="exact", worktree="/repo/w/a") == "main"
    assert _created.base_branch_for(
        doc, sid="new-codex-sid", worktree="/repo/w/a") == "feature/parent"
    assert _created.base_branch_for(doc, sid="missing", worktree="/repo/w/z") == ""


def test_link_sets_parent_on_card():
    doc = {"t1": {"sid": "child", "parent": "parent-A"}}
    mm = {"workspaces": [{"initiatives": [
        {"id": "card::child", "sessions": ["child"]},
        {"id": "other", "sessions": ["x"]},
    ]}]}
    assert _created.link(mm, doc) == 1
    inits = {i["id"]: i for i in mm["workspaces"][0]["initiatives"]}
    assert inits["card::child"]["parent_session_id"] == "parent-A"
    assert "parent_session_id" not in inits["other"]


def test_control_plane_card_id_survives_placeholder_to_real_card():
    stable = "card::permanent"
    doc = {"new-token": {
        "sid": None, "card_id": stable, "name": "新卡", "created_at": 1,
    }}
    pending = {"workspaces": []}
    _created.merge_into_mindmap(pending, doc, _now=2)
    projected = pending["workspaces"][0]["initiatives"][0]
    assert projected["id"] == stable
    assert projected["session"] == "new-token"
    assert projected["sessions"] == []

    # SessionStart arrives and the mechanical assembler later emits card::<sid>.
    # The registry/control-plane mapping corrects that derived id in place.
    doc["new-token"]["sid"] = "real-sid"
    real = {"workspaces": [{"initiatives": [
        {"id": "card::real-sid", "sessions": ["real-sid"]},
    ]}]}
    _created.link(real, doc)
    assert real["workspaces"][0]["initiatives"][0]["id"] == stable
    assert _created.placeholder_id("new-token", doc["new-token"]) == stable


def test_merge_shows_placeholder_until_real_card():
    doc = {"t1": {"sid": "s1", "name": "改鉴权", "cwd": "/r", "created_at": 100}}
    mm = {"workspaces": []}
    added, stale = _created.merge_into_mindmap(mm, doc, _now=200)
    assert added == 1 and stale == []
    card = mm["workspaces"][0]["initiatives"][0]
    assert card["_pending"] is True and card["id"] == "card::s1"
    assert card["name"] == "改鉴权" and card["sessions"] == ["s1"]
    # 'band' is NOT forced — _pending is an orthogonal badge
    assert "band" not in card


def test_merge_hides_placeholder_when_real_card_exists_but_keeps_entry():
    doc = {"t1": {"sid": "s1", "name": "x", "created_at": 100}}
    mm = {"workspaces": [{"name": "r", "cwd": "/r",
                          "initiatives": [{"id": "card::s1", "sessions": ["s1"]}]}]}
    added, stale = _created.merge_into_mindmap(mm, doc, _now=200)
    assert added == 0                       # real card present → no placeholder
    assert stale == []                      # but entry KEPT (durable, classify still uses it)


def test_merge_prunes_failed_launch_only():
    doc = {"nosid": {"sid": None, "created_at": 0},          # no sid, old → failed launch
           "working": {"sid": "s9", "created_at": 0}}        # has sid, old → KEEP
    mm = {"workspaces": []}
    _added, stale = _created.merge_into_mindmap(mm, doc, _now=10_000)
    assert stale == ["nosid"]               # only the failed launch is pruned


def test_provisional_name_falls_back():
    doc = {"t1": {"sid": "s1", "initial_task": "排查超时", "created_at": 1}}
    mm = {"workspaces": []}
    _created.merge_into_mindmap(mm, doc, _now=2)
    assert mm["workspaces"][0]["initiatives"][0]["name"] == "排查超时"
    doc2 = {"t2": {"sid": "s2", "created_at": 1}}            # no name/task/cwd
    mm2 = {"workspaces": []}
    _created.merge_into_mindmap(mm2, doc2, _now=2)
    assert mm2["workspaces"][0]["initiatives"][0]["name"] == "新卡"   # 2026-06-12 语义:新卡·<repo>,无 repo 则「新卡」


def test_merge_honors_tombstone_so_delete_sticks():
    """DD-030 (task-ee1695 finding): a deleted 准备中 card must NOT re-merge, and its
    source entry is marked stale so the delete sticks. Matches pending::<token>
    (no sid) and card::<sid> (captured)."""
    # no-sid placeholder deleted by pending::<token>
    doc = {"t1": {"sid": None, "name": "x", "cwd": "/r", "created_at": 1}}
    mm = {"workspaces": []}
    added, stale = _created.merge_into_mindmap(mm, doc, _now=2,
                                               tombstoned_ids={"pending::t1"})
    assert added == 0 and stale == ["t1"]
    # captured placeholder deleted by card::<sid>
    doc2 = {"t2": {"sid": "s9", "name": "y", "created_at": 1}}
    mm2 = {"workspaces": []}
    added2, stale2 = _created.merge_into_mindmap(mm2, doc2, _now=2,
                                                 tombstoned_ids={"card::s9"})
    assert added2 == 0 and stale2 == ["t2"]


def test_not_started_flag_and_provisional_name():
    """grilled 2026-06-12:零对话的新建卡 = 待开工(_not_started,cockpit 映射等你带);
    有 jsonl 的 = 准备中。没名没任务 → 「新卡 · <仓库名>」。"""
    doc = {"t1": {"sid": "s1", "cwd": "/r/myrepo", "created_at": 1,
                  "agent": "codex"},
           "t2": {"sid": "s2", "cwd": "/r/other", "name": "改鉴权", "created_at": 1}}
    mm = {"workspaces": []}
    _created.merge_into_mindmap(mm, doc, _now=2, started_sids={"s2"})   # s1 没开工
    cards = {c["id"]: c for w in mm["workspaces"] for c in w["initiatives"]}
    c1, c2 = cards["card::s1"], cards["card::s2"]
    assert c1["_not_started"] is True and c1["name"] == "新卡 · myrepo"
    assert c1["agent"] == "codex"
    assert c2["agent"] == "claude"
    assert "第一句" in c1["progress"]
    assert not c2.get("_not_started") and c2["name"] == "改鉴权"
    # started_sids 不传(旧调用方)→ 一律视为已开工,行为不变
    mm2 = {"workspaces": []}
    _created.merge_into_mindmap(mm2, doc, _now=2)
    assert all(not c.get("_not_started") for w in mm2["workspaces"] for c in w["initiatives"])


def test_unbound_interactive_control_card_is_not_started():
    """Codex can be ready for input before it mints a SID/JSONL."""
    doc = {
        "new-abc": {
            "sid": None, "card_id": "card::stable", "cwd": "/r/myrepo",
            "created_at": 1, "agent": "codex",
        },
    }
    mm = {"workspaces": []}
    _created.merge_into_mindmap(
        mm, doc, _now=2, started_sids=set(),
        ready_for_input_ids={"card::stable"},
    )
    card = mm["workspaces"][0]["initiatives"][0]
    assert card["id"] == "card::stable"
    assert card["_not_started"] is True
    assert "第一句" in card["progress"]


def test_merge_honors_archive_so_no_ghost():
    """归档复活 bug:真卡被归档离开 dashboard 后,注册表条目曾重新叠加出一张
    幽灵「准备中」卡。归档的 sid 必须既不合并又标记 stale(调用方清源)。"""
    doc = {"t1": {"sid": "s1", "name": "反序列化诊断", "created_at": 1}}
    mm = {"workspaces": []}
    added, stale = _created.merge_into_mindmap(mm, doc, _now=2, archived_sids={"s1"})
    assert added == 0 and stale == ["t1"]
    # 没归档的照常出占位
    added2, stale2 = _created.merge_into_mindmap({"workspaces": []}, doc, _now=2,
                                                 archived_sids={"other"})
    assert added2 == 1 and stale2 == []


def test_subtask_metadata():
    doc = {"t1": {"sid": "c1", "parent": "P"}, "t2": {"sid": "c2", "parent": "OTHER"}}
    mm = {"workspaces": [{"initiatives": [
        {"name": "改鉴权", "sessions": ["c1"], "status": "active",
         "progress": "写了 handler\n还差测试", "blockers": ["等评审"], "next_step": "加测试",
         "code_location": {"worktree": "/w/a", "branch": "worktree-a"}},
        {"name": "别人的", "sessions": ["c2"]},
    ]}]}
    md = _created.subtask_metadata("P", mm, doc, jsonl_lookup=lambda s: f"/j/{s}.jsonl")
    assert {m["name"] for m in md} == {"改鉴权"}        # only P's child
    m = md[0]
    assert m["session_id"] == "c1" and m["progress"] == "写了 handler"
    assert m["worktree"] == "/w/a" and m["jsonl"] == "/j/c1.jsonl"


def test_parent_link_and_subtasks_fall_back_to_worktree_when_codex_sid_drifts():
    """A Codex child is a child before its next prompt hook corrects the SID."""
    doc = {"new-codex": {
        "sid": "provisional-sid", "parent": "P",
        "worktree_path": "/repo/.claude/worktrees/task-1",
    }}
    card = {
        "name": "项目了解", "sessions": ["actual-rollout-sid"],
        "linked_cwds": ["/repo/.claude/worktrees/task-1"],
        "status": "active", "progress": "已了解项目",
    }
    mm = {"workspaces": [{"initiatives": [card]}]}

    assert _created.link(mm, doc) == 1
    assert card["parent_session_id"] == "P"
    md = _created.subtask_metadata("P", mm, doc)
    assert len(md) == 1
    assert md[0]["name"] == "项目了解"
    assert md[0]["session_id"] == "actual-rollout-sid"


def test_root_parent_flattens_grandchildren():
    """子卡启动的子卡也算主卡的子卡: a grandchild's attribution walks up to the
    top-level main card, never nesting under its spawner."""
    # M (organic main, NOT in registry) ← A (child of M) ← B (child of A)
    by_sid = {
        "A": {"sid": "A", "parent": "M"},
        "B": {"sid": "B", "parent": "A"},
    }
    assert _created.root_parent(by_sid, "A") == "M"
    assert _created.root_parent(by_sid, "B") == "M"   # grandchild → root, not A
    assert _created.root_parent(by_sid, "M") == "M"   # organic main → itself


def test_root_parent_direct_child_and_unknown():
    by_sid = {"A": {"sid": "A", "parent": "M"}}
    assert _created.root_parent(by_sid, "A") == "M"   # one hop, no over-walk
    assert _created.root_parent(by_sid, "Z") == "Z"   # spawner not registered → as-is


def test_root_parent_cycle_guard():
    by_sid = {"A": {"sid": "A", "parent": "B"}, "B": {"sid": "B", "parent": "A"}}
    assert _created.root_parent(by_sid, "A") in ("A", "B")   # terminates, no hang


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in fns:
        try:
            fn(); print(f"  ok   {fn.__name__}")
        except Exception as e:
            failed += 1; print(f"  FAIL {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)


# --------------------------------------------------------------------------- #
# DD-045: bind_pending_by_cwd — codex sid binding to a '新建卡' placeholder
# --------------------------------------------------------------------------- #

def test_bind_pending_by_cwd(tmp_path):
    import _created
    p = str(tmp_path / "created.json")
    _created.register(p, "tok-cx", name="codex", cwd="/tmp/proj", _now=100)
    _created.annotate(p, "tok-cx", agent="codex")
    _created.register(p, "tok-cl", name="claude", cwd="/tmp/proj", _now=100)
    _created.annotate(p, "tok-cl", agent="claude")
    # codex sid binds to the codex placeholder, not the claude one
    tok = _created.bind_pending_by_cwd(p, "codex", "sid-1", "/tmp/proj")
    assert tok == "tok-cx"
    d = _created.load(p)
    assert d["tok-cx"]["sid"] == "sid-1"
    assert d["tok-cl"]["sid"] is None          # claude not touched


def test_bind_pending_by_cwd_idempotent_and_wild(tmp_path):
    import _created
    p = str(tmp_path / "created.json")
    _created.register(p, "t1", cwd="/tmp/proj", _now=100)
    _created.annotate(p, "t1", agent="codex")
    _created.bind_pending_by_cwd(p, "codex", "sid-1", "/tmp/proj")
    # already bound → nothing left to bind
    assert _created.bind_pending_by_cwd(p, "codex", "sid-2", "/tmp/proj") is None
    # cwd mismatch (wild session started outside stray) → no bind
    assert _created.bind_pending_by_cwd(p, "codex", "sid-3", "/other") is None


def test_bind_pending_worktree_rejects_parent_cwd_race(tmp_path):
    import _created
    p = str(tmp_path / "created.json")
    _created.register(
        p, "new-child", name="child", cwd="/tmp/main",
        worktree_path="/tmp/main/.claude/worktrees/child",
        parent="parent-sid",
    )
    _created.annotate(p, "new-child", agent="codex")

    # Parent UserPromptSubmit/Stop may fire after register but before the child
    # SessionStart.  It must not capture the child's placeholder.
    assert _created.bind_pending_by_cwd(
        p, "codex", "parent-sid", "/tmp/main"
    ) is None
    assert _created.bind_pending_by_cwd(
        p, "codex", "child-sid", "/tmp/main/.claude/worktrees/child"
    ) == "new-child"
    assert _created.load(p)["new-child"]["sid"] == "child-sid"


def test_bind_pending_by_worktree_cwd(tmp_path):
    import _created
    p = str(tmp_path / "created.json")
    worktree = tmp_path / "repo" / ".claude" / "worktrees" / "child"
    worktree.mkdir(parents=True)
    _created.register(p, "tok", cwd=str(tmp_path / "repo"),
                      worktree_path=str(worktree), _now=100)
    _created.annotate(p, "tok", agent="codex")
    assert _created.bind_pending_by_cwd(
        p, "codex", "sid-child", str(worktree)) == "tok"
    assert _created.load(p)["tok"]["sid"] == "sid-child"


def test_bind_pending_prefers_newest(tmp_path):
    import _created
    p = str(tmp_path / "created.json")
    for tok, ts in (("old", 100), ("new", 200)):
        _created.register(p, tok, cwd="/tmp/proj", _now=ts)
        _created.annotate(p, tok, agent="codex")
    assert _created.bind_pending_by_cwd(p, "codex", "sid", "/tmp/proj") == "new"
