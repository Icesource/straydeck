#!/usr/bin/env python3
"""Inspect, audit and migrate Stray's DD-059 control plane.

The command is deliberately offline-friendly and never mutates legacy JSON.
It is useful both for a disposable Docker testbox and for diagnosing a real
cache before the UI is switched to the new authority.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from _control_plane import (
    Store,
    import_legacy,
    import_reader_state,
    import_terminal_runtime,
)
from _lifecycle_migration import reconcile_conversation_evidence
from _serve_owner import ServeOwnerBusy, acquire as acquire_cache_owner


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="control-plane.py")
    parser.add_argument(
        "--cache", default=os.environ.get("STRAY_CACHE_DIR") or "cache",
        help="Stray cache directory (default: STRAY_CACHE_DIR or ./cache)",
    )
    parser.add_argument("--db", help="override control-plane.sqlite path")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate", help="explicitly upgrade the SQLite schema")
    sub.add_parser("import", help="idempotently import legacy read-only state")
    sub.add_parser(
        "import-reader",
        help="import retired reader_state.json layout and hidden-resource choices",
    )
    sub.add_parser(
        "import-terminals",
        help="import retired terminals.json into the SQLite runtime registry",
    )
    sub.add_parser(
        "repair-card-identities",
        help="remove provably empty legacy card::<sid> identity shadows",
    )
    sub.add_parser("audit", help="check relational/runtime invariants")
    sub.add_parser("snapshot", help="print table counts and workbench state")
    sub.add_parser("cards", help="list the small card control projection")
    state = sub.add_parser("state", help="inspect one card by card id, SID, or token")
    state.add_argument("identity")
    events = sub.add_parser("events", help="show recent card events")
    events.add_argument("identity")
    events.add_argument("--limit", type=int, default=20)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    cache = Path(args.cache).expanduser().resolve()
    db = Path(args.db).expanduser().resolve() if args.db else cache / "control-plane.sqlite"
    store = Store(db)
    lease = None
    if args.command in (
        "migrate", "import", "import-reader", "import-terminals",
        "repair-card-identities",
    ):
        try:
            # Schema migration and legacy import are offline maintenance
            # operations. Sharing the serve owner lease makes it impossible to
            # rewrite the live authoritative store while requests are active.
            lease = acquire_cache_owner(cache)
        except ServeOwnerBusy as error:
            print(json.dumps({
                "ok": False,
                "error": "cache is owned by a live serve process",
                "detail": str(error),
            }, ensure_ascii=False))
            return 3
    try:
        if args.command == "migrate":
            store.initialize(allow_migrate=True)
            evidence = reconcile_conversation_evidence(cache, store)
            with store.connect() as con:
                value = {"ok": True, "schema_version": int(
                    con.execute("PRAGMA user_version").fetchone()[0]),
                    "evidence": evidence}
            if not evidence.get("ok"):
                value["ok"] = False
        elif args.command == "import":
            value = import_legacy(cache, db, allow_migrate=True)
        elif args.command == "import-reader":
            value = import_reader_state(cache, db, allow_migrate=True)
        elif args.command == "import-terminals":
            value = import_terminal_runtime(cache, db, allow_migrate=True)
        elif args.command == "repair-card-identities":
            value = store.repair_shadow_cards()
        elif args.command == "audit":
            value = store.audit()
        elif args.command == "snapshot":
            value = store.snapshot()
        elif args.command == "cards":
            value = {"cards": store.cards(include_deleted=True),
                     "workbench": store.workbench()}
        else:
            card_id = store.resolve_card_id(args.identity)
            if not card_id:
                print(json.dumps({
                    "error": "card not found", "identity": args.identity,
                }, ensure_ascii=False))
                return 2
            value = (store.public_state(card_id)
                     if args.command == "state"
                     else {"card_id": card_id,
                           "events": store.events(card_id, limit=args.limit)})
    finally:
        if lease is not None:
            lease.close()
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
    if args.command in {"migrate", "audit"} and not value.get("ok"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
