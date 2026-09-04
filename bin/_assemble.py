#!/usr/bin/env python3
"""DD-033: the mechanical Layer-2 assembler — classify without the AI.

North star (2026-06-04): a work unit IS one session, so the global
dashboard needs no cross-session intelligence. This module deterministically
assembles cache/dashboard.json from per-session Layer-1 summaries:

    one eligible session  →  one card (id = card::<sid>)
    cards grouped by cwd  →  workspaces
    prior dashboard       →  name stability + tasks/artifacts monotone floor

Eligibility gate (replicates the implicit rule of the AI flow, where cold
summaries were never fed to the model and cards survived only via PRIOR
carry-forward):

    a session becomes a card iff it has a Layer-1 summary AND
      (it is hot  OR  it already has a card in PRIOR)
    AND it is not session-tombstoned (user deleted/archived, untouched since)
    AND (user_turns >= MIN_TURNS  OR  user-created  OR  already in PRIOR)

Without this gate the ~160 summaries on disk would flood the ~25-card
dashboard, and the 53 legacy id-only delete tombstones (whose sessions we
can't recover) would resurrect.

Everything here is a pure function of its arguments — disk I/O lives in
assemble_main() (and in classify.py, which remains the CLI entry point).
Parsing helpers are imported from classify (the surviving, non-AI half).
"""

from __future__ import annotations

import json
import os
import sys

import classify as c
import _resources  # DD-035 S1: canonical type/identity from URL grammar
import _cards      # DD-046: card id ⊥ session id (reverse index sid → card_id)

# DD-046: the card-identity registry. Empty until codex cards populate it
# (Phase 1); an empty store makes every assemble lookup fall back to
# card::<sid>, i.e. today's behavior.
CARDS_JSON = str(c.CACHE_DIR / "cards.json")


# ---------- small pure helpers ----------------------------------------------


def parse_blockers_from_fm(raw_fm: str) -> list[str]:
    """Extract the `blockers:` list (plain strings) from raw frontmatter.
    Same hand-rolled, zero-dep style as classify.parse_artifacts_from_fm."""
    if not raw_fm or "blockers:" not in raw_fm:
        return []
    out: list[str] = []
    in_block = False
    for line in raw_fm.splitlines():
        stripped = line.rstrip()
        if stripped and not line[0].isspace():
            if in_block:
                break
            if stripped.startswith("blockers:"):
                in_block = True
            continue
        if not in_block:
            continue
        s = stripped.lstrip()
        if s.startswith("- "):
            val = c._yaml_scalar(s[2:].strip())
            if val:
                out.append(val)
    return out


def first_sentence(text: str, max_len: int = 40) -> str:
    """First sentence of a body section, for the name-fallback ladder."""
    t = " ".join((text or "").split())
    if not t:
        return ""
    for i, ch in enumerate(t):
        if ch in "。!?！？.;；":
            t = t[:i]
            break
    t = t.strip()
    return t if len(t) <= max_len else t[:max_len].rstrip() + "…"


def derive_status(fm: dict) -> str:
    """DD-013 rule, degenerate single-session form."""
    sg = (fm.get("status_guess") or "active").strip().lower()
    if sg == "done":
        return "done"
    if sg in ("paused", "abandoned"):
        return "paused"
    return "active"


def assign_level(init: dict) -> str:
    """DD-014 minus `thread` (removed per DD-033 / north star)."""
    if init.get("sealed"):
        return "card"
    if (len(init.get("tasks") or []) <= 1 and not init.get("artifacts")
            and not init.get("blockers")):
        return "chip"
    return "card"


