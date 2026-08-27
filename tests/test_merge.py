"""DD-031: sub-card merge-closure orchestration (pure logic).
Run: python3 tests/test_merge.py   (or via bin/test / pytest)
"""
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
import _merge  # noqa: E402
import _subcard_api  # noqa: E402


def test_merge_branch():
    assert _merge.merge_branch("authz-fix") == "merge-authz-fix"
    assert _merge.merge_branch("") == "merge-subcard"


def test_blank_subcard_gets_replaceable_placeholder_name():
    assert _subcard_api.subcard_placeholder_name("", "task-a1b2c3") == \
        "新子卡 · task-a1b2c3"
    assert _subcard_api.subcard_placeholder_name(
        "  用户命名  ", "task-a1b2c3") == "用户命名"


def test_precheck():
    f = _merge.evaluate_precheck
    assert f(0, False, True)["ok"] is False          # no commits ahead
    assert "无可合并" in f(0, False, True)["reason"]
    assert f(3, False, False)["ok"] is False          # target missing
    ok = f(3, False, True)
    assert ok["ok"] is True and ok["warn"] == ""
    warn = f(3, True, True)                            # dirty sub-card → warn, still ok
    assert warn["ok"] is True and "未提交" in warn["warn"]


def test_landing_plan():
    f = _merge.landing_plan
    assert f(True, False) == "ff_here"                # checked out here, clean
    assert f(True, True) == "blocked_wip"             # checked out here, WIP → refuse
    assert f(False, False) == "ff_ref"                # not checked out → advance ref
    assert f(False, True) == "ff_ref"                 # main dirty irrelevant when not on target


def test_land_failure_prefers_real_git_error_over_updating_banner():
    locked = _subcard_api.classify_land_failure(
        "fatal: Unable to create '/repo/.git/index.lock': File exists.\n"
        "Updating aaa..bbb\n"
    )
    assert locked["kind"] == "git_lock"
    assert "索引" in locked["message"]
    assert "index.lock" in locked["detail"]

    other = _subcard_api.classify_land_failure(
        "fatal: cannot update the ref 'ORIG_HEAD'\nUpdating aaa..bbb\n"
    )
    assert other["kind"] == "git_error"
    assert other["message"].startswith("fatal:")

    chinese_wip = _subcard_api.classify_land_failure(
        "错误：您对下列文件的本地修改将被合并操作覆盖：\n"
        "\tbin/cockpit.html\n"
        "请在合并前提交或储藏您的修改。\n"
        "正在中止\n更新 aaa..bbb\n"
    )
    assert chinese_wip["kind"] == "wip_conflict"
    assert chinese_wip["message"] == "主卡同文件改动挡住落地"
    assert "本地修改" in chinese_wip["detail"]


def test_serial_queue():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "merge-jobs.json")
        j1, started1 = _merge.add_job(p, sub_sid="A", sub_slug="a",
                                      target_branch="main", main_repo="/r", _now=1)
        assert started1 is True                       # first → may start
        # mark it active (resolving)
        _merge.update_job(p, "A", state="resolving", merge_sid="mA")
        j2, started2 = _merge.add_job(p, sub_sid="B", sub_slug="b",
                                      target_branch="main", main_repo="/r", _now=2)
        assert started2 is False                      # serial: B queues behind active A
        assert _merge.has_active(p) is True
        assert _merge.next_queued(p) is None          # A still active → nothing to start
        # A lands → removed
        assert _merge.remove_job(p, "A") is True
        nq = _merge.next_queued(p)
        assert nq and nq["sub_sid"] == "B"            # now B is next


def test_add_job_idempotent():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "merge-jobs.json")
        _merge.add_job(p, sub_sid="A", sub_slug="a", target_branch="main", main_repo="/r", _now=1)
        _merge.update_job(p, "A", state="resolving")
        j, started = _merge.add_job(p, sub_sid="A", sub_slug="a",
                                    target_branch="main", main_repo="/r", _now=2)
        assert started is True and j["state"] == "resolving"  # focus existing, no dup
        assert len(_merge.load(p)["jobs"]) == 1


