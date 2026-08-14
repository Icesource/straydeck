"""DD-030: the unified created-cards registry.

ONE durable registry for every card the user creates through the cockpit
("+新建主卡" / "+子卡") — replacing BOTH the old ephemeral pending-cards.json
(instant 准备中 placeholder) AND subcards.json (parent links). A created card is
a system citizen the instant it's made; the AI pipeline enriches it in place
under the SAME id `card::<sid>` — no second card, no handoff (the bug engine of
DD-027's placeholder→real-card swap).

Shape — keyed by the creation `token`, indexable by captured `sid`:
    {token: {sid, name, cwd, worktree_path, worktree_name, parent,
             initial_task, created_at}}

Lifetime:
  - register() at creation (no sid yet).
  - capture_sid() ~10s later when the child jsonl appears.
  - DURABLE once a sid is captured: the entry persists until the user deletes the
    card. This is what lets classify always know "this session is a user-created
    card" → exempt it from the thin/noise filter, claim it into card::<sid>, and
    keep the parent link. An entry with NO sid after TTL is a failed launch → pruned.

Pure + path-injectable so it unit-tests without serve.py — mirrors _subcards.py /
_pending.py, whose proven logic it absorbs.
"""
import contextlib
import json
import os
import time

TTL = 900.0  # 15 min: a placeholder that never captured a sid (failed launch) self-expires

try:
    import fcntl  # POSIX (macOS/Linux)
except ImportError:  # pragma: no cover
    fcntl = None


