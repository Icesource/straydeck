"""关闭子卡必须删掉它的 Layer-1 summary,否则装配器在 session 墓碑的时间窗被
绕过后会把它重铸成卡 —— 且父链接已删 → 升到主卡层(用户报的「关掉子卡却跑到
主卡层级」)。
Run: python3 tests/test_subcard_close_summary.py
"""
import importlib.util
import inspect
import os
import sys
import tempfile
from pathlib import Path

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
_spec = importlib.util.spec_from_file_location("serve", os.path.join(REPO, "bin", "serve.py"))
serve = importlib.util.module_from_spec(_spec)
try:
    _spec.loader.exec_module(serve)
except SystemExit:
    pass
import _subcard_api  # noqa: E402


@pytest.fixture(autouse=True)
def _bind_subcard_globals():
    """Each spec-loaded serve module needs its own live-global binding."""
    previous = _subcard_api.S
    _subcard_api.install(serve)
    try:
        yield
    finally:
        _subcard_api.S = previous


def test_drop_summary_unlinks_then_noop():
    with tempfile.TemporaryDirectory() as d:
        orig = serve.SUMMARIES_DIR
        try:
            serve.SUMMARIES_DIR = __import__("pathlib").Path(d)
            sid = "abc12345-dead-beef"
            f = serve.SUMMARIES_DIR / f"{sid}.md"
            f.write_text("# 子卡总结\n")
            assert f.exists()
            _subcard_api._drop_summary(sid)
            assert not f.exists(), "close 应删掉 summary,装配器才无素材重铸"
            _subcard_api._drop_summary(sid)          # 再删一次:不存在也不报错
            _subcard_api._drop_summary("no-such-sid")  # 不存在的 sid:静默
        finally:
            serve.SUMMARIES_DIR = orig


def _handler():
    value = object.__new__(serve.Handler)
    value._reply = lambda status, payload: (status, payload)
    return value


def test_subcard_close_rejects_before_terminal_or_worktree_cleanup(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    store = serve._control_plane.Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="关闭失败不能先清理", idempotency_key="sub-close-create",
        launch_token="sub-close-token",
    )
    store.bind_session(
        sid="sid-sub-close", agent="codex", launch_token="sub-close-token",
    )
    monkeypatch.setattr(serve, "_control_store", lambda: store)
    monkeypatch.setattr(
        store, "set_work_state",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("sqlite unavailable")
        ),
    )
    closed = []
    h = _handler()
    h._subcard_cwd = lambda _sid: None
    h._close_terminal = lambda sid: closed.append(sid)

    status, payload = h._handle_subcard_close({
        "sid": "sid-sub-close",
        "id": created["card_id"],
        "force": True,
        "event_id": "sub-close-fail",
    })

    assert status == 503
    assert payload["committed"] is False
    assert closed == []


def test_subcard_close_orders_authority_cleanup_finalize_and_projection(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "SUMMARIES_DIR", Path(tmp_path) / "summaries")
    monkeypatch.setattr(serve, "_created", None)
    monkeypatch.setattr(serve, "_merge", None)
    monkeypatch.setattr(serve, "_worktree", None)
    steps = []
    h = _handler()
    h._subcard_cwd = lambda _sid: None
    h._close_terminal = lambda _sid, **_kwargs: (
        steps.append("cleanup") or True
    )
    h._control_work_state = lambda _identity, state, **_kwargs: (
        steps.append("sqlite:" + state)
        or {"id": "card::sub", "work_state": state}
    )
    h._tombstone_card = lambda _iid, _sid: steps.append("projection")

    status, payload = h._handle_subcard_close({
        "sid": "sid-sub",
        "id": "card::sub",
        "force": True,
        "event_id": "sub-close-order",
    })

    assert status == 200 and payload["work_state"] == "deleted"
    assert steps == [
        "sqlite:deleting", "cleanup", "sqlite:deleted", "projection",
    ]


def test_unbound_codex_subcard_closes_by_stable_card_id(
        tmp_path, monkeypatch):
    worktree = tmp_path / "child-worktree"
    worktree.mkdir()
    main_repo = tmp_path / "main"
    main_repo.mkdir()
    store = serve._control_plane.Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="尚未首聊的子卡", cwd=str(main_repo), worktree=str(worktree),
        idempotency_key="close-unbound-card", launch_token="new-unbound-card",
    )
    monkeypatch.setattr(serve, "_control_store", lambda: store)
    monkeypatch.setattr(serve, "_created", None)
    monkeypatch.setattr(serve, "_merge", None)
    monkeypatch.setattr(serve, "SUMMARIES_DIR", tmp_path / "summaries")
    monkeypatch.setattr(serve._worktree, "compute_code_location", lambda _cwd: {
        "is_worktree": True, "main_repo": str(main_repo),
        "worktree": str(worktree), "branch": "worktree-child",
    })
    monkeypatch.setattr(serve._worktree, "_git", lambda *_args, **_kwargs: "")
    closed = []
    projected = []
    h = _handler()
    h._close_terminal = lambda identity, **_kwargs: (
        closed.append(identity) or True
    )
    h._tombstone_card = lambda iid, sid: projected.append((iid, sid))

    status, payload = h._handle_subcard_close({
        "id": created["card_id"], "force": True,
        "event_id": "close-unbound-card",
    })

    assert status == 200
    assert payload["card_id"] == created["card_id"]
    assert closed == ["new-unbound-card"]
    assert projected == [(created["card_id"], "")]
    assert store.card(created["card_id"])["deleted_at"]


if __name__ == "__main__":
    fns = [
        v for k, v in sorted(globals().items())
        if (k.startswith("test_") and callable(v)
            and not inspect.signature(v).parameters)
    ]
    failed = 0
    for fn in fns:
        try:
            _subcard_api.install(serve)
            fn(); print(f"  ok   {fn.__name__}")
        except Exception as e:
            failed += 1; print(f"  FAIL {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
