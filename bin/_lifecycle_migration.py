"""Offline DD-059 evidence migration.

The schema migration can only reshape SQLite.  Conversation identity is a
different problem: it must be rebuilt from durable Claude/Codex transcripts
and, for an already-running workbench, the exact CLI process inside the
current holder.  This module is deliberately invoked only by the maintenance
CLI while it owns the cache lease.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Iterable

from _control_plane import Store, _canonical_upstream_id, _conversation_id, _now
from _driver_identity import exact_runtime_nonce


_UUID = (
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_UUID_AT_END = re.compile(rf"({_UUID})$")
_RESUME = {
    "codex": re.compile(rf"(?:^|[ /])codex(?:\s|$).*?\bresume\s+({_UUID})\b"),
    "claude": re.compile(rf"(?:^|[ /])claude(?:\s|$).*?--resume\s+({_UUID})\b"),
}
_BIRTH_SOURCES = frozenset({"startup", "clear", "fork", "external", "import"})


def reconcile_activity_evidence(store: Store) -> dict[str, Any]:
    """Repair Card activity pointers from already-committed causal events.

    DD-059 was deployed while some foreground turns were already running.  A
    completion Hook can therefore be the first event the new schema sees.  An
    early implementation updated the Card projection but created a Turn row
    only when the start event had previously arrived.  Repair only when the
    event ledger, exact Runtime and Card pointers all agree; otherwise report
    the row instead of guessing.
    """
    repaired: list[dict[str, str]] = []
    unresolved: list[dict[str, str]] = []
    with store.transaction() as con:
        rows = con.execute(
            "SELECT c.* FROM cards c "
            "LEFT JOIN runtimes r ON r.id=c.activity_runtime_id "
            "LEFT JOIN turns t ON t.id=c.activity_turn_id "
            "WHERE (c.activity_runtime_id IS NOT NULL AND "
            "(r.id IS NULL OR r.card_id!=c.id)) OR "
            "(c.activity_turn_id IS NOT NULL AND "
            "(t.id IS NULL OR t.card_id!=c.id))"
        ).fetchall()
        for card in rows:
            card_id = str(card["id"])
            runtime_id = str(card["activity_runtime_id"] or "")
            turn_id = str(card["activity_turn_id"] or "")
            runtime = con.execute(
                "SELECT * FROM runtimes WHERE id=? AND card_id=? AND generation=?",
                (runtime_id, card_id, int(card["generation"])),
            ).fetchone()
            existing_turn = con.execute(
                "SELECT * FROM turns WHERE id=?", (turn_id,),
            ).fetchone()
            evidence = None
            if runtime and not existing_turn:
                for event in con.execute(
                        "SELECT * FROM events WHERE card_id=? AND "
                        "type IN ('TurnCompleted','TurnFailed') "
                        "ORDER BY seq DESC", (card_id,)):
                    try:
                        payload = json.loads(event["payload_json"] or "{}")
                    except (TypeError, json.JSONDecodeError):
                        continue
                    if (str(payload.get("runtime_id") or "") == runtime_id
                            and str(payload.get("turn_id") or "") == turn_id):
                        evidence = (event, payload)
                        break
            if not evidence:
                unresolved.append({
                    "card_id": card_id,
                    "runtime_id": runtime_id,
                    "turn_id": turn_id,
                })
                continue
            event, _payload = evidence
            outcome = "completed" if event["type"] == "TurnCompleted" else "failed"
            con.execute(
                "INSERT INTO turns"
                "(id,card_id,conversation_id,runtime_id,upstream_turn_id,"
                "started_at,finished_at,outcome) VALUES(?,?,?,?,?,?,?,?)",
                (
                    turn_id, card_id,
                    runtime["conversation_id"] or card["current_conversation_id"],
                    runtime_id, turn_id, event["created_at"],
                    event["created_at"], outcome,
                ),
            )
            store._event(
                con, "MigrationTurnRecovered", card_id=card_id,
                attempt_id=card["current_attempt_id"],
                generation=int(card["generation"]),
                payload={
                    "runtime_id": runtime_id,
                    "turn_id": turn_id,
                    "source_event_id": event["event_id"],
                },
                event_id="migration::dd059::recovered-turn::" + turn_id,
            )
            repaired.append({
                "card_id": card_id,
                "runtime_id": runtime_id,
                "turn_id": turn_id,
            })
    return {
        "ok": not unresolved,
        "repaired": repaired,
        "unresolved": unresolved,
    }


def verified_transcript(path: os.PathLike[str] | str,
                        expected_agent: str | None = None) -> dict[str, str] | None:
    """Return physical Agent/SID proof, never an identity guessed from a path.

    Codex proves itself with its ``session_meta.payload.id`` row.  Claude proves
    itself with an emitted ``sessionId``.  The UUID must also match the file
    name, which rejects copied, renamed and cross-Agent legacy paths.
    """
    target = Path(str(path or "")).expanduser()
    match = _UUID_AT_END.search(target.stem)
    if not match or not target.is_file():
        return None
    filename_sid = match.group(1).lower()
    codex_sid = ""
    claude_sid = ""
    try:
        with target.open(encoding="utf-8", errors="replace") as handle:
            for index, line in enumerate(handle):
                if index >= 128:
                    break
                try:
                    row = json.loads(line)
                except (TypeError, json.JSONDecodeError):
                    continue
                if row.get("type") == "session_meta":
                    payload = row.get("payload") or {}
                    codex_sid = str(
                        payload.get("id") or payload.get("session_id") or ""
                    ).lower()
                session_id = str(row.get("sessionId") or "").lower()
                if session_id:
                    claude_sid = session_id
                if codex_sid or claude_sid:
                    break
    except OSError:
        return None
    if codex_sid == filename_sid and not claude_sid:
        agent = "codex"
    elif claude_sid == filename_sid and not codex_sid:
        agent = "claude"
    else:
        return None
    if expected_agent and agent != str(expected_agent).lower():
        return None
    return {"agent": agent, "sid": filename_sid, "path": str(target.resolve())}


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _processes() -> dict[int, dict[str, Any]]:
    """One portable-enough macOS/Linux process snapshot for offline adoption."""
    rows: dict[int, dict[str, Any]] = {}
    try:
        result = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,lstart=,command="],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return rows
    if result.returncode != 0:
        return rows
    for raw in result.stdout.splitlines():
        fields = raw.strip().split(None, 7)
        if len(fields) < 8:
            continue
        try:
            pid, ppid = int(fields[0]), int(fields[1])
        except ValueError:
            continue
        rows[pid] = {
            "pid": pid,
            "ppid": ppid,
            "started_at": " ".join(fields[2:7]),
            "command": fields[7],
        }
    return rows


def _tmux_panes(namespace: str) -> dict[str, dict[str, Any]]:
    try:
        result = subprocess.run(
            ["tmux", "-L", namespace, "list-panes", "-a", "-F",
             "#{session_name}\t#{pane_id}\t#{pane_pid}"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    panes: dict[str, dict[str, Any]] = {}
    if result.returncode != 0:
        return panes
    for raw in result.stdout.splitlines():
        fields = raw.split("\t")
        if len(fields) != 3:
            continue
        try:
            pane_pid = int(fields[2])
        except ValueError:
            continue
        panes[fields[0]] = {"pane": fields[1], "pane_pid": pane_pid}
    return panes


def _descendant_agent(processes: dict[int, dict[str, Any]], root_pid: int,
                      agent: str) -> dict[str, Any] | None:
    children: dict[int, list[int]] = defaultdict(list)
    for pid, row in processes.items():
        children[int(row["ppid"])].append(pid)
    queue = deque((pid, 1) for pid in children.get(root_pid, ()))
    candidates: list[tuple[int, int, dict[str, Any]]] = []
    while queue:
        pid, depth = queue.popleft()
        row = processes.get(pid)
        if not row:
            continue
        command = str(row.get("command") or "")
        executable = command.split(None, 1)[0] if command else ""
        base = Path(executable).name.lower()
        if base == agent or base.startswith(agent + "-"):
            candidates.append((depth, pid, row))
        for child in children.get(pid, ()):
            queue.append((child, depth + 1))
    if not candidates:
        return None
    return min(candidates, key=lambda item: (item[0], item[1]))[2]


def _find_transcript(cache: Path, agent: str, sid: str,
                     known_paths: Iterable[str]) -> dict[str, str] | None:
    for raw in known_paths:
        proof = verified_transcript(raw, agent)
        if proof and proof["sid"] == sid:
            return proof
    meta = _read_json(cache / "sessions" / f"{sid}.json")
    proof = verified_transcript(str(meta.get("source_file") or ""), agent)
    if proof and proof["sid"] == sid:
        return proof
    if agent == "codex":
        root = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex")) / "sessions"
        pattern = f"**/*{sid}.jsonl"
    else:
        root = Path(os.environ.get("STRAY_PROJECTS_DIR") or
                    (Path.home() / ".claude" / "projects"))
        pattern = f"*/{sid}.jsonl"
    try:
        for path in root.glob(pattern):
            proof = verified_transcript(path, agent)
            if proof and proof["sid"] == sid:
                return proof
    except OSError:
        pass
    return None


def discover_live_drivers(cache_dir: os.PathLike[str] | str,
                          store: Store) -> list[dict[str, Any]]:
    """Prove the exact interactive CLI currently held by every Card holder."""
    cache = Path(cache_dir).expanduser().resolve()
    processes = _processes()
    runtimes = store.terminal_runtimes()
    holders = {
        str(row.get("id") or ""): row
        for row in store.terminal_holders(states=("active",))
    }
    panes_by_namespace: dict[str, dict[str, dict[str, Any]]] = {}
    with store.connection() as con:
        paths_by_card = defaultdict(list)
        for row in con.execute(
                "SELECT card_id,transcript_path FROM sessions "
                "WHERE transcript_path IS NOT NULL"):
            paths_by_card[str(row["card_id"])].append(str(row["transcript_path"]))
        cards = {
            str(row["id"]): dict(row)
            for row in con.execute("SELECT * FROM cards")
        }
    found: list[dict[str, Any]] = []
    for runtime in runtimes:
        card_id = str(runtime.get("card_id") or "")
        if runtime.get("kind") != "card" or not card_id:
            continue
        holder = holders.get(str(runtime.get("holder_id") or ""))
        namespace = str(runtime.get("holder_namespace") or "stray")
        holder_name = str(runtime.get("holder_name") or "")
        if not holder or not holder_name:
            continue
        if namespace not in panes_by_namespace:
            panes_by_namespace[namespace] = _tmux_panes(namespace)
        panes = panes_by_namespace[namespace]
        pane = panes.get(holder_name)
        if not pane:
            continue
        agent = str(runtime.get("agent") or cards.get(card_id, {}).get("agent") or "").lower()
        if agent not in _RESUME:
            continue
        driver = _descendant_agent(processes, int(pane["pane_pid"]), agent)
        if not driver:
            continue
        command = str(driver.get("command") or "")
        match = _RESUME[agent].search(command)
        sid = (match.group(1).lower() if match else
               str(runtime.get("session_id") or "").lower())
        proof = _find_transcript(cache, agent, sid, paths_by_card.get(card_id, ()))
        if not proof:
            continue
        found.append({
            **proof,
            "card_id": card_id,
            "generation": int(runtime.get("generation") or 0),
            "holder_id": str(runtime.get("holder_id") or ""),
            "driver_pid": int(driver["pid"]),
            "driver_started_at": str(driver["started_at"]),
            "observed_at": _now(),
        })
    return found


def reconcile_conversation_evidence(
        cache_dir: os.PathLike[str] | str, store: Store, *,
        live_drivers: Iterable[dict[str, Any]] | None = None,
        ) -> dict[str, Any]:
    """Rebuild canonical Conversations and adopt exact live Runtimes.

    This operation is idempotent and intentionally conservative.  A historical
    ``resume`` alias without its own transcript stays raw; only a birth
    boundary or a currently proven CLI may promote it to a Conversation.
    """
    cache = Path(cache_dir).expanduser().resolve()
    store.initialize()
    live = list(live_drivers) if live_drivers is not None else discover_live_drivers(cache, store)
    candidates: list[dict[str, Any]] = []
    rejected_paths: list[dict[str, str]] = []
    with store.connection() as con:
        sessions = [dict(row) for row in con.execute(
            "SELECT * FROM sessions ORDER BY card_id,ordinal,sid")]
        known_cards = {str(row[0]) for row in con.execute("SELECT id FROM cards")}
    for session in sessions:
        if str(session.get("source") or "") not in _BIRTH_SOURCES:
            continue
        sid = str(session.get("sid") or "").lower()
        agent = str(session.get("agent") or "").lower()
        paths = [str(session.get("transcript_path") or "")]
        meta = _read_json(cache / "sessions" / f"{sid}.json")
        paths.append(str(meta.get("source_file") or ""))
        proof = next((item for item in (
            verified_transcript(path, agent) for path in paths if path
        ) if item and item["sid"] == sid), None)
        if proof:
            candidates.append({
                **proof, "card_id": str(session["card_id"]),
                "boundary": str(session.get("source") or "import"),
                "created_at": str(session.get("started_at") or _now()),
            })
        elif str(session.get("transcript_path") or ""):
            rejected_paths.append({"sid": sid, "card_id": str(session["card_id"])})
    for driver in live:
        card_id = str(driver.get("card_id") or "")
        proof = verified_transcript(str(driver.get("path") or ""),
                                    str(driver.get("agent") or ""))
        if not proof or proof["sid"] != str(driver.get("sid") or "").lower():
            continue
        if card_id not in known_cards:
            continue
        candidates.append({
            **proof, "card_id": card_id, "boundary": "startup",
            "created_at": str(driver.get("observed_at") or _now()),
        })

    owners: dict[tuple[str, str], set[str]] = defaultdict(set)
    for item in candidates:
        owners[(item["agent"], item["sid"])].add(item["card_id"])
    conflicts = [
        {"agent": agent, "sid": sid, "card_ids": sorted(card_ids)}
        for (agent, sid), card_ids in owners.items() if len(card_ids) != 1
    ]
    conflict_keys = {(item["agent"], item["sid"]) for item in conflicts}
    evidence: dict[tuple[str, str], dict[str, Any]] = {}
    for item in candidates:
        key = (item["agent"], item["sid"])
        if key not in conflict_keys:
            evidence[key] = item

    changed_cards: set[str] = set()
    removed_conversations = 0
    with store.transaction() as con:
        # First remove only Conversations that fail physical verification or
        # whose durable file proves a different Agent/SID.  Raw aliases remain.
        invalid_ids: list[str] = []
        for row in con.execute("SELECT * FROM conversations").fetchall():
            proof = verified_transcript(row["transcript_path"], row["agent"])
            key = (str(row["agent"]).lower(),
                   str(row["canonical_upstream_id"]).split("::", 1)[-1].lower())
            owner = evidence.get(key)
            if (not proof or proof["sid"] != key[1]
                    or (owner and owner["card_id"] != row["card_id"])):
                invalid_ids.append(str(row["id"]))
        for conversation_id in invalid_ids:
            con.execute(
                "UPDATE cards SET current_conversation_id=NULL "
                "WHERE current_conversation_id=?", (conversation_id,))
            con.execute(
                "UPDATE conversation_aliases SET conversation_id=NULL,persistent=0 "
                "WHERE conversation_id=?", (conversation_id,))
            con.execute("UPDATE runtimes SET conversation_id=NULL WHERE conversation_id=?",
                        (conversation_id,))
            con.execute("UPDATE turns SET conversation_id=NULL WHERE conversation_id=?",
                        (conversation_id,))
            removed_conversations += con.execute(
                "DELETE FROM conversations WHERE id=?", (conversation_id,)).rowcount

        # A polluted path must not stay available to resume fallback after its
        # invalid Conversation has been removed.
        for session in sessions:
            raw_path = str(session.get("transcript_path") or "")
            if raw_path and not verified_transcript(raw_path, session.get("agent")):
                con.execute("UPDATE sessions SET transcript_path=NULL WHERE sid=?",
                            (session["sid"],))

        for item in evidence.values():
            canonical = _canonical_upstream_id(item["agent"], item["path"])
            conversation_id = _conversation_id(item["agent"], canonical)
            con.execute(
                "INSERT INTO conversations"
                "(id,card_id,agent,canonical_upstream_id,transcript_path,boundary,created_at) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(agent,canonical_upstream_id) DO UPDATE SET "
                "transcript_path=excluded.transcript_path",
                (conversation_id, item["card_id"], item["agent"], canonical,
                 item["path"], item["boundary"], item["created_at"]),
            )
            con.execute(
                "UPDATE sessions SET transcript_path=? WHERE sid=? AND card_id=?",
                (item["path"], item["sid"], item["card_id"]),
            )
            source_row = con.execute(
                "SELECT source,started_at FROM sessions WHERE sid=? AND card_id=?",
                (item["sid"], item["card_id"]),
            ).fetchone()
            source = str(source_row["source"] if source_row else item["boundary"])
            observed = str(source_row["started_at"] if source_row else item["created_at"])
            con.execute(
                "INSERT INTO conversation_aliases"
                "(agent,raw_session_id,conversation_id,card_id,source,persistent,observed_at) "
                "VALUES(?,?,?,?,?,1,?) ON CONFLICT(agent,raw_session_id) DO UPDATE SET "
                "conversation_id=excluded.conversation_id,card_id=excluded.card_id,"
                "persistent=1,observed_at=excluded.observed_at",
                (item["agent"], item["sid"], conversation_id,
                 item["card_id"], source, observed),
            )

        live_by_card = {str(item.get("card_id") or ""): item for item in live}
        for card in con.execute("SELECT * FROM cards").fetchall():
            card_id = str(card["id"])
            selected = None
            live_item = live_by_card.get(card_id)
            if live_item:
                selected = evidence.get((str(live_item.get("agent") or "").lower(),
                                         str(live_item.get("sid") or "").lower()))
            if not selected and card["current_session_id"]:
                for agent in (str(card["agent"] or "").lower(), "codex", "claude"):
                    selected = evidence.get((agent, str(card["current_session_id"]).lower()))
                    if selected and selected["card_id"] == card_id:
                        break
                    selected = None
            current = None
            if card["current_conversation_id"]:
                current = con.execute(
                    "SELECT * FROM conversations WHERE id=? AND card_id=?",
                    (card["current_conversation_id"], card_id),
                ).fetchone()
            if selected:
                canonical = _canonical_upstream_id(selected["agent"], selected["path"])
                selected_id = _conversation_id(selected["agent"], canonical)
            elif current:
                selected_id = str(current["id"])
            else:
                fallback = con.execute(
                    "SELECT id FROM conversations WHERE card_id=? "
                    "ORDER BY created_at DESC,id DESC LIMIT 1", (card_id,),
                ).fetchone()
                selected_id = str(fallback["id"]) if fallback else None
            if selected_id != card["current_conversation_id"]:
                con.execute(
                    "UPDATE cards SET current_conversation_id=?,updated_at=? WHERE id=?",
                    (selected_id, _now(), card_id),
                )
                changed_cards.add(card_id)
                store._event(
                    con, "MigrationConversationReconciled", card_id=card_id,
                    attempt_id=card["current_attempt_id"],
                    generation=int(card["generation"]),
                    payload={"conversation_id": selected_id},
                    event_id=f"migration::dd059::conversation::{card_id}::{selected_id or 'none'}",
                )

    registered = 0
    adopted = 0
    runtime_errors: list[dict[str, str]] = []
    for driver in live:
        card_id = str(driver.get("card_id") or "")
        proof = verified_transcript(str(driver.get("path") or ""),
                                    str(driver.get("agent") or ""))
        if not proof:
            continue
        state = store.card(card_id) or {}
        if (state.get("deleted_at") or state.get("work_state") != "active"
                or int(state.get("generation") or 0) != int(driver.get("generation") or 0)):
            continue
        canonical = _canonical_upstream_id(proof["agent"], proof["path"])
        conversation_id = _conversation_id(proof["agent"], canonical)
        try:
            existing = next((
                row for row in store.agent_runtimes(live_only=True)
                if str(row.get("card_id") or "") == card_id
            ), None)
            if existing:
                same_driver = (
                    int(existing.get("generation") or 0) == int(driver["generation"])
                    and int(existing.get("driver_pid") or 0) == int(driver["driver_pid"])
                    and str(existing.get("driver_started_at") or "")
                    == str(driver["driver_started_at"])
                    and str(existing.get("holder_id") or "")
                    == str(driver["holder_id"])
                )
                if same_driver:
                    with store.transaction() as con:
                        con.execute(
                            "UPDATE runtimes SET conversation_id=? WHERE id=?",
                            (conversation_id, existing["id"]),
                        )
                    adopted += 1
                    continue
                # The maintenance snapshot proves a different exact foreground
                # CLI now owns this Card.  Close only the stale ledger row; the
                # holder/driver itself is never killed by data migration.
                store.apply_lifecycle(
                    card_id, "DriverExited", reason="migration_replaced_runtime",
                    runtime_id=str(existing["id"]),
                    expected_generation=int(existing["generation"]),
                    observed_at=str(driver.get("observed_at") or _now()),
                    event_id=("migration::dd059::runtime-replaced::" +
                              str(existing["id"])),
                )
            store.register_runtime(
                card_id=card_id, generation=int(driver["generation"]),
                agent=proof["agent"], driver_pid=int(driver["driver_pid"]),
                driver_started_at=str(driver["driver_started_at"]),
                holder_id=str(driver["holder_id"]),
                runtime_nonce=exact_runtime_nonce(
                    generation=int(driver["generation"]),
                    agent=proof["agent"],
                    driver_pid=int(driver["driver_pid"]),
                    driver_started_at=str(driver["driver_started_at"]),
                    holder_id=str(driver["holder_id"]),
                ),
                conversation_id=conversation_id,
                observed_at=str(driver.get("observed_at") or _now()),
                event_id=("migration::dd059::runtime::" + card_id + "::" +
                          str(driver["driver_pid"]) + "::" +
                          str(driver["driver_started_at"])),
            )
            registered += 1
        except Exception as error:  # reported; caller decides whether to cut over
            runtime_errors.append({"card_id": card_id, "error": str(error)})

    activity = reconcile_activity_evidence(store)

    return {
        "ok": not conflicts and not runtime_errors and activity["ok"],
        "verified_conversations": len(evidence),
        "removed_invalid_conversations": removed_conversations,
        "rejected_paths": rejected_paths,
        "ownership_conflicts": conflicts,
        "live_drivers": len(live),
        "registered_runtimes": registered,
        "adopted_runtimes": adopted,
        "runtime_errors": runtime_errors,
        "activity_evidence": activity,
        "changed_cards": sorted(changed_cards),
    }
