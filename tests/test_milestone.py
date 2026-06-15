"""DD-037: milestone object + worktree CLAUDE.local.md mandate (front-load only).
Run: python3 tests/test_milestone.py   (or via bin/test / pytest)
"""
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
import _milestone as M  # noqa: E402
import _created  # noqa: E402


def _m(**kw):
    base = {"goal": "把资源呈现接上注意力分带", "done_criteria": ["bin/test 全绿"],
            "out_of_scope": []}
    base.update(kw)
    return base


def test_render_block_has_markers_goal_and_checkboxes():
    b = M.render_block(_m(done_criteria=["a", "b"], out_of_scope=["不动历史"]))
    assert b.startswith(M.BLOCK_START) and b.rstrip().endswith(M.BLOCK_END)
    assert "把资源呈现接上注意力分带" in b
    assert "- [ ] a" in b and "- [ ] b" in b
    assert "范围外" in b and "不动历史" in b
    assert "自主授权" in b and "逐条核验" in b   # the self-discipline mandate


def test_render_block_omits_out_of_scope_when_empty():
    # the "范围外(别碰)" header is absent; the mandate sentence mentioning
    # 范围外 still appears, so check the header marker specifically.
    assert "**范围外(别碰)**" not in M.render_block(_m(out_of_scope=[]))


def test_upsert_into_empty_then_replace_keeps_user_text():
    user = "# 我的本地笔记\n\n随便写点东西\n"
    once = M.upsert_block(user, M.render_block(_m(goal="G1")))
    assert "我的本地笔记" in once and "随便写点东西" in once
    assert once.count(M.BLOCK_START) == 1
    twice = M.upsert_block(once, M.render_block(_m(goal="G2-改了")))
    assert twice.count(M.BLOCK_START) == 1   # replaced, not duplicated
    assert "G2-改了" in twice and "G1" not in twice
    assert "我的本地笔记" in twice            # user text survives


def test_remove_block_restores_user_text_and_collapses_blanks():
    user = "# 笔记\n\n正文\n"
    withb = M.upsert_block(user, M.render_block(_m()))
    back = M.remove_block(withb)
    assert M.BLOCK_START not in back and "正文" in back
    assert "\n\n\n" not in back


def test_remove_block_yields_empty_when_block_was_only_content():
    only = M.upsert_block("", M.render_block(_m()))
    assert M.remove_block(only) == ""


def test_write_then_clear_mandate_roundtrip():
    with tempfile.TemporaryDirectory() as wt:
        # pre-existing user CLAUDE.local.md
        p = os.path.join(wt, "CLAUDE.local.md")
        open(p, "w").write("# 我的\n本地内容\n")
        M.write_mandate(wt, _m(goal="跑到绿"))
        body = open(p).read()
        assert "跑到绿" in body and "本地内容" in body
        assert M.clear_mandate(wt) is True
        assert "跑到绿" not in open(p).read() and "本地内容" in open(p).read()


def test_clear_mandate_deletes_file_when_only_block():
    with tempfile.TemporaryDirectory() as wt:
        M.write_mandate(wt, _m())
        p = os.path.join(wt, "CLAUDE.local.md")
        assert os.path.exists(p)
        assert M.clear_mandate(wt) is True
        assert not os.path.exists(p)        # nothing else → file removed


def test_clear_mandate_false_when_absent():
    with tempfile.TemporaryDirectory() as wt:
        assert M.clear_mandate(wt) is False


def test_worktree_for_sid_from_created_registry():
    with tempfile.TemporaryDirectory() as d:
        wt = os.path.join(d, "wt"); os.makedirs(wt)
        cf = os.path.join(d, "created-cards.json")
        _created.register(cf, "tok", name="子卡", cwd=wt, worktree_path=wt,
                          parent="P", _now=1)
        _created.capture_sid(cf, "tok", "sid-Z")
        assert M.worktree_for_sid(cf, "sid-Z") == os.path.realpath(wt)
        assert M.worktree_for_sid(cf, "nope") is None


def test_store_save_load():
    with tempfile.TemporaryDirectory() as d:
        p = M.store_path(d, "sid-A")
        M.save_milestone(p, _m(goal="x"))
        assert M.load_milestone(p)["goal"] == "x"
        assert M.load_milestone(M.store_path(d, "absent")) is None


def test_main_set_requires_checkable_criteria():
    with tempfile.TemporaryDirectory() as d:
        os.environ["STRAY_CACHE_DIR"] = d
        try:
            wt = os.path.join(d, "wt"); os.makedirs(wt)
            # no --done → the checkable-criteria gate refuses
            rc = M.main(["set", "sid-A", "--goal", "G", "--worktree", wt])
            assert rc == 2
            # with --done → succeeds, writes store + mandate
            rc = M.main(["set", "sid-A", "--goal", "G", "--done", "bin/test 全绿",
                         "--worktree", wt])
            assert rc == 0
            assert M.load_milestone(M.store_path(d, "sid-A"))["state"] == "running"
            assert "bin/test 全绿" in open(os.path.join(wt, "CLAUDE.local.md")).read()
        finally:
            os.environ.pop("STRAY_CACHE_DIR", None)


def test_main_reached_clears_mandate_and_marks_state():
    with tempfile.TemporaryDirectory() as d:
        os.environ["STRAY_CACHE_DIR"] = d
        try:
            wt = os.path.join(d, "wt"); os.makedirs(wt)
            M.main(["set", "sid-A", "--goal", "G", "--done", "c1", "--worktree", wt])
            rc = M.main(["reached", "sid-A", "--worktree", wt])
            assert rc == 0
            assert M.load_milestone(M.store_path(d, "sid-A"))["state"] == "reached"
            assert not os.path.exists(os.path.join(wt, "CLAUDE.local.md"))
        finally:
            os.environ.pop("STRAY_CACHE_DIR", None)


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