def compute_auto_anchor(prior_init: dict | None, fm: dict, body: str,
                        created_ent: dict | None,
                        ws_name: str) -> tuple[str, bool]:
    """DD-037: the AI-chosen 主标题 (stable memory point), independent of any
    user override. Frozen the moment the card gets its first real Layer-1 title
    (the initial mission); thereafter carried byte-for-byte. Returns
    (auto_anchor, frozen).

    The frozen carry reads the prior card's `anchor_auto` (NOT `name`) so a
    user-set 主标题 never pollutes the AI track — clearing the override then
    restores this value. `name` is the migration fallback for pre-DD-037 cards
    that have no `anchor_auto` yet.

    Ladder:
      prior already frozen → carry `anchor_auto` byte-for-byte (locked)
      not frozen + title   → ★FREEZE★ anchor = title[:60]
      not frozen, no title → temp name (refinable): prior auto → 目标首句 →
                             created slug / workspace name
    """
    prior_auto = ((prior_init or {}).get("anchor_auto")
                  or (prior_init or {}).get("name") or "").strip()
    if (prior_init or {}).get("anchor_frozen") and prior_auto:
        return prior_auto, True
    title = (fm.get("title") or "").strip()
    if title:
        return title[:60], True
    if prior_auto:
        return prior_auto, False
    goal = first_sentence(c._body_section(body, "目标", "Goal"))
    if goal:
        return goal, False
    return ((created_ent or {}).get("slug") or ws_name), False


# ---------- tasks / artifacts: monotone merge vs PRIOR -----------------------
# Single-session ports of classify.aggregate_tasks / aggregate_artifacts
# (steps 1-2 of each; there is no "AI continuation" step 3 any more).


def merge_tasks(prior_init: dict | None, fm_tasks: list[dict],
                now_iso: str) -> list[dict]:
    """PRIOR tasks are the floor (never deleted, terminal never reverted);
    summary tasks insert new ids and may push pending → terminal.
    Shrink guard: if the merge would somehow lose entries, keep PRIOR."""
    prior_init = prior_init or {}
    merged: dict[str, dict] = {}
    for pt in (prior_init.get("tasks") or []):
        if not pt.get("title"):
            continue
        pid = pt.get("id") or c.slugify_task_title(pt["title"])
        merged[pid] = c._normalize_task(pt, pid, default_terminal_at=now_iso)
    for t in fm_tasks:
        if not t.get("title"):
            continue
        tid = c.slugify_task_title(t["title"])
        sess_status = t.get("status", "pending")
        cur = merged.get(tid)
        if cur is None:
            rec = {"id": tid, "title": t["title"], "status": sess_status}
            if sess_status in c.TASK_TERMINAL:
                rec["terminal_at"] = now_iso
                if t.get("evidence"):
                    rec["evidence"] = t["evidence"][:80]
            merged[tid] = rec
        else:
            cur["title"] = t["title"]
            if cur.get("status") == "pending" and sess_status in c.TASK_TERMINAL:
                cur["status"] = sess_status
                cur["terminal_at"] = now_iso
                if t.get("evidence"):
                    cur["evidence"] = t["evidence"][:80]
    prior_count = len([t for t in (prior_init.get("tasks") or [])
                       if t.get("title")])
    if len(merged) < prior_count:
        return list(prior_init.get("tasks") or [])
    return c._ordered_records(merged, prior_init)