def _iso(ts: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextlib.contextmanager
def _locked(path):
    """Serialize read-modify-write across processes (DD-029 lost-update guard).
    One fixed sibling lockfile, reused forever (no per-entry leak)."""
    if fcntl is None:
        yield
        return
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fh = open(path + ".lock", "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()


def load(path):
    try:
        d = json.load(open(path))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _atomic_dump(path, doc):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def register(path, token, *, name="", cwd="", worktree_path=None,
             worktree_name=None, parent=None, initial_task="", base_branch=None,
             card_id=None, attempt_id=None, generation=None,
             _now=None):
    """Register a created card under `token`. Atomic + lost-update safe.
    Re-registering the same token overwrites (idempotent).
    `base_branch` is the branch the sub-card's worktree was forked from — the
    branch it should merge BACK to. Recorded at spawn so the merge target can't
    drift to the main checkout's live HEAD (e.g. develop) later."""
    with _locked(path):
        d = load(path)
        d[token] = {
            "sid": None,
            "name": (name or "").strip(),
            "cwd": cwd or "",
            "worktree_path": os.path.realpath(worktree_path) if worktree_path else None,
            "worktree_name": worktree_name or None,
            "parent": parent or None,
            "initial_task": (initial_task or "").strip(),
            "base_branch": (base_branch or "").strip() or None,
            # DD-048 shadow migration: stable control-plane identities. Legacy
            # readers ignore these additive fields; the importer uses them to
            # enrich the same card instead of minting card::<sid> later.
            "card_id": card_id or None,
            "attempt_id": attempt_id or None,
            "generation": int(generation) if generation is not None else None,
            "created_at": _now if _now is not None else time.time(),
        }
        _atomic_dump(path, d)
    return d


def capture_sid(path, token, sid):
    """Backfill the captured child session_id exactly once.

    A launch token is inherited by every process the interactive Agent starts.
    Codex can consequently emit later hook events carrying another rollout /
    worker id under the same ``STRAY_CREATED_TOKEN``.  The first SessionStart
    is the card identity; allowing a later event to overwrite it disconnects
    the terminal, transcript and resources from the placeholder.

    No-op when the token is gone or already owns a sid.  Repeating the same sid
    stays idempotent.
    """
    with _locked(path):
        d = load(path)
        ent = d.get(token)
        if ent is not None and not ent.get("sid"):
            ent["sid"] = sid
            _atomic_dump(path, d)
    return d


def bind_pending_by_cwd(path, agent, sid, cwd, _now=None):
    """DD-045/046: bind a captured sid to a pending same-agent placeholder.

    codex can't pre-mint a session id (openai/codex#13242), so a '新建 codex 卡'
    registers with sid=None, keyed by an ephemeral token. When its SessionStart
    hook later fires with the real sid + cwd, this matches the newest still-
    unbound entry for that agent whose registered cwd == the hook's cwd, and
    captures the sid. Returns the token bound, or None if nothing matched (a
    wild codex session started outside stray — left for the extract pipeline).

    cwd match is exact on realpath; a placeholder is 'pending' iff sid is None.
    Newest-first (max created_at) so rapid double-creates bind in order."""
    real = os.path.realpath(cwd) if cwd else ""
    with _locked(path):
        d = load(path)
        best = None
        for tok, ent in d.items():
            if ent.get("sid"):                         # already bound
                continue
            if (ent.get("agent") or "claude") != agent:
                continue
            # A sub-card is born from the parent's repo cwd but its real Codex
            # session starts inside the new worktree.  Matching BOTH lets a
            # parent hook that races the child launch steal the placeholder and
            # bind the parent's sid to its own child.  Once a worktree exists it
            # is the only authoritative cwd; plain created cards still use cwd.
            candidates = ([ent.get("worktree_path")] if ent.get("worktree_path")
                          else [ent.get("cwd")])
            matches = any(os.path.realpath(p) == real for p in candidates if p and real)
            if matches:
                if best is None or (ent.get("created_at") or 0) > (d[best].get("created_at") or 0):
                    best = tok
        if best is not None:
            d[best]["sid"] = sid
            _atomic_dump(path, d)
        return best


def annotate(path, token, **fields):
    """Merge extra fields into an entry (e.g. stuck_trust=True when the spawned
    claude is sitting at the folder-trust dialog). No-op if the token is gone."""
    with _locked(path):
        d = load(path)
        ent = d.get(token)
        if ent is not None:
            ent.update(fields)
            _atomic_dump(path, d)
    return d


def remove(path, token):
    """Unregister by token. Returns True if it existed."""
    with _locked(path):
        d = load(path)
        if token not in d:
            return False
        del d[token]
        _atomic_dump(path, d)
    return True


def remove_by_sid(path, sid):
    """Unregister whichever entry owns this sid (delete by card). Returns True if removed."""
    with _locked(path):
        d = load(path)
        hit = [t for t, e in d.items() if isinstance(e, dict) and e.get("sid") == sid]
        if not hit:
            return False
        for t in hit:
            del d[t]
        _atomic_dump(path, d)
    return True


# ---------- read-side helpers (pure, for classify + render) ----------------

def by_sid(doc):
    """{sid: entry} for entries that have captured a sid — classify's lookup
    for claim / parent-link / thin-filter exemption."""
    out = {}
    for ent in (doc or {}).values():
        if isinstance(ent, dict) and ent.get("sid"):
            out[ent["sid"]] = ent
    return out


def registered_sids(doc):
    """Set of captured sids — sessions the user explicitly created (exempt from
    the noise/thin filter, must always surface as a card)."""
    return set(by_sid(doc).keys())


def base_branch_for(doc, *, sid="", worktree=""):
    """Return the recorded merge-back target for one created sub-card.

    Prefer the captured Session id, then fall back to the synchronously
    recorded worktree path.  The latter is required for Codex cards whose
    current rollout/SID can change while the stable Card and worktree stay the
    same.  Empty means the card predates ``base_branch`` recording, so callers
    must use their explicit legacy fallback rather than guess a target.
    """
    sid = str(sid or "")
    real_worktree = os.path.realpath(worktree) if worktree else ""
    worktree_match = None
    for ent in (doc or {}).values():
        if not isinstance(ent, dict):
            continue
        if sid and str(ent.get("sid") or "") == sid:
            return str(ent.get("base_branch") or "").strip()
        path = ent.get("worktree_path")
        if real_worktree and path and os.path.realpath(path) == real_worktree:
            worktree_match = ent
    return str((worktree_match or {}).get("base_branch") or "").strip()


def root_parent(by_sid_map, parent_sid):
    """Walk the parent chain in `by_sid_map` ({sid: entry}) up to the root — the
    first ancestor with no recorded parent, or one not in the map (the organic
    main session). Used to flatten grandchildren: a sub-card spawned BY a sub-card
    attaches to the top-level card, not its spawner ('子卡启动的子卡也算主卡的子卡').
    Cycle-guarded. Pure → unit-testable."""
    cur, seen = parent_sid, set()
    while cur in by_sid_map and (by_sid_map[cur] or {}).get("parent") and cur not in seen:
        seen.add(cur)
        cur = by_sid_map[cur]["parent"]
    return cur


def _firstline(s):
    return (s or "").splitlines()[0].strip() if s else ""


def _parent_indexes(doc):
    """Build durable parent indexes for render-time family recovery.

    SID is the primary identity. Codex cannot pre-mint one, though, and a
    freshly spawned/restarted rollout can temporarily leave the registry SID
    empty or different from the session that the mechanical assembler already
    rendered. A sub-card's worktree path is recorded synchronously at spawn and
    is therefore the stable fallback across that window.
    """
    by_session, by_worktree = {}, {}
    for ent in (doc or {}).values():
        if not isinstance(ent, dict) or not ent.get("parent"):
            continue
        if ent.get("sid"):
            by_session[ent["sid"]] = ent["parent"]
        if ent.get("worktree_path"):
            by_worktree[os.path.realpath(ent["worktree_path"])] = ent["parent"]
    return by_session, by_worktree


def _card_parent(init, by_session, by_worktree):
    """Resolve a rendered card's parent, preferring exact SID over worktree."""
    for sid in (init.get("sessions") or []):
        if sid in by_session:
            return by_session[sid]
    candidates = []
    worktree = (init.get("code_location") or {}).get("worktree")
    if worktree:
        candidates.append(worktree)
    candidates.extend(init.get("linked_cwds") or [])
    for path in candidates:
        if path and os.path.realpath(path) in by_worktree:
            return by_worktree[os.path.realpath(path)]
    return None


def subtask_metadata(parent_sid, mindmap, doc, jsonl_lookup=None):
    """The low-token progress digest a PARENT pulls (`stray subtasks`): one entry
    per child card of parent_sid, from the cards' existing summaries — no AI.
    Ported from _subcards.subtask_metadata; reads the unified registry's parent links."""
    by_session, by_worktree = _parent_indexes(doc)
    out = []
    for w in (mindmap or {}).get("workspaces", []) or []:
        for i in w.get("initiatives", []) or []:
            if _card_parent(i, by_session, by_worktree) != parent_sid:
                continue
            sid = next(iter(i.get("sessions") or []), None)
            cl = i.get("code_location") or {}
            out.append({
                "name": i.get("name"), "session_id": sid,
                "status": i.get("status") or "", "progress": _firstline(i.get("progress")),
                "blockers": i.get("blockers") or [], "next_step": i.get("next_step"),
                "worktree": cl.get("worktree"), "branch": cl.get("branch"),
                "jsonl": jsonl_lookup(sid) if jsonl_lookup else None,
            })
    return out


def link(mindmap, doc):
    """Set init['parent_session_id'] on every card whose session is a registered
    created card with a parent. SID is authoritative; recorded worktree is the
    fallback while a Codex child is not yet bound to the rendered rollout SID.
    Pure render-time enrichment (mirrors the old _subcards.link). Returns count
    linked."""
    if not mindmap or not doc:
        return 0
    by_session, by_worktree = _parent_indexes(doc)
    identity_by_session, identity_by_worktree = {}, {}
    for ent in (doc or {}).values():
        if not isinstance(ent, dict) or not ent.get("card_id"):
            continue
        if ent.get("sid"):
            identity_by_session[ent["sid"]] = ent["card_id"]
        if ent.get("worktree_path"):
            identity_by_worktree[os.path.realpath(ent["worktree_path"])] = ent["card_id"]
    # Permanent Card identity is independent of family linkage.  A root card
    # has no parent indexes at all, but still needs its mechanically assembled
    # ``card::<sid>`` id rewritten to the control-plane id.
    if (not by_session and not by_worktree
            and not identity_by_session and not identity_by_worktree):
        return 0
    n = 0
    for ws in mindmap.get("workspaces", []) or []:
        for init in ws.get("initiatives", []) or []:
            stable_id = next((identity_by_session[sid]
                              for sid in (init.get("sessions") or [])
                              if sid in identity_by_session), None)
            if not stable_id:
                candidates = []
                worktree = (init.get("code_location") or {}).get("worktree")
                if worktree:
                    candidates.append(worktree)
                candidates.extend(init.get("linked_cwds") or [])
                stable_id = next((identity_by_worktree[os.path.realpath(path)]
                                  for path in candidates
                                  if path and os.path.realpath(path) in identity_by_worktree), None)
            if stable_id:
                init["id"] = stable_id
            parent = _card_parent(init, by_session, by_worktree)
            if parent:
                init["parent_session_id"] = parent
                n += 1
    return n


# ---------- render-side: instant 准备中 placeholders ------------------------

def _real_sids_wts(mindmap):
    sids, wts = set(), set()
    for w in (mindmap or {}).get("workspaces", []) or []:
        for init in w.get("initiatives", []) or []:
            for s in (init.get("sessions") or []):
                if s:
                    sids.add(s)
            wt = (init.get("code_location") or {}).get("worktree")
            if wt:
                wts.add(os.path.realpath(wt))
    return sids, wts


def _has_real_card(ent, real_sids, real_wts):
    sid = ent.get("sid")
    if sid and sid in real_sids:
        return True
    wt = ent.get("worktree_path")
    if wt and os.path.realpath(wt) in real_wts:
        return True
    return False


def _placeholder_card(token, ent, now, started=True):
    """Synthesize a 准备中/待开工 card from a registry entry (shown until its real
    card exists). DD-030: NOT a band — `_pending` is an orthogonal badge; band is
    left to the normal live→classify logic — EXCEPT `_not_started` (zero
    conversation yet), which the cockpit maps to 等你「等你开工」(grilled
    2026-06-12 Q2=A: a created-but-unstarted card is literally waiting on the
    user's first message; it self-resolves to running the moment they type).
    Provisional name: name → initial task → 「新卡 · <仓库名>」."""
    wt = ent.get("worktree_path")
    cl = None
    if wt:
        cl = {"worktree": wt,
              "branch": ("worktree-" + ent["worktree_name"]) if ent.get("worktree_name") else "",
              "is_worktree": True,
              "main_repo": os.path.dirname(os.path.dirname(os.path.dirname(wt))) or ent.get("cwd") or ""}
    sid = ent.get("sid")
    prov = ent.get("name") or _firstline(ent.get("initial_task")) or ""
    if not prov:
        repo = os.path.basename((ent.get("cwd") or "").rstrip("/"))
        prov = ("新卡 · " + repo) if repo else "新卡"
    return {
        "id": ent.get("card_id") or ("card::" + sid if sid else "pending::" + token),
        "name": prov[:60],
        # A freshly-created Codex card can spend a short window here before
        # extract/summarize materialize its real dashboard row.  Carry the
        # registry's agent through that window; otherwise cockpit's fallback
        # (`init.agent || 'claude'`) paints a Claude badge and later callers
        # make the same wrong assumption about how to resume it.
        "agent": ent.get("agent") or "claude",
        "status": "active",
        "level": "card",
        "summary": "",
        "progress": ("新卡已就绪 —— 进终端输入第一句即开工" if not started
                     else "卡片已创建,正在准备(AI 总结稍后补充)…"),
        "tasks": [],
        "sessions": [sid] if sid else [],
        # Before Codex emits SessionStart the launch token is the live terminal
        # route. Keep it as the compatibility handle so a page refresh can
        # reopen the blank Card; ``sessions`` still contains real SIDs only.
        "session": sid or token,
        "linked_cwds": [ent.get("cwd")] if ent.get("cwd") else [],
        "last_activity_at": _iso(ent.get("created_at") or now),
        "code_location": cl,
        "parent_session_id": ent.get("parent"),
        "_pending": True,
        "_not_started": (not started) or None,
        # the spawned claude is sitting at Claude Code's folder-trust dialog —
        # the cockpit renders an actionable hint instead of an eternal 准备中
        "_stuck": "trust" if ent.get("stuck_trust") else None,
    }


def placeholder_id(token, ent):
    """The id a placeholder renders with — card::<sid> once captured, else
    pending::<token>. The handle a delete/tombstone must target."""
    sid = ent.get("sid")
    return ent.get("card_id") or (("card::" + sid) if sid else ("pending::" + token))


def merge_into_mindmap(mindmap, doc, _now=None, tombstoned_ids=None, archived_sids=None,
                       started_sids=None, ready_for_input_ids=None):
    """Append a 准备中 placeholder for each registry entry not yet backed by a real
    card. Returns (added, stale_tokens). DURABLE: an entry is stale ONLY if it's a
    failed launch (no sid past TTL) OR the user tombstoned its placeholder; a
    captured entry is otherwise kept even after its real card appears (the registry
    stays the durable record). Pure: does not mutate `doc`.

    DD-030 (ported from the task-ee1695 sub-card's finding): a 准备中 card lives ONLY
    here, overlaid at render — tombstoning it in dashboard.json can't kill it, it
    re-merges every /api/data until TTL. So honor `tombstoned_ids`: a placeholder
    whose id is tombstoned is NOT re-merged AND is marked stale (caller prunes the
    source entry) so the delete actually sticks."""
    if not mindmap or not isinstance(doc, dict) or not doc:
        return 0, []
    now = _now if _now is not None else time.time()
    tomb = tombstoned_ids or set()
    arch = archived_sids or set()
    ready = {str(value) for value in (ready_for_input_ids or set()) if value}
    real_sids, real_wts = _real_sids_wts(mindmap)
    workspaces = mindmap.setdefault("workspaces", [])
    added, stale = 0, []
    for token, ent in doc.items():
        if not isinstance(ent, dict):
            stale.append(token)
            continue
        if placeholder_id(token, ent) in tomb:
            stale.append(token)          # user deleted it → drop source so it sticks
            continue
        if ent.get("sid") and ent["sid"] in arch:
            # user ARCHIVED the real card → it left the dashboard, which would
            # otherwise re-merge as a ghost 准备中 placeholder. Archive ends the
            # registry's job too — prune.
            stale.append(token)
            continue
        if not ent.get("sid") and now - (ent.get("created_at") or 0) > TTL:
            stale.append(token)          # failed launch — never captured a sid
            continue
        if _has_real_card(ent, real_sids, real_wts):
            continue                     # real card exists → don't show placeholder (but KEEP entry)
        ready_for_first_prompt = any(str(value) in ready for value in (
            token, ent.get("card_id"), ent.get("sid"),
        ) if value)
        started = (False if ready_for_first_prompt else
                   (started_sids is None) or (not ent.get("sid"))
                   or (ent["sid"] in started_sids))
        _place(workspaces, _placeholder_card(token, ent, now, started=started), ent)
        added += 1
    return added, stale


def _place(workspaces, card, ent):
    cl = card.get("code_location") or {}
    repo = cl.get("main_repo") or ent.get("cwd") or ""
    target = None
    if repo:
        rp = os.path.realpath(repo)
        for w in workspaces:
            wc = w.get("cwd")
            if wc and os.path.realpath(os.path.expanduser(wc)) == rp:
                target = w
                break
    if target is None:
        name = os.path.basename(repo.rstrip("/")) or "新任务"
        target = {"name": name, "cwd": repo or None, "initiatives": []}
        workspaces.append(target)
    target.setdefault("initiatives", []).append(card)