def test_job_by_merge_sid():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "merge-jobs.json")
        _merge.add_job(p, sub_sid="A", sub_slug="a", target_branch="main", main_repo="/r", _now=1)
        _merge.update_job(p, "A", merge_sid="m-123")
        assert _merge.job_by_merge_sid(p, "m-123")["sub_sid"] == "A"
        assert _merge.job_by_merge_sid(p, "nope") is None


def test_catchup_nudge_is_once_per_target_tip():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "merge-jobs.json")
        _merge.add_job(p, sub_sid="A", sub_slug="a", target_branch="main",
                       main_repo="/r", _now=1)
        assert _merge.claim_catchup_nudge(p, "A", "tip-1", _now=2) is True
        assert _merge.claim_catchup_nudge(p, "A", "tip-1", _now=3) is False
        assert _merge.claim_catchup_nudge(p, "A", "tip-2", _now=4) is True
        job = _merge.load(p)["jobs"][0]
        assert job["catchup_target_tip"] == "tip-2"
        assert job["catchup_sent_at"] == 4


def test_failed_catchup_delivery_releases_claim():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "merge-jobs.json")
        _merge.add_job(p, sub_sid="A", sub_slug="a", target_branch="main",
                       main_repo="/r", _now=1)
        assert _merge.claim_catchup_nudge(p, "A", "tip-1") is True
        assert _merge.release_catchup_nudge(p, "A", "other-tip") is False
        assert _merge.release_catchup_nudge(p, "A", "tip-1") is True
        assert _merge.claim_catchup_nudge(p, "A", "tip-1") is True


def test_resumed_subcard_merge_targets_current_card_holder():
    """A historical SID must resolve through the stable Card before merge.

    Codex resume rotates Session ids while the token-named holder/worktree stay
    owned by one Card. The old SID used to wake a historical guessed holder,
    making the cockpit click appear to do nothing in the current conversation.
    """
    previous = _subcard_api.S
    with tempfile.TemporaryDirectory() as worktree:
        card_id = "card::stable-subcard"
        old_sid = "sid-origin"
        current_sid = "sid-current"

        class Store:
            def card_for_sid(self, sid):
                return card_id if sid in (old_sid, current_sid) else None

            def card_for_token(self, _token):
                return None

            def card(self, requested):
                assert requested == card_id
                return {
                    "id": card_id,
                    "current_session_id": current_sid,
                    "worktree": worktree,
                    "sessions": [
                        {"sid": old_sid, "ordinal": 1},
                        {"sid": current_sid, "ordinal": 2},
                    ],
                }

            def terminal_holders(self, *, card_id, states):
                assert card_id == "card::stable-subcard"
                assert states == ("active", "reserved")
                return [{
                    "holder_kind": "tmux",
                    "holder_namespace": "stray-test",
                    "holder_name": "stray-new-token",
                    "session_id": current_sid,
                    "state": "active",
                    "updated_at": "2026-08-10T00:00:00Z",
                }]

        class Created:
            @staticmethod
            def load(_path):
                return {"new-token": {
                    "sid": old_sid, "card_id": card_id,
                    "worktree_path": worktree, "base_branch": "main",
                }}

            @staticmethod
            def by_sid(doc):
                return {entry["sid"]: entry for entry in doc.values()}

        store = Store()

        class Serve:
            _created = Created()
            CREATED_JSON = os.path.join(worktree, "created-cards.json")
            _TMUX_SOCKET = "stray-test"
            _TERMINALS = {}

            @staticmethod
            def _control_store():
                return store

            @staticmethod
            def _resume_cwd_for(_sid):
                return ""

        try:
            _subcard_api.install(Serve)
            api = _subcard_api.SubcardAPI()
            delivered = []
            api._send_to_holder = lambda holder, text: delivered.append((holder, text)) or True

            assert api._subcard_cwd(old_sid) == worktree
            assert api._recorded_base_branch(current_sid) == "main"
            assert api._subcard_identity(old_sid)["current_sid"] == current_sid
            assert api._nudge_sub_session(old_sid, "merge main") is True
            assert delivered == [("stray-new-token", "merge main")]
        finally:
            _subcard_api.install(previous)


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