def merge_artifacts(prior_init: dict | None, fm_arts: list[dict],
                    sess_la: str, hidden: set[str]) -> list[dict]:
    """PRIOR artifacts are the floor; summary artifacts add/advance status
    (terminal-monotone). DD-021 source filters: `commit` and url-less `doc`
    entries evaporate. User-hidden keys stay hidden. Cap 20, open-first."""
    prior_init = prior_init or {}
    merged: dict[str, dict] = {}

    def absorb(art: dict, source_recency: str) -> None:
        # DD-035 S1: fix `type` + stamp `identity` from the URL grammar BEFORE
        # keying, so the cr/deployment label split collapses onto one resource.
        _resources.canonicalize(art)
        atype = (art.get("type") or "").strip().lower()
        if atype == "commit":
            return
        if atype == "doc":
            u = (art.get("url") or "").strip().lower()
            if not (u.startswith("http://") or u.startswith("https://")):
                return
        k = c.artifact_key(art)
        if not k:
            return
        cur = merged.get(k)
        if cur is None:
            merged[k] = dict(art)
            if source_recency and not merged[k].get("last_mentioned_at"):
                merged[k]["last_mentioned_at"] = source_recency
            return
        # A mechanically harvested URL deliberately starts with a weak title
        # such as "MR 123". A later Layer-1 summary must be allowed to restore
        # its human overview; the fallback must never become sticky prior state.
        if (_resources.is_placeholder_title(cur)
                and art.get("title")
                and not _resources.is_placeholder_title(art)):
            cur["title"] = art["title"]
        for f in ("type", "title", "ref_id", "url", "identity", "res_ctx"):
            if not cur.get(f) and art.get(f):
                cur[f] = art[f]
        provenance = list(cur.get("provenance") or [])
        for source in art.get("provenance") or []:
            if source and source not in provenance:
                provenance.append(source)
        if provenance:
            cur["provenance"] = provenance
        a_lm = art.get("last_mentioned_at") or source_recency or ""
        if a_lm and a_lm > (cur.get("last_mentioned_at") or ""):
            cur["last_mentioned_at"] = a_lm
        cur_status = (cur.get("status") or "").lower()
        new_status = (art.get("status") or "").lower()
        if cur_status in c.ARTIFACT_TERMINAL or not new_status:
            return
        if new_status in c.ARTIFACT_TERMINAL:
            cur["status"] = new_status
            return
        if (c._ARTIFACT_STATUS_PRIORITY.get(new_status, 0)
                >= c._ARTIFACT_STATUS_PRIORITY.get(cur_status, 0)):
            cur["status"] = new_status

    for art in (prior_init.get("artifacts") or []):
        absorb(art, prior_init.get("last_activity_at") or "")
    for art in fm_arts:
        absorb(art, sess_la)
    if hidden:
        merged = {k: v for k, v in merged.items() if k not in hidden}
    if len(merged) > 20:
        merged = dict(sorted(
            merged.items(),
            key=lambda kv: kv[1].get("last_mentioned_at") or "",
            reverse=True)[:20])

    def sort_key(a: dict) -> tuple:
        terminal = 1 if (a.get("status") or "").lower() in c.ARTIFACT_TERMINAL else 0
        return (terminal, c._neg_iso(a.get("last_mentioned_at")))

    return sorted(merged.values(), key=sort_key)


# ---------- the assembler ----------------------------------------------------


