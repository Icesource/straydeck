#!/usr/bin/env python3
"""
DD-038 挂起态 regression test.

Contract:
  - cache/parked.json holds user-pressed 挂起 state {id, sessions, wake_at, note}.
  - _attach_parked overlays parked_until / parked_note onto matching cards at
    /api/data time — by id OR by any shared session — so a user-pressed 挂起
    survives every Layer-2 rebuild (classify never writes this file).
  - /api/park upserts (re-park / 改时间 updates wake_at in place, no dup).
  - /api/unpark removes the entry (idempotent).
"""
import json
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))
import serve  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_parked_projection(tmp_path, monkeypatch):
    """Never depend on import order or touch the production compatibility file."""
    monkeypatch.setattr(serve, "PARKED_JSON", tmp_path / "parked.json")


def _reset():
    try:
        serve.PARKED_JSON.unlink()
    except FileNotFoundError:
        pass


def _read():
    return json.loads(serve.PARKED_JSON.read_text())


def _mk_handler(sessions_for=None):
    """A Handler instance with the socket-touching bits stubbed out."""
    h = serve.Handler.__new__(serve.Handler)
    replies = []
    h._reply = lambda code, obj: replies.append((code, obj)) or (code, obj)
    h._sessions_for_init_id = lambda iid: (sessions_for or {}).get(iid, [])
    # These tests own the parked.json compatibility projection. Preserve the
    # production lifecycle seam instead of bypassing it with an old signature.
    h._control_work_state = lambda iid, state, **_kwargs: {
        "id": iid,
        "work_state": state,
    }
    h._close_card_terminals = lambda _card_id: (True, [])
    h._replies = replies
    return h


def test_overlay_by_id():
    _reset()
    serve.PARKED_JSON.write_text(json.dumps({"version": 1, "parked": [
        {"id": "card::x", "sessions": ["s1"], "wake_at": "2030-01-01T01:00:00Z", "note": "等评审"}
    ]}))
    mm = {"workspaces": [{"initiatives": [{"id": "card::x", "sessions": ["s1"]}]}]}
    n = serve._attach_parked(mm)
    init = mm["workspaces"][0]["initiatives"][0]
    assert n == 1
    assert init["parked_until"] == "2030-01-01T01:00:00Z"
    assert init["parked_note"] == "等评审"


def test_overlay_by_session_survives_reminted_id():
    """Layer-2 re-minted the card id but the session is the same → still parked."""
    _reset()
    serve.PARKED_JSON.write_text(json.dumps({"version": 1, "parked": [
        {"id": "card::OLD", "sessions": ["sX"], "wake_at": "2030-01-01T01:00:00Z", "note": ""}
    ]}))
    mm = {"workspaces": [{"initiatives": [{"id": "card::NEW", "sessions": ["sX"]}]}]}
    n = serve._attach_parked(mm)
    assert n == 1
    assert mm["workspaces"][0]["initiatives"][0]["parked_until"] == "2030-01-01T01:00:00Z"


def test_overlay_noop_when_empty():
    _reset()
    mm = {"workspaces": [{"initiatives": [{"id": "card::x", "sessions": ["s1"]}]}]}
    assert serve._attach_parked(mm) == 0
    assert "parked_until" not in mm["workspaces"][0]["initiatives"][0]


def test_park_then_unpark():
    _reset()
    h = _mk_handler(sessions_for={"card::a": ["sa"]})
    h._handle_park({"id": "card::a", "wake_at": "2030-02-02T01:00:00Z", "note": "封网"})
    doc = _read()
    assert len(doc["parked"]) == 1
    e = doc["parked"][0]
    assert e["id"] == "card::a" and e["sessions"] == ["sa"]
    assert e["wake_at"] == "2030-02-02T01:00:00Z" and e["note"] == "封网"

    h2 = _mk_handler()
    h2._handle_unpark({"id": "card::a"})
    assert _read()["parked"] == []
    # unpark is idempotent
    h2._handle_unpark({"id": "card::a"})
    assert _read()["parked"] == []


def test_repark_updates_in_place():
    """改时间 / 再挂 on an already-parked card updates wake_at, never duplicates."""
    _reset()
    h = _mk_handler(sessions_for={"card::b": ["sb"]})
    h._handle_park({"id": "card::b", "wake_at": "2030-03-01T01:00:00Z", "note": "v1"})
    h._handle_park({"id": "card::b", "wake_at": "2030-03-09T01:00:00Z", "note": "v2"})
    doc = _read()
    assert len(doc["parked"]) == 1          # upsert, not append
    assert doc["parked"][0]["wake_at"] == "2030-03-09T01:00:00Z"
    assert doc["parked"][0]["note"] == "v2"


def test_park_requires_wake_at():
    _reset()
    h = _mk_handler(sessions_for={"card::c": ["sc"]})
    code, _ = h._handle_park({"id": "card::c"})
    assert code == 400
    assert not serve.PARKED_JSON.exists() or _read().get("parked", []) == []


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="stray-parked-test-") as directory:
        serve.PARKED_JSON = Path(directory) / "parked.json"
        fns = [
            v for k, v in sorted(globals().items())
            if k.startswith("test_") and callable(v)
        ]
        failed = 0
        for fn in fns:
            try:
                fn(); print(f"  ok   {fn.__name__}")
            except Exception as e:
                failed += 1; print(f"  FAIL {fn.__name__}: {e}")
        print(f"\n{len(fns) - failed}/{len(fns)} passed")
        sys.exit(1 if failed else 0)
