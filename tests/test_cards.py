"""DD-046 S1 — the card-identity registry invariants."""
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))

import _cards  # noqa: E402


@pytest.fixture()
def store(tmp_path):
    return str(tmp_path / "cards.json")


# --------------------------------------------------------------------------- #
# card id: minted, agent-independent, stable
# --------------------------------------------------------------------------- #

def test_mint_card_id_is_uuid4_with_prefix():
    cid = _cards.mint_card_id()
    assert cid.startswith("card::")
    assert uuid.UUID(cid[len("card::"):]).version == 4
    assert cid != _cards.mint_card_id()


def test_new_card_exists_with_no_session(store):
    cid = _cards.new_card(store, name="hi", cwd="/tmp")
    ent = _cards.all_cards(store)[cid]
    assert ent["sessions"] == []
    assert ent["name"] == "hi"
    # a card with no session yet has no current session
    assert _cards.current_session(store, cid) is None


def test_card_id_is_independent_of_any_session(store):
    """The whole point of DD-046: the id does not derive from a sid."""
    cid = _cards.new_card(store)
    _cards.bind_session(store, cid, "codex", "019f-some-sid", from_="startup")
    # id did not change to card::019f-some-sid
    assert cid in _cards.all_cards(store)
    assert _cards.all_cards(store)[cid]["sessions"][0]["sid"] == "019f-some-sid"


# --------------------------------------------------------------------------- #
# sessions[]: ordered, append-only, last = current
# --------------------------------------------------------------------------- #

def test_bind_session_appends_and_last_is_current(store):
    cid = _cards.new_card(store)
    _cards.bind_session(store, cid, "claude", "sid-a", from_="startup", _now=1000)
    _cards.bind_session(store, cid, "codex", "sid-b", from_="fork", _now=2000)
    cur = _cards.current_session(store, cid)
    assert cur["sid"] == "sid-b"
    assert cur["agent"] == "codex"
    assert cur["from"] == "fork"
    assert [s["sid"] for s in _cards.all_cards(store)[cid]["sessions"]] == ["sid-a", "sid-b"]


def test_rebind_same_pair_moves_to_current_no_dup(store):
    cid = _cards.new_card(store)
    _cards.bind_session(store, cid, "claude", "sid-a", _now=1000)
    _cards.bind_session(store, cid, "claude", "sid-b", _now=2000)
    _cards.bind_session(store, cid, "claude", "sid-a", _now=3000)  # re-touch a
    sids = [s["sid"] for s in _cards.all_cards(store)[cid]["sessions"]]
    assert sids == ["sid-b", "sid-a"]                     # a moved to current, no dup
    assert _cards.current_session(store, cid)["sid"] == "sid-a"


def test_invalid_from_falls_back_to_startup(store):
    cid = _cards.new_card(store)
    _cards.bind_session(store, cid, "claude", "s", from_="garbage")
    assert _cards.current_session(store, cid)["from"] == "startup"


def test_bind_to_unknown_card_returns_none(store):
    assert _cards.bind_session(store, "card::nope", "claude", "s") is None


# --------------------------------------------------------------------------- #
# reverse index: derived, rebuildable, current wins on conflict
# --------------------------------------------------------------------------- #

def test_card_for_sid_reverse_lookup(store):
    c1 = _cards.new_card(store)
    c2 = _cards.new_card(store)
    _cards.bind_session(store, c1, "claude", "sid-1")
    _cards.bind_session(store, c2, "codex", "sid-2")
    assert _cards.card_for_sid(store, "sid-1") == c1
    assert _cards.card_for_sid(store, "sid-2") == c2
    assert _cards.card_for_sid(store, "unknown") is None
    assert _cards.card_for_sid(store, "") is None


def test_reverse_index_is_rebuilt_not_cached(store):
    """No stale reverse cache: deleting the store and rebinding reflects instantly."""
    c1 = _cards.new_card(store)
    _cards.bind_session(store, c1, "claude", "sid-x", _now=1000)
    assert _cards.card_for_sid(store, "sid-x") == c1
    # simulate a fork that rebinds sid-x under a different card later
    c2 = _cards.new_card(store)
    _cards.bind_session(store, c2, "claude", "sid-x", _now=2000)
    # the more recent segment wins
    assert _cards.card_for_sid(store, "sid-x") == c2


def test_reverse_index_ignores_sessionless_cards(store):
    c1 = _cards.new_card(store)
    assert _cards.card_for_sid(store, "anything") is None
    assert _cards.all_cards(store)[c1]["sessions"] == []


# --------------------------------------------------------------------------- #
# durability
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# _assemble integration: sid_to_card decoupling, backward compatible
# --------------------------------------------------------------------------- #

def test_assemble_build_card_honors_registry_else_sid():
    import _assemble
    fm = {"cwd": "/tmp", "status": "active", "user_turns": "3"}
    # empty registry → deterministic card::<sid> (today's behavior)
    c1 = _assemble.build_card("SIDX", fm, "", "", None, None, {},
                              "2026-01-01T00:00:00Z")
    assert c1["id"] == "card::SIDX"
    assert c1["sessions"] == ["SIDX"]          # sessions stays a bare-sid list
    # registered (codex card) → the minted card id wins
    c2 = _assemble.build_card("SIDX", fm, "", "", None, None, {},
                              "2026-01-01T00:00:00Z",
                              sid_to_card={"SIDX": "card::minted-uuid"})
    assert c2["id"] == "card::minted-uuid"
    assert c2["sessions"] == ["SIDX"]


def test_reverse_index_map_matches_per_sid_lookup(store):
    c1 = _cards.new_card(store)
    c2 = _cards.new_card(store)
    _cards.bind_session(store, c1, "claude", "s1")
    _cards.bind_session(store, c2, "codex", "s2")
    m = _cards.reverse_index(store)
    assert m == {"s1": c1, "s2": c2}
    assert _cards.reverse_index(str(store) + ".nonexistent") == {}


def test_remove_card_purges_reverse_index(store):
    c = _cards.new_card(store)
    _cards.bind_session(store, c, "codex", "sid-del")
    assert _cards.card_for_sid(store, "sid-del") == c
    assert _cards.remove_card(store, c) is True
    assert _cards.card_for_sid(store, "sid-del") is None   # reverse map follows
    assert c not in _cards.all_cards(store)
    assert _cards.remove_card(store, "card::never") is False


def test_survives_reload(store):
    cid = _cards.new_card(store, name="persist")
    _cards.bind_session(store, cid, "codex", "sid-z", from_="startup")
    # fresh read from disk
    d = _cards.all_cards(store)
    assert d[cid]["name"] == "persist"
    assert d[cid]["sessions"][0] == {
        **d[cid]["sessions"][0],
        "agent": "codex", "sid": "sid-z", "from": "startup",
    }
    assert "started_at" in d[cid]["sessions"][0]