def build_card(sid: str, fm: dict, body: str, raw_fm: str,
               prior_init: dict | None, created_ent: dict | None,
               hidden_by_init: dict[str, set[str]], now_iso: str,
               anchor_overrides: dict[str, str] | None = None,
               sid_to_card: dict[str, str] | None = None,
               sid_to_agent: dict[str, str] | None = None,
               sid_to_artifacts: dict[str, list[dict]] | None = None) -> dict:
    """One session → one card. Field sources per DD-033's table."""
    cwd = fm.get("cwd") or ""
    ws_name = c._ws_name_for_cwd(cwd)
    # DD-046: card id ⊥ session id. A card registered in _cards (e.g. a codex
    # card, whose id was minted as card::<uuid4> before its sid was known) owns
    # this sid → build under that id. Otherwise the id is the deterministic
    # card::<sid> (every existing card, and any wild/un-registered session).
    # With an empty registry this is byte-for-byte the old behavior.
    cid = ((sid_to_card or {}).get(sid)
           or (created_ent or {}).get("card_id")
           or ("card::" + sid))
    # hidden_artifacts overrides may be keyed by the prior (pre-migration)
    # id or by the canonical card::<sid> — honor both.
    hidden = set(hidden_by_init.get(cid) or set())
    if prior_init and prior_init.get("id"):
        hidden |= hidden_by_init.get(prior_init["id"]) or set()

    # DD-037: the 主标题 (anchor). The AI auto-derives + freezes it at the first
    # real title (the initial mission); thereafter it never auto-renames. A user
    # who refreshes the title (↻ 刷新主标题) sets an override that wins over the
    # auto track — `anchor_auto` is kept intact so dropping the override falls
    # back to the AI value. Override may be keyed by card::<sid> or a prior id.
    anchor_auto, anchor_frozen = compute_auto_anchor(
        prior_init, fm, body, created_ent, ws_name)
    override = ((anchor_overrides or {}).get(cid) or
                (anchor_overrides or {}).get((prior_init or {}).get("id")) or "")
    anchor = override[:60] if override else anchor_auto
    init: dict = {
        "id": cid,
        "name": anchor,
        "anchor_auto": anchor_auto,
        # DD-045: which agent drives this card (claude / codex) — surfaced on the
        # card face so the two are distinguishable. Falls back to the prior value
        # then claude (every pre-DD-045 card is claude).
        "agent": (sid_to_agent or {}).get(sid) or (prior_init or {}).get("agent") or "claude",
        "status": derive_status(fm),
        "summary": c._body_section(body, "目标", "Goal") or
                   (prior_init or {}).get("summary", ""),
        "progress": c._body_section(body, "当前状态", "Current state",
                                    "Current Status") or
                    (prior_init or {}).get("progress", ""),
        "tasks": merge_tasks(prior_init, c.parse_tasks_from_fm(raw_fm), now_iso),
        "sessions": [sid],
        "linked_cwds": [cwd] if cwd else [],
        "last_activity_at": fm.get("last_activity_at") or now_iso,
    }
    # Parentage is durable registry data, not a transient UI/code-location overlay.
    # Persist it in dashboard.json so a serve/page restart restores card families
    # before any git cache or live message has warmed up.
    if (created_ent or {}).get("parent"):
        init["parent_session_id"] = created_ent["parent"]
    if anchor_frozen:
        init["anchor_frozen"] = True
    # DD-037: subtitle = the live Layer-1 title (the moving "current focus").
    # Only carried when it actually differs from the frozen anchor — early life
    # (title just froze the anchor) shows one line, divergence shows two.
    title = (fm.get("title") or "").strip()
    if title and title[:60] != anchor:
        init["subtitle"] = title[:80]
    # Layer-1's top-level artifacts are an explicit, bounded declaration of
    # the Session's delivery resources.  Preserve that server-owned provenance
    # so DD-058 can keep a cross-/nested-repository MR in the Delivery Map even
    # when its repository name differs from the Card's workspace root.  Raw
    # transcript URL harvesting remains weaker evidence and is merged below.
    declared = []
    for artifact in c.parse_artifacts_from_fm(raw_fm):
        artifact = dict(artifact)
        provenance = list(artifact.get("provenance") or [])
        if "delivery_declaration" not in provenance:
            provenance.append("delivery_declaration")
        artifact["provenance"] = provenance
        declared.append(artifact)
    discovered = declared + list((sid_to_artifacts or {}).get(sid) or [])
    arts = merge_artifacts(prior_init, discovered,
                           fm.get("last_activity_at") or "", hidden)
    if arts:
        init["artifacts"] = arts
    blockers = parse_blockers_from_fm(raw_fm)
    if blockers:
        init["blockers"] = blockers
    if (fm.get("scan_line") or "").strip():
        init["scan_line"] = fm["scan_line"].strip()[:80]
    if (fm.get("next_step") or "").strip():
        init["next_step"] = fm["next_step"].strip()
    if (fm.get("awaiting_user") or "").strip():
        init["awaiting_user"] = fm["awaiting_user"].strip()
    signal = (fm.get("resource_map_signal") or "none").strip().lower()
    if signal not in {"none", "refresh"}:
        signal = "none"
    init["resource_map_signal"] = signal
    init["resource_map_signal_at"] = (
        fm.get("updated_at") or fm.get("last_activity_at") or now_iso
    )
    if signal != "none" and (fm.get("resource_map_reason") or "").strip():
        init["resource_map_reason"] = fm["resource_map_reason"].strip()[:100]
    init["level"] = assign_level(init)
    prior_level = (prior_init or {}).get("level")
    if init["level"] == prior_level and (prior_init or {}).get("level_set_at"):
        init["level_set_at"] = prior_init["level_set_at"]
    else:
        init["level_set_at"] = now_iso
    return init


def assemble(all_summaries: list, prior: dict | None, created_map: dict,
             deleted_ids: list[str], archived_ids: set[str],
             tomb_sids: dict[str, str], hidden_by_init: dict[str, set[str]],
             now_iso: str, *, hot_hours: int | None = None,
             min_turns: int | None = None,
             anchor_overrides: dict[str, str] | None = None,
             sid_to_card: dict[str, str] | None = None,
             sid_to_agent: dict[str, str] | None = None,
             sid_to_artifacts: dict[str, list[dict]] | None = None) -> dict:
    """Assemble the full mindmap. Pure: every input is an argument.

    all_summaries: [(sid, fm, body, raw_fm)] — classify.collect_summaries()
    prior:         previous dashboard.json dict (or None)
    created_map:   {sid: {parent, slug}} — classify.load_created_cards_map()
    deleted_ids / archived_ids: id-level tombstones
    tomb_sids:     {sid: tombstoned_at} — session-level tombstones (archive ∪
                   delete, latest wins); a session is dead while
                   last_activity_at <= tombstoned_at
    """
    from datetime import datetime, timezone
    hot_hours = hot_hours if hot_hours is not None else c.HOT_HOURS
    min_turns = min_turns if min_turns is not None else c.MIN_TURNS
    dead_ids = set(deleted_ids or []) | set(archived_ids or set())
    now_dt = datetime.fromisoformat(now_iso.replace("Z", "+00:00")) \
        if now_iso else datetime.now(timezone.utc)

    # PRIOR indexes: live cards by contributing session; sealed cards verbatim.
    prior_by_sid: dict[str, dict] = {}
    prior_sealed: list[tuple[str, str, dict]] = []   # (ws_name, ws_cwd, init)
    for w in ((prior or {}).get("workspaces") or []):
        for i in (w.get("initiatives") or []):
            if i.get("sealed"):
                prior_sealed.append((w.get("name") or "misc",
                                     w.get("cwd") or "", i))
                continue
            for s in (i.get("sessions") or []):
                prior_by_sid.setdefault(s, i)

    def session_tombstoned(sid: str, fm: dict) -> bool:
        ts = tomb_sids.get(sid)
        return bool(ts) and (fm.get("last_activity_at") or "") <= ts

    # ---- 1. eligibility + one card per session ----
    cards: list[dict] = []
    cwd_of: dict[str, str] = {}
    for sid, fm, body, raw_fm in all_summaries:
        prior_init = prior_by_sid.get(sid)
        created_ent = created_map.get(sid)
        if session_tombstoned(sid, fm):
            continue
        if prior_init is None and not c.is_hot(fm, now_dt):
            continue   # the gate: cold + never carded → never a card
        if prior_init is None and created_ent is None:
            try:
                if int(fm.get("user_turns", "0") or "0") < min_turns:
                    continue
            except (TypeError, ValueError):
                pass
        card = build_card(sid, fm, body, raw_fm, prior_init, created_ent,
                          hidden_by_init, now_iso, anchor_overrides,
                          sid_to_card=sid_to_card, sid_to_agent=sid_to_agent,
                          sid_to_artifacts=sid_to_artifacts)
        if card["id"] in dead_ids or (prior_init or {}).get("id") in dead_ids:
            continue
        cards.append(card)
        cwd_of[sid] = fm.get("cwd") or ""

    # ---- 1b. carry-forward guard: a PRIOR live card whose summary file is
    # GONE (disk incident, manual deletion) must not silently vanish — that
    # would also purge its name/tasks from the next round's PRIOR, losing
    # them forever. Carry it verbatim, exactly like the old flow did.
    summarized = {sid for sid, _fm, _b, _r in all_summaries}
    carried: list[tuple[str, str, dict]] = []   # (ws_name, ws_cwd, init)
    for w in ((prior or {}).get("workspaces") or []):
        for i in (w.get("initiatives") or []):
            if i.get("sealed"):
                continue
            sids = i.get("sessions") or []
            if not sids or any(s in summarized for s in sids):
                continue   # has a summary → already handled (built or gated)
            if i.get("id") in dead_ids:
                continue
            la = i.get("last_activity_at") or ""
            if all(tomb_sids.get(s) and la <= tomb_sids[s] for s in sids):
                continue   # user deleted/archived it — stays gone
            carried.append((w.get("name") or "misc", w.get("cwd") or "", i))

    # ---- 2. group into workspaces by cwd (worktree → main repo) ----
    new_mm: dict = {"schema_version": 3, "generated_at": now_iso,
                    "workspaces": []}
    ws_by_name: dict[str, dict] = {}

    def ws_for(name: str, cwd: str) -> dict:
        ws = ws_by_name.get(name)
        if ws is None:
            main_cwd = (cwd.split("/.claude/worktrees/")[0]
                        if "/.claude/worktrees/" in cwd else cwd)
            ws = {"name": name, "cwd": main_cwd, "last_activity_at": "",
                  "initiatives": []}
            ws_by_name[name] = ws
            new_mm["workspaces"].append(ws)
        return ws

    for card in cards:
        sid = card["sessions"][0]
        cwd = cwd_of.get(sid, "")
        ws = ws_for(c._ws_name_for_cwd(cwd), cwd)
        ws["initiatives"].append(card)

    # ---- 3. carry-forwards: summary-less live cards + PRIOR sealed cards ----
    for ws_name, ws_cwd, init in carried:
        ws_for(ws_name, ws_cwd)["initiatives"].append(init)
    for ws_name, ws_cwd, init in prior_sealed:
        if init.get("id") in dead_ids:
            continue
        ws_for(ws_name, ws_cwd)["initiatives"].append(init)
    c.mint_sealed_initiatives(new_mm, all_summaries, list(dead_ids))

    # The summary-less carry-forward path above deliberately preserves PRIOR
    # verbatim.  Backfill its structural parent from the durable registry too,
    # otherwise a temporarily missing summary could still promote a sub-card to
    # the top level for one assembly round.
    for ws in new_mm["workspaces"]:
        for init in ws["initiatives"]:
            for sid in (init.get("sessions") or []):
                parent = (created_map.get(sid) or {}).get("parent")
                if parent:
                    init["parent_session_id"] = parent
                    break

    # ---- 4. workspace stamps + deterministic order ----
    for ws in new_mm["workspaces"]:
        ws["last_activity_at"] = max(
            (i.get("last_activity_at") or "" for i in ws["initiatives"]),
            default="")
        ws["initiatives"].sort(
            key=lambda i: i.get("last_activity_at") or "", reverse=True)
    new_mm["workspaces"] = [w for w in new_mm["workspaces"]
                            if w["initiatives"]]
    new_mm["workspaces"].sort(
        key=lambda w: w.get("last_activity_at") or "", reverse=True)
    return new_mm


# ---------- I/O wrapper (the only impure part) -------------------------------


def initial_name_updates(mindmap: dict, created_map: dict) -> list[dict]:
    """Return one-shot Layer-1 title finalizations for stable created Cards."""
    updates = []
    for workspace in mindmap.get("workspaces") or []:
        for card in workspace.get("initiatives") or []:
            sessions = card.get("sessions") or []
            entry = created_map.get(str(sessions[0])) if sessions else None
            title = str(card.get("anchor_auto") or "").strip()
            card_id = str((entry or {}).get("card_id") or "")
            if (not entry or not card_id or not card.get("anchor_frozen")
                    or not title):
                continue
            updates.append({
                "card_id": card_id,
                "expected_name": str(entry.get("creation_name") or "").strip(),
                "name": title[:60],
            })
    return updates


def _commit_initial_name_updates(mindmap: dict, created_map: dict) -> int:
    """Commit initial names only when the canonical control plane exists."""
    database = c.CACHE_DIR / "control-plane.sqlite"
    if not database.exists():
        return 0
    import _control_plane
    store = _control_plane.Store(database)
    try:
        store.initialize()
    except Exception as exc:
        print(f"[assemble] warning: initial Card names deferred: {exc}",
              file=sys.stderr)
        return 0
    changed = 0
    for update in initial_name_updates(mindmap, created_map):
        event_id = "initial-name::" + update["card_id"]
        try:
            if store.finalize_initial_name(**update, event_id=event_id):
                changed += 1
        except KeyError:
            # A compatibility registry entry can outlive its deleted SQLite
            # Card. Naming is enrichment; it must never block Layer 2.
            continue
        except Exception as exc:
            print(f"[assemble] warning: initial Card name deferred for "
                  f"{update['card_id']}: {exc}", file=sys.stderr)
    return changed


def assemble_main(output_path=None, *, consume_overrides: bool | None = None):
    """Assemble from the real cache and write dashboard.json (or
    output_path). Mirrors classify.main()'s I/O contract so the CLI shell
    and layer2-trigger.sh stay unchanged.

    consume_overrides: bake + clear user task toggles. Defaults to True
    only when writing the canonical dashboard (a shadow/diff run must
    never consume user intent)."""
    output_path = output_path or c.DASHBOARD_FILE
    is_canonical = (output_path == c.DASHBOARD_FILE)
    if consume_overrides is None:
        consume_overrides = is_canonical

    prior = c.load_prior() or {"schema_version": 3, "workspaces": []}
    c.apply_user_overrides_inplace(prior, consume=consume_overrides)
    all_summaries = c.collect_summaries()
    deleted_ids = c.load_deleted_ids()
    archived_ids = c.archived_ids_on_disk()
    tomb_sids = dict(c.archived_session_ids_on_disk())
    for sid, ts in c.deleted_session_ids_on_disk().items():
        if sid not in tomb_sids or ts > tomb_sids[sid]:
            tomb_sids[sid] = ts
    # The global '闲聊' session is a permanent non-card: pin it as a far-future
    # tombstone so the existing eligibility gate (session_tombstoned) drops it
    # every round — never carded, never in the dashboard / attention bands. One
    # source of truth (cache/chat.json) shared with summarize.py.  See _chat.py.
    import _chat
    for sid in _chat.chat_sids(c.CACHE_DIR):
        tomb_sids[sid] = "9999-12-31T23:59:59+00:00"

    # DD-059: after SQLite cutover, summaries enrich existing Cards; they can
    # never create one. Drop historical wild-session summaries as well as any
    # matching PRIOR row so one forced refresh cleans old ghost cards.
    import _control_plane
    sid_to_card = _control_plane.authoritative_session_card_map(c.CACHE_DIR)
    if sid_to_card is not None:
        all_summaries = [row for row in all_summaries if row[0] in sid_to_card]
        for workspace in prior.get("workspaces") or []:
            for initiative in workspace.get("initiatives") or []:
                if initiative.get("sealed"):
                    continue
                for sid in initiative.get("sessions") or []:
                    if sid and sid not in sid_to_card:
                        tomb_sids[sid] = "9999-12-31T23:59:59+00:00"
    else:
        sid_to_card = _cards.reverse_index(CARDS_JSON)

    # DD-045: per-session agent (claude / codex), read from the extract jsons
    # (which always carry it; default claude). Drives the card-face agent badge.
    sid_to_agent = {}
    sid_to_artifacts = {}
    for sid, _fm, _body, _raw in all_summaries:
        try:
            meta = json.loads((c.SESSIONS_DIR / f"{sid}.json").read_text())
            a = meta.get("agent")
            if a:
                sid_to_agent[sid] = a
            if meta.get("artifacts"):
                sid_to_artifacts[sid] = meta["artifacts"]
        except Exception:
            pass

    created_map = c.load_created_cards_map()
    new_mm = assemble(all_summaries, prior, created_map,
                      deleted_ids, archived_ids, tomb_sids,
                      c.load_hidden_artifacts(), c.now_utc_iso(),
                      anchor_overrides=c.load_anchor_overrides(),
                      sid_to_card=sid_to_card,
                      sid_to_agent=sid_to_agent,
                      sid_to_artifacts=sid_to_artifacts)

    n_cards = sum(len(w["initiatives"]) for w in new_mm["workspaces"])
    print(f"[assemble] {len(all_summaries)} summaries → {n_cards} cards in "
          f"{len(new_mm['workspaces'])} workspaces (mechanical, no AI)")
    if is_canonical:
        renamed = _commit_initial_name_updates(new_mm, created_map)
        if renamed:
            print(f"[assemble] finalized {renamed} initial Card name(s)")
    c.atomic_write_json(output_path, new_mm)
    print(f"[assemble] wrote {output_path}")
    c.emit_diff(prior, new_mm)
    if is_canonical:
        c.regen_html()
    return 0
