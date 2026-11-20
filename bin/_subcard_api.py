"""Sub-card + merge-closure HTTP handlers (DD-025 / DD-030 / DD-031).

This is the hottest change surface in the server — every sub-card DD lands
here — so it lives outside serve.py to shrink merge conflicts and keep the
family reviewable in one place. It is a MIXIN on serve's Handler:

    class Handler(_subcard_api.SubcardAPI, BaseHTTPRequestHandler)

Cross-cutting helpers stay in serve (self._reply / self._close_terminal /
self._card_id_for_sid / self._tombstone_card resolve on the combined class);
serve-module globals (cache paths, sibling modules, terminal registry) are
reached through `S`, set once via install(serve_module) at import time.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse

S = None  # the serve module, injected via install()


def install(serve_module) -> None:
    """Bind this mixin to the running serve module (its globals ARE the app
    state: cache paths, terminal registry, sibling modules)."""
    global S
    S = serve_module


_TRUST_MARKERS = ("trust this folder", "Yes, I trust")


def subcard_identity_prompt(*, parent_name: str, branch: str) -> str:
    """Explain isolation without turning hierarchy into a Git permission.

    A child Card is organizationally nested, but it is still a normal Agent
    session.  The user's concrete request decides whether its commits are
    merged back, pushed to an MR/source branch, or simply left for later.
    """
    return (
        "【你是 claude-stray 的一张子卡】\n"
        f"· 你跑在自己的 git worktree(分支 {branch})里;你的主卡是「{parent_name}」。\n"
        "· 父子关系只用于任务组织,不限制代码必须合回主卡。只在当前 worktree 内改代码"
        "并 commit,不要直接改写主卡 checkout 或其它工作区。\n"
        "· 代码如何交付由用户的具体指令决定:用户让你推进 MR/远端分支或 push 时,按普通"
        " Git 安全规则确认目标 remote/branch 后执行;不要自行猜测或推送 main。用户让你"
        "合回主卡/落地时,留在当前分支并告诉用户可在 Stray 驾驶舱点「合并」完成闭环。"
    )


def subcard_placeholder_name(name: str, worktree_name: str) -> str:
    """Return the user-visible creation name for a new child Card.

    The cockpit's one-click path deliberately has no naming dialog.  Keep the
    generated worktree identity visible just long enough to distinguish rapid
    blank children; Layer 1 may later replace this exact placeholder through
    ``CardInitialNameFinalized`` after the first real user prompt.
    """
    requested = str(name or "").strip()
    if requested:
        return requested
    return "新子卡 · " + str(worktree_name or "task").strip()


def landing_state(job):
    """DD-034 single-button flow: is this merge job ready to fast-forward the
    target to the sub branch? Pure git inspection (no Handler) so both the
    auto-land watcher and /api/data can call it.
      ready    = the sub branch CONTAINS the target (the sub merged the target
                 in — or the target never moved since the sub was branched);
                 the FF is then guaranteed conflict-free at the commit level.
    We DON'T pre-block on a dirty main checkout: git's own `merge --ff-only`
    only refuses when the WIP touches a file the FF would update (verified
    2026-06-11) — unrelated WIP fast-forwards fine and is preserved. So the
    watcher just attempts the land and lets git be the precise judge; a genuine
    same-file conflict comes back as `wip_block` (recorded on the job for the
    UI). `wip_block` (a prior attempt's reason) rides along on the job dict.
    Returns {ready, landable, reason, wip_block}."""
    wt = getattr(S, "_worktree", None)
    main_repo = (job or {}).get("main_repo")
    target = (job or {}).get("target_branch")
    sub_branch = "worktree-" + ((job or {}).get("sub_slug") or "")
    wip = (job or {}).get("wip_block") or ""
    land_error = (job or {}).get("land_error") or ""
    land_error_kind = (job or {}).get("land_error_kind") or ""
    off = {
        "ready": False,
        "landable": False,
        "reason": "",
        "wip_block": wip,
        "land_error": land_error,
        "land_error_kind": land_error_kind,
    }
    if not (wt and main_repo and target):
        return off
    if wt._git(main_repo, "rev-parse", "--verify", "--quiet", sub_branch) is None:
        return dict(off, reason="子卡分支不存在")
    ready = wt._git(main_repo, "merge-base", "--is-ancestor", target, sub_branch) is not None
    if not ready:
        return dict(off, reason="子卡正在把 " + target + " 合并进来")
    return {
        "ready": True,
        "landable": True,
        "reason": "可落地",
        "wip_block": wip,
        "land_error": land_error,
        "land_error_kind": land_error_kind,
    }


def classify_land_failure(blob: str) -> dict:
    """Turn Git's mixed stdout/stderr into one stable, user-facing failure.

    `_git2` intentionally preserves both streams. Git often prints the useful
    `fatal:` line to stderr and then `Updating old..new` to stdout; selecting
    the last combined line therefore hid the real cause and left the cockpit
    stuck on “合并中…”. Keep a machine kind for rendering while retaining the
    precise diagnostic for logs/tooltips.
    """
    text = (blob or "").strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    lower = text.lower()
    if "index.lock" in lower and ("file exists" in lower or "unable to create" in lower):
        return {
            "kind": "git_lock",
            "message": "Git 索引被锁定，落地会自动重试",
            "detail": next((line for line in lines if "index.lock" in line.lower()),
                           "Git index.lock exists"),
        }
    localized_wip = (
        ("本地修改" in text and "覆盖" in text)
        or "请在合并前提交或储藏" in text
        or "请在合并前提交或贮藏" in text
    )
    if ("would be overwritten" in lower or "local changes" in lower
            or "please commit" in lower or localized_wip):
        return {
            "kind": "wip_conflict",
            "message": "主卡同文件改动挡住落地",
            "detail": next((line for line in lines if "local changes" in line.lower()
                           or "would be overwritten" in line.lower()
                           or "本地修改" in line or "提交或储藏" in line
                           or "提交或贮藏" in line), text),
        }
    preferred = next(
        (line for line in lines if line.lower().startswith(("fatal:", "error:"))),
        lines[-1] if lines else "Git fast-forward 失败",
    )
    return {"kind": "git_error", "message": preferred[:300], "detail": text[:1200]}


def repo_probably_trusted(main_repo: str, projects: dict | None = None) -> bool:
    """Will a claude spawned under main_repo hit the folder-trust dialog?
    Observed rule (2026-06-11): the dialog fires only when ~/.claude.json has NO
    `projects` entry for the cwd, any ancestor, or any prior child path — the
    hasTrustDialogAccepted flag being False does NOT prompt by itself. This is
    a heuristic over internal behavior → ADVISORY ONLY, never blocks a spawn."""
    if projects is None:
        try:
            with open(os.path.expanduser("~/.claude.json")) as f:
                projects = json.load(f).get("projects") or {}
        except Exception:
            return True   # can't tell → stay quiet
    try:
        rp = os.path.realpath(main_repo)
        for k in projects:
            kp = os.path.realpath(k)
            if rp == kp or rp.startswith(kp + os.sep) or kp.startswith(rp + os.sep):
                return True
    except Exception:
        return True
    return False


def _drop_summary(sid: str) -> None:
    """Delete a closed sub-card's Layer-1 summary (cache/summaries/<sid>.md).
    Closing a sub-card destroys its worktree+branch, so it can never do new work
    — but its summary lingers, and the SESSION tombstone is time-windowed
    (auto-un-tombstones once last_activity_at passes deleted_at, by design for
    revisitable DELETED main cards). For a CLOSED sub-card that window let the
    session re-mint — and with the parent link already removed, it re-minted as a
    TOP-LEVEL card ("关掉子卡却升到主卡层"). No summary → nothing to re-mint →
    permanently gone, regardless of the time window. Belt-and-suspenders with the
    id+session tombstone. Best-effort."""
    try:
        (S.SUMMARIES_DIR / f"{sid}.md").unlink()
    except Exception:
        pass


class SubcardAPI:
    def _subcard_identity(self, sid: str) -> dict:
        """Resolve any Card/Session/token alias through the authoritative Card.

        A resumed Codex Card can own several physical Session rows.  Merge is a
        Card command, but the UI and the legacy merge queue still carry a SID;
        treating that SID as the Card identity sent instructions to historical
        holders after a resume.  Keep the compatibility input while resolving
        the current Session and full alias set from control-plane SQLite.
        """
        identity = {
            "card_id": "", "card": None, "current_sid": sid,
            "aliases": [sid] if sid else [],
        }
        if not sid:
            return identity
        try:
            store = S._control_store()
            if store is None:
                return identity
            card_id = store.resolve_card_id(sid)
            if not card_id:
                return identity
            card = store.card(card_id)
            if not card:
                return identity
            aliases = []
            # A blank Codex Card has no Session until its first prompt.  Its
            # launch token is still the exact terminal route and must remain a
            # valid command identity for close/delete and holder cleanup.
            current = str(
                card.get("current_session_id") or card.get("legacy_token") or sid
            )
            for value in [current, sid, card.get("legacy_token"), *[
                    row.get("sid") for row in (card.get("sessions") or [])
                    if isinstance(row, dict)]]:
                value = str(value or "")
                if value and value not in aliases:
                    aliases.append(value)
            identity.update({
                "card_id": str(card_id), "card": card,
                "current_sid": current, "aliases": aliases,
            })
        except Exception:
            pass
        return identity

    def _created_entry_for_subcard(self, sid: str) -> dict:
        """Find legacy spawn metadata by stable Card before SID fallback."""
        if S._created is None:
            return {}
        identity = self._subcard_identity(sid)
        try:
            doc = S._created.load(str(S.CREATED_JSON))
            by_sid = S._created.by_sid(doc)
            for alias in identity["aliases"]:
                ent = by_sid.get(alias)
                if isinstance(ent, dict):
                    return ent
            card_id = identity["card_id"]
            if card_id:
                for ent in (doc or {}).values():
                    if isinstance(ent, dict) and str(ent.get("card_id") or "") == card_id:
                        return ent
        except Exception:
            pass
        return {}

    def _subcard_cwd(self, sid: str) -> str:
        """Resolve a sub-card worktree from its stable Card.

        SQLite is authoritative. created-cards is only the compatibility
        fallback for pre-control-plane cards; transcript cwd is the last resort.
        """
        identity = self._subcard_identity(sid)
        card = identity.get("card") or {}
        wt = card.get("worktree")
        if wt and os.path.isdir(wt):
            return wt
        try:
            ent = self._created_entry_for_subcard(sid)
            wt = ent.get("worktree_path")
            if wt and os.path.isdir(wt):
                return wt
        except Exception:
            pass
        for alias in identity["aliases"]:
            cwd = S._resume_cwd_for(alias)
            if cwd:
                return cwd
        return ""

    @staticmethod
    def _resolve_root_parent(parent_sid: str) -> str:
        """Flatten grandchildren: a sub-card spawned BY a sub-card attaches to the
        TOP-LEVEL card (the main session), not its spawner — '子卡启动的子卡也算主卡
        的子卡', no 2-level nesting. Walk the created-cards parent chain up to the
        root (the first ancestor with no recorded parent, i.e. the organic main
        session, or one not in the registry). Because the flatten is applied at
        every creation, stored chains are already ≤1 deep, but we walk fully (with
        cycle guard) to be safe. ATTRIBUTION only — the caller keeps the immediate
        spawner for the git fork/merge base and the identity injection."""
        if S._created is None or not parent_sid:
            return parent_sid
        try:
            by_sid = S._created.by_sid(S._created.load(str(S.CREATED_JSON)))
            return S._created.root_parent(by_sid, parent_sid)
        except Exception:
            return parent_sid

    def _recorded_base_branch(self, sid: str) -> str:
        """The branch this sub-card was forked from at spawn (recorded in the
        created-cards registry) — the branch it should merge BACK to. Empty for
        legacy sub-cards spawned before this was recorded."""
        try:
            ent = self._created_entry_for_subcard(sid)
            return (ent.get("base_branch") or "").strip()
        except Exception:
            pass
        return ""

    def _handle_subtasks(self):
        from urllib.parse import parse_qs
        query = parse_qs(urlparse(self.path).query)
        parent = (query.get("parent") or [""])[0]
        if (query.get("work_state") or [""])[0] == "archived":
            # Family history is an on-demand SQLite read, independent of the
            # current-week dashboard archive and retired creation registry.
            store = S._control_store()
            if store is None:
                return self._reply(503, {"error": "归档记录暂不可用，请重试"})
            parent_id = store.resolve_card_id(parent) if parent else None
            with store.connection() as con:
                if not parent_id or not con.execute(
                    "SELECT id FROM cards WHERE id=? AND deleted_at IS NULL",
                    (parent_id,),
                ).fetchone():
                    return self._reply(404, {"error": "父卡不存在"})
                rows = [dict(row) for row in con.execute(
                    "SELECT c.id,c.name,c.parent_id,c.archived_at,c.work_state FROM cards c "
                    "WHERE c.parent_id=? AND c.work_state='archived' "
                    "AND c.deleted_at IS NULL ORDER BY c.archived_at DESC,c.id",
                    (parent_id,),
                )]
            return self._reply(200, {"parent": parent_id, "subcards": rows})
        if not parent or S._created is None:
            return self._reply(200, {"parent": parent, "subcards": []})
        try:
            mm = json.load(open(S.DASHBOARD_JSON))
        except Exception:
            mm = {}
        try:
            S._attach_code_location(mm)   # populate worktree/branch on the cards
            S._attach_resource_urls(mm)   # DD-026: backfill/reconstruct MR/CR urls
        except Exception:
            pass

        def _jsonl(sid):
            try:
                p = S._agent_for_sid(sid).transcript.find_session(sid)
                return str(p) if p else None
            except Exception:
                return None
        md = S._created.subtask_metadata(parent, mm,
                                       S._created.load(str(S.CREATED_JSON)), _jsonl)
        return self._reply(200, {"parent": parent, "subcards": md})

    def _card_name_for_sid(self, sid: str) -> str:
        """Resolve a session id → its card's human name from the dashboard cache
        (best-effort, '' if unknown). Used to tell a spawned sub-card who its
        主卡 is, so the child knows its own place in the parent/child graph."""
        if not sid:
            return ""
        try:
            mm = json.load(open(S.DASHBOARD_JSON))
        except Exception:
            return ""
        for w in mm.get("workspaces", []):
            for it in (w.get("initiatives") or []):
                if sid in (it.get("sessions") or []) or it.get("origin_session") == sid:
                    return it.get("name") or ""
        return ""

    def _spawn_subcard(self, cwd: str, name: str, parent: str, prompt: str,
                       *, wt_name=None, branch=None, base=None, on_capture=None,
                       agent_name=None, command_name=None, inherit_context=False):
        """DD-025/045: fan out a sub-card with the parent/default Agent.
        DD-031: wt_name/branch/base let a MERGE-AGENT spawn on `merge-<slug>` off the
        target branch; on_capture(sid) fires when the child sid is captured (the
        merge orchestration records merge_sid through it).
        It creates .claude/worktrees/<slug>/ + branch worktree-<slug>, registers the
        stable child Card, and starts one interactive Agent inside a detached tmux
        holder with an attachable ttyd route.  A seeded CLI/fan-out request may start
        a Turn immediately; the cockpit's blank request waits at the TUI prompt until
        the user types the first task.  Both shapes keep the same sole live Driver."""
        if S._worktree is None:
            return (500, {"error": "worktree helper unavailable"})
        parent_card = {}
        if parent and base is None:
            identity = self._subcard_identity(parent)
            parent_card = identity.get("card") or {}
            parent = identity.get("current_sid") or parent
            cwd = (parent_card.get("worktree") or parent_card.get("cwd")
                   or self._subcard_cwd(parent))
            if not cwd or not os.path.isdir(cwd):
                return (409, {"error": "parent_worktree_unavailable",
                              "hint": "无法确认父卡工作目录，未创建子卡；请先恢复父卡工作区"})
        cl0 = S._worktree.compute_code_location(cwd)
        if not cl0:
            return (400, {"error": "not a git repo",
                                     "hint": "子卡要在一个 git 仓库目录里 spawn"})
        # Flatten grandchildren (用户 2026-06-18): when a sub-card spawns a sub-card,
        # the new card attaches to the TOP-LEVEL main card, NOT its spawner — no
        # 2-level nesting ('子卡启动的子卡也算主卡的子卡'). ATTRIBUTION only: the git
        # fork/merge base stays the immediate spawner's branch (work flows
        # child→spawner→main, via fork_base below), and the identity injection still
        # names the immediate spawner so '合并到主卡' isn't misread as merge-to-main.
        attribution_parent = self._resolve_root_parent(parent)
        # 空任务是 cockpit 的默认创建形态：照常建 worktree+分支并启动空白
        # TUI；用户进终端说的第一句话才是它的第一个 Turn。卡本身在此前已
        # 经 CardCreated 成为 active+needs_user(first_prompt)。
        child_agent = S._agent.agent_for(
            agent_name or S._agent.default_agent_name(str(S.CACHE_DIR / "config.json")))
        import _fork_launcher
        command_name = (command_name or (parent_card.get('launcher')
                        if child_agent.name == parent_card.get('agent') else None)
                        or child_agent.cli)
        if command_name not in _fork_launcher.CHOICES or (command_name == 'codex-home' and child_agent.name != 'codex'):
            return (400, {"error": "invalid_card_command"})
        launcher = _fork_launcher.executable(command_name)
        if not launcher:
            return (503, {"error": child_agent.cli + " not found",
                          "hint": child_agent.cli + " 不在 PATH 上"})
        origin = None
        if inherit_context:
            from _subcard_fork import source, ForkError
            try:
                origin = source(parent_card, agent=child_agent.name, launcher=command_name)
            except ForkError as error:
                return (error.status, {"error": "subcard_context_unavailable", "hint": str(error)})
        import uuid as _uuid
        wt_name = wt_name or S._worktree.slugify(name) or ("task-" + _uuid.uuid4().hex[:6])
        card_name = subcard_placeholder_name(name, wt_name)
        # realpath so the captured child cwd (resolved, e.g. /tmp→/private/tmp) matches
        wt_path = os.path.realpath(os.path.join(
            cl0.get("main_repo") or cwd, ".claude", "worktrees", wt_name))
        # DD-025 (interactive substrate): create the worktree, then run the
        # interactive Agent (seeded with the task) in a DETACHED tmux session — it runs
        # immediately and stays alive, so you attach to it and DRIVE it (resume model),
        # and its sid is captured promptly. The cockpit "open terminal" attaches to this
        # same tmux (sole driver → single-driver safe, never a `--resume` fork).
        tmux = shutil.which("tmux")
        if not tmux:
            return (503, {"error": "tmux not found", "hint": "子卡交互式底层需要 tmux"})
        ttyd = shutil.which("ttyd")
        token = "new-" + _uuid.uuid4().hex[:8]
        # Claude 可预铸 sid；Codex 无此参数，先以 token 建卡，SessionStart hook
        # 再按 worktree cwd 绑定真实 sid。
        child_sid = child_agent.mint_session_id()
        term_key = child_sid or token
        holder = "stray-" + term_key[:8]
        main_repo = cl0.get("main_repo") or cwd
        branch = branch or ("worktree-" + wt_name)
        # 子卡身份注入只描述组织关系和 worktree 隔离。父子关系不是 Git
        # 交付权限：用户随后可以让它 push 一个明确远端分支，也可以走 Stray
        # merge-back。仅普通子卡注入；DD-031 merge-agent 变体不注入。
        ident = ""
        if parent and base is None and on_capture is None:
            pname = self._card_name_for_sid(parent) or ("会话 " + parent[:8])
            ident = subcard_identity_prompt(parent_name=pname, branch=branch)
        # Fork base = the branch the sub-card is born off (and later merges back to).
        # DD-031 merge-agent passes `base` explicitly. A NORMAL sub-card must fork off
        # the PARENT CARD's branch (cl0.branch), NOT main_repo's live HEAD: the main
        # checkout often sits on develop/main while the parent works a CR/feature
        # branch in its own worktree — forking (and later merging) off HEAD lands the
        # sub on the wrong branch entirely (用户 2026-06-18: 子卡合到了 develop 而非
        # 主卡的 CR 分支).
        parent_branch = (cl0.get("branch") or "").strip()
        if base is not None:
            fork_base = base
        elif parent_branch and parent_branch not in ("HEAD", branch):
            fork_base = parent_branch
        else:
            return (409, {"error": "parent_branch_unavailable",
                          "hint": "父卡未处于可用的命名分支，未创建子卡；请先确认父卡分支"})
        base_arg = (" " + shlex.quote(fork_base)) if fork_base else ""
        child_env = S._terminal_child_env({
            k: v for k, v in os.environ.items() if not k.startswith("ZELLIJ")
        })
        control = S._control_store()
        control_created = None
        if control is not None:
            parent_card_id = (control.card_for_sid(attribution_parent)
                              or control.card_for_token(attribution_parent)) if attribution_parent else None
            control_created = S._control_best_effort(
                lambda: control.create_card(
                    name=card_name, agent=child_agent.name, launcher=command_name, cwd=cwd,
                    parent_id=parent_card_id, worktree=wt_path,
                    idempotency_key="subcard::" + token, launch_token=token,
                    open_tab=False,
                ), context="create subcard")
            if control_created:
                S._control_best_effort(
                    lambda: control.advance_attempt(
                        control_created["attempt_id"], control_created["generation"],
                        "provisioning_worktree"), context="subcard worktree phase")
        if origin:
            if not control_created:
                return (503, {"error": "control_plane_unavailable",
                              "hint": "未能登记继承上下文的子卡，请重试"})
            from _subcard_fork import record
            record(control, control_created["card_id"], origin)
        control_payload = ({
            "card_id": control_created["card_id"],
            "attempt_id": control_created["attempt_id"],
            "generation": control_created["generation"],
        } if control_created else {})
        if control_created:
            import _workspace_api
            try:
                if _workspace_api.launch(control, control_created["card_id"], cwd=cwd,
                                         source=parent_card.get("id")):
                    ident += _workspace_api.prompt(control, control_created["card_id"])
            except _workspace_api.WorkspaceError as error:
                control.advance_attempt(control_created["attempt_id"], control_created["generation"],
                                        "failed", error_code=error.code, error_detail=str(error))
                return (error.status, {"error": error.code, "hint": str(error), **control_payload})
        if origin:
            flags = child_agent.fork_flags(origin["source_session_id"], cwd=wt_path,
                                           identity=ident or None)
            if prompt:
                flags.append(prompt)
        else:
            flags = child_agent.start_flags(child_sid, identity=ident or None,
                                            prompt=prompt or None)
        agent_parts = [launcher, *flags]
        inner = ("git -C " + shlex.quote(main_repo) + " worktree add -b " + shlex.quote(branch)
                 + " " + shlex.quote(wt_path) + base_arg + " 2>/dev/null || git -C " + shlex.quote(main_repo)
                 + " worktree add " + shlex.quote(wt_path) + " 2>/dev/null ; cd "
                 + shlex.quote(wt_path) + " && exec "
                 + " ".join(shlex.quote(p) for p in agent_parts))
        inner = S._with_terminal_identity(
            inner,
            card_id=str(control_payload.get("card_id") or ""),
            attempt_id=str(control_payload.get("attempt_id") or ""),
            launch_token=token,
            generation=control_payload.get("generation"),
            created_token=token,
        )
        inner = S._clear_terminal_identity(inner)
        # Register BEFORE launch: Codex can emit SessionStart immediately, and
        # its hook needs this pending token in order to bind the real sid.
        if S._created is not None:
            try:
                S._created.register(str(S.CREATED_JSON), token, name=card_name, cwd=cwd,
                                    worktree_path=wt_path, worktree_name=wt_name,
                                    parent=attribution_parent or None,
                                    initial_task=prompt or "",
                                    base_branch=fork_base or None,
                                    **control_payload)
                S._created.annotate(str(S.CREATED_JSON), token, agent=child_agent.name)
                if child_sid:
                    S._created.capture_sid(str(S.CREATED_JSON), token, child_sid)
            except Exception:
                pass
        try:
            if not S._TMUX_CONF.exists():
                S._TMUX_CONF.write_text("set -g status off\nset -g mouse off\nset -g escape-time 10\n"
                                        "set -g history-limit 50000\nset -g window-size smallest\n")
        except Exception:
            pass
        try:
            # -x 220 -y 50: cold-create WIDE. A sub-card runs headless before any
            # browser attaches, so its scrollback is written at the create width;
            # if that were the default 80, the first attach (≈139 cols) would GROW
            # the width and tmux would reflow scrollback by MERGING each wide row's
            # wrapped continuation back up — silently dropping table rows. Creating
            # wider than any real client makes that first attach a SHRINK instead,
            # which only re-wraps (splits) rows and never loses content.
            if control_created:
                S._control_best_effort(
                    lambda: control.advance_attempt(
                        control_created["attempt_id"], control_created["generation"],
                        "spawning_holder"), context="subcard holder phase")
            started = subprocess.run(
                [tmux, "-L", S._TMUX_SOCKET, "-f", str(S._TMUX_CONF),
                 "new-session", "-d", "-x", "220", "-y", "50",
                 "-s", holder, "bash", "-lc", inner], env=child_env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            if started.returncode != 0:
                raise RuntimeError("tmux exited " + str(started.returncode))
        except Exception as e:
            if control_created:
                S._control_best_effort(
                    lambda: control.advance_attempt(
                        control_created["attempt_id"], control_created["generation"],
                        "failed", error_code="holder_spawn_failed", error_detail=str(e)),
                    context="subcard holder failure")
            if S._created is not None:
                try:
                    # Preserve the failed card; the old implementation removed
                    # it and made launch failures silently disappear.
                    S._created.annotate(str(S.CREATED_JSON), token,
                                        launch_failed=True,
                                        launch_error="tmux start failed: " + str(e))
                except Exception:
                    pass
            return (500, {"error": "tmux start failed: " + str(e), **control_payload})
        # a ttyd that ATTACHES to that tmux when the cockpit opens the sub-card
        port = None
        if ttyd:
            if control_created:
                S._control_best_effort(
                    lambda: control.advance_attempt(
                        control_created["attempt_id"], control_created["generation"],
                        "spawning_terminal"), context="subcard terminal phase")
            import socket as _socket
            s = _socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
            # `-A` attaches to the LIVE holder (the running claude) if it exists;
            # if claude has since EXITED and the holder is gone, `-A` recreates it —
            # and without a create-cmd that meant a bare shell (the "重启后进子卡变
            # 命令行" bug). So carry a `claude --resume <sid>` create-fallback (mirrors
            # the main-session _wrap_in_holder): alive→attach same claude, dead→resume.
            # Single-driver safe: -A never spawns a second attach.
            if child_sid:
                resume_parts = [launcher] + child_agent.resume_flags(child_sid)
            else:
                # Codex has no sid until SessionStart. This command is only the
                # tmux `-A` create fallback; while the original holder is alive,
                # it is never executed. A later card open resumes by the bound sid.
                # Preserve the exact fork if an inherited child has not bound
                # its SID yet; a blank fallback would silently lose context.
                resume_parts = agent_parts if origin else [launcher]
            resume_cmd = ("cd " + shlex.quote(wt_path) + " && exec "
                          + " ".join(shlex.quote(p) for p in resume_parts))
            resume_cmd = S._with_terminal_identity(
                resume_cmd,
                card_id=str(control_payload.get("card_id") or ""),
                attempt_id=str(control_payload.get("attempt_id") or ""),
                launch_token=token,
                generation=control_payload.get("generation"),
                created_token=token,
            )
            resume_cmd = S._clear_terminal_identity(resume_cmd)
            attach = (shlex.quote(tmux) + " -L " + S._TMUX_SOCKET + " -f " + shlex.quote(str(S._TMUX_CONF))
                      + " new-session -A -s " + shlex.quote(holder)
                      + " bash -lc " + shlex.quote(resume_cmd))
            args = [ttyd, "-p", str(port), "-i", "127.0.0.1", "-W",
                    "-b", "/term/" + term_key,
                    *S._ttyd_terminal_options(wt_name)]
            idx = S._ttyd_patched_index()
            if idx:
                args += ["-I", idx]
            args += ["bash", "-lc", attach]
            reserved = None
            try:
                reserved = S._reserve_terminal_adapter(token, {
                    "route_key": term_key,
                    "holder": "tmux",
                    "name": holder,
                    "based": True,
                    "terminal_id": "terminal::" + token,
                    "agent": child_agent.name,
                    "new_card": True,
                    "input_started": bool(prompt),
                    **control_payload,
                }, port)
                tproc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         env=child_env, start_new_session=True)
                # "name": the tmux session is named after the TOKEN — keep it on
                # the entry, because after sid re-key a "stray-<sid[:8]>" guess
                # would miss it and leak the claude inside as a zombie.
                S._TERMINALS[token] = S._publish_terminal_adapter(
                    token, reserved, tproc)
            except Exception:
                if reserved is not None:
                    S._discard_terminal_reservation(
                        token, reserved, keep_holder=True)
                port = None
        # DD-027/030: placeholder card the INSTANT it's created (shows "准备中" nested
        # under parent). sid 是我们铸的(--session-id),t=0 即确定 —— 注册、父链接、
        # 终端键、merge 回调全部立即接线,旧的「按 cwd 轮询猜 jsonl」捕获线程退役。
        try:
            ent = S._TERMINALS.pop(token, None) if child_sid else None
            if ent and child_sid:
                S._TERMINALS[child_sid] = ent
                S._persist_terminal_registry()
        except Exception:
            pass
        if on_capture and child_sid:                    # DD-031: record merge_sid
            try:
                on_capture(child_sid)
            except Exception:
                pass
        if control_created:
            if child_sid:
                S._control_best_effort(
                    lambda: control.bind_session(
                        sid=child_sid, agent=child_agent.name, source="startup",
                        launch_token=token,
                        expected_generation=control_created["generation"],
                        event_id="session-start::" + token + "::" + child_sid),
                    context="subcard pre-minted session bind")
            else:
                S._control_best_effort(
                    lambda: control.advance_attempt(
                        control_created["attempt_id"], control_created["generation"],
                        "waiting_session"), context="subcard waiting session")
            if port:
                S._control_best_effort(
                    lambda: control.upsert_terminal(
                        terminal_id="terminal::" + token,
                        card_id=control_created["card_id"],
                        attempt_id=control_created["attempt_id"], session_id=child_sid,
                        generation=control_created["generation"], route_key=term_key,
                        holder_phase="alive", transport_phase="connecting",
                        pid=tproc.pid, port=port), context="subcard terminal state")
        # 父←子信息同步是惰性的(bin/subcard-context.py 在父卡下一轮 UserPromptSubmit
        # 时把子卡动态作为上下文带入),不在这里 push。

        def _probe_trust_dialog():
            """15s 后看子 claude 的屏:停在 folder-trust 对话框 = 它永远不会真正开始
            干活 —— 标注占位卡,驾驶舱据此给出可操作提示。"""
            if child_agent.name != "claude":
                return
            time.sleep(15)
            try:
                cap = subprocess.run(
                    [tmux, "-L", S._TMUX_SOCKET, "capture-pane", "-p", "-t", holder],
                    capture_output=True, text=True, timeout=5).stdout
                if any(m in cap for m in _TRUST_MARKERS):
                    print(f"[spawn] {wt_name}: child claude is stuck at the "
                          "folder-trust dialog", file=sys.stderr)
                    if S._created is not None:
                        S._created.annotate(str(S.CREATED_JSON), token, stuck_trust=True)
                elif S._created is not None:
                    S._created.annotate(str(S.CREATED_JSON), token, stuck_trust=False)
            except Exception:
                pass
        threading.Thread(target=_probe_trust_dialog, daemon=True).start()
        # ttyd was launched with ``-b /term/<term_key>``; its random-port root
        # is therefore a permanent 404.  Return the same-origin proxy route
        # used by every other Workbench terminal so local/LAN/native clients
        # all attach to the registered base path.
        url = self._term_url(term_key) if port else None
        payload = {"ok": True, "worktree_name": wt_name, "worktree": True,
                   "parent": attribution_parent, "url": url, "token": token,
                   "sid": child_sid, "agent": child_agent.name,
                   "name": card_name, **control_payload}
        if origin:
            payload["inherited_context"] = True
        if child_agent.name == "claude" and not repo_probably_trusted(main_repo):
            payload["trust_warning"] = ("该仓库似乎还没被 Claude 信任过 —— 子卡可能停在 "
                                        "folder-trust 确认;若无进展,打开它的终端按一下回车")
        return (200, payload)


    def _subcard_close_blockers(self, sid: str, wt_path: str | None,
                                main_repo: str | None = None,
                                branch: str | None = None) -> dict:
        """Reasons NOT to silently destroy a sub-card's worktree. `git worktree
        remove --force` + `branch -D` are irreversible, so before doing it we
        check for work the user almost certainly doesn't mean to nuke:
          - live:    the session is ACTIVELY RUNNING (AI generating) — closing
                     now interrupts a turn in flight.
          - dirty:   the worktree has UNCOMMITTED changes (lost on remove).
          - unmerged: the branch has COMMITS not yet reachable from any other
                     local or remote ref (lost on `branch -D`). This is the real
                     danger — committed work that was neither merged nor pushed.
        A merely-attached embedded terminal is NOT a blocker: the card you're
        driving always has one, and closing just tears the terminal down (no
        data loss). (2026-06-11: idle terminal used to gate close → every card
        you used refused to close; then refined dirty→unmerged per user.)
        Returns {live, dirty, unmerged, reasons, hint}; the caller turns any
        true flag into a 409 needs-confirm unless force=True."""
        live = dirty = unmerged = False
        reasons: list[str] = []
        try:
            if (S.live_snapshot().get(sid) or {}).get("status") == "running":
                live = True
                reasons.append("会话正在运行(AI 正在生成)")
        except Exception:
            pass
        if wt_path and os.path.isdir(wt_path):
            try:
                out = S._worktree._git(wt_path, "status", "--porcelain", timeout=10)
                if (out or "").strip():
                    dirty = True
                    # 列出具体文件:用户得能判断这是真活还是测试残渣
                    # (真实案例:一个 fftest 空目录挡住了已合并子卡的关闭)。
                    files = [ln[3:].strip() for ln in out.splitlines() if ln.strip()][:5]
                    more = "…" if len(out.splitlines()) > 5 else ""
                    reasons.append("worktree 有未提交的改动:" + "、".join(files) + more)
            except Exception:
                pass
        # Use the same local+remote reachability owner as the visible badge.
        # A pushed MR/source-branch tip survives local deletion; a later
        # local-only commit must make close unsafe again.
        if main_repo and branch:
            try:
                status = S._worktree.merge_status(
                    main_repo, wt_path, branch,
                    target_branch=self._recorded_base_branch(sid), force=True)
                if status and int(status.get("ahead") or 0) > 0:
                    unmerged = True
                    reasons.append(
                        "分支有提交还没保存到任何其它本地/远端分支(关闭会丢失)")
            except Exception:
                pass
        return {"live": live, "dirty": dirty, "unmerged": unmerged,
                "reasons": reasons, "hint": "；".join(reasons)}


    def _handle_subcard_close(self, body: dict):
        """DD-025: close a sub-card — delete its git worktree + branch, unregister it
        from subcards.json, kill its terminal, and tombstone its card. (Merge-back is
        done by the user beforehand; this is the cleanup.) Body: {sid?, id?, force?}.

        A pre-prompt Codex Card has no SID.  Its stable Card id is sufficient;
        the API resolves the owned launch token exactly once at this boundary.

        Live-guard: a sub-card whose session is still running / has a live terminal /
        has uncommitted changes is NOT destroyed on the first request — we return
        409 {needs_confirm} so the cockpit can hard-confirm; only force=True proceeds
        (and only force=True passes `--force` to `git worktree remove`)."""
        sid = (body.get("sid") or "").strip()
        iid = (body.get("id") or "").strip()
        force = bool(body.get("force"))
        requested_identity = sid or iid
        if not requested_identity:
            return self._reply(400, {"error": "card identity required"})
        identity = self._subcard_identity(requested_identity)
        if identity.get("card_id"):
            iid = str(identity["card_id"])
        sid = str(identity.get("current_sid") or requested_identity)
        # resolve the worktree + main repo from the child's own cwd up front, so the
        # guard can inspect it and the removal below can reuse it.
        main_repo = wt_path = wt_branch = None
        try:
            cwd = self._subcard_cwd(sid)
            cl = S._worktree.compute_code_location(cwd) if (cwd and S._worktree) else None
            if cl and cl.get("is_worktree") and cl.get("main_repo") and cl.get("worktree"):
                main_repo, wt_path = cl["main_repo"], cl["worktree"]
                wt_branch = cl.get("branch")   # the REAL branch (merge agents are
                # on merge-<slug>, not worktree-<slug> — guessing by slug missed it)
        except Exception:
            pass
        if not force:
            blk = self._subcard_close_blockers(sid, wt_path, main_repo, wt_branch)
            if blk["live"] or blk["dirty"] or blk["unmerged"]:
                return self._reply(409, {"needs_confirm": True, **blk})
        lifecycle_args = self._lifecycle_args(body, "subcard-close")
        base_event_id = lifecycle_args.pop("event_id", None)
        try:
            control_card = self._control_work_state(
                iid or sid, "deleting",
                event_id=(base_event_id + "::deleting") if base_event_id else None,
                **lifecycle_args,
            )
        except S._LifecycleCommandError as error:
            return self._reply_lifecycle_error(error)
        iid = (control_card or {}).get("id") or iid
        removed_wt = None
        # 1. kill its embedded terminal FIRST — so the claude inside isn't writing
        #    into a directory we're about to pull out from under it.
        try:
            if not self._close_terminal(sid, kill_holder=True):
                return self._reply(409, {
                    "error": "terminal changed",
                    "hint": "子卡终端身份已变化，已拒绝删除工作区，请重试。",
                    "retryable": True,
                })
        except Exception:
            return self._reply(500, {"error": "terminal cleanup failed"})
        # 2. remove the worktree + branch. Plain `remove` (no --force) when not
        #    confirmed: git itself refuses on a dirty/locked worktree — a backstop
        #    behind our own guard. force=True (user accepted the loss) → --force.
        cleanup_errors = []
        try:
            if main_repo and wt_path:
                ent = (S._created.by_sid(S._created.load(str(S.CREATED_JSON))).get(sid)
                       if S._created else None) or {}
                slug = ent.get("worktree_name") or os.path.basename(wt_path.rstrip("/"))
                rm = ["worktree", "remove"] + (["--force"] if force else []) + [wt_path]
                removed_result = S._worktree._git(main_repo, *rm, timeout=20)
                if removed_result is None and os.path.exists(wt_path):
                    cleanup_errors.append("git worktree remove failed: " + wt_path)
                S._worktree._git(main_repo, "worktree", "prune", timeout=10)
                branch = wt_branch or ("worktree-" + slug if slug else "")
                if branch:
                    branch_result = S._worktree._git(
                        main_repo, "branch", "-D", branch, timeout=10,
                    )
                    if branch_result is None and S._worktree._git(
                            main_repo, "rev-parse", "--verify", "--quiet", branch,
                            timeout=10) is not None:
                        cleanup_errors.append("git branch delete failed: " + branch)
                removed_wt = wt_path
        except Exception as error:
            cleanup_errors.append(str(error))
        if cleanup_errors:
            return self._reply(500, {
                "error": "subcard_cleanup_failed",
                "detail": "；".join(cleanup_errors),
                "committed": True,
                "retryable": True,
                "card_id": iid,
                "work_state": "deleting",
            })
        # 3. unregister from the sub-card registry + drop its Layer-1 summary
        if S._created is not None:
            try:
                legacy_token = str(
                    ((identity.get("card") or {}).get("legacy_token") or "")
                )
                if legacy_token:
                    S._created.remove(str(S.CREATED_JSON), legacy_token)
                for alias in identity.get("aliases") or [sid]:
                    S._created.remove_by_sid(str(S.CREATED_JSON), alias)
            except Exception:
                pass
        session_ids = [
            str(row.get("sid") or "")
            for row in ((identity.get("card") or {}).get("sessions") or [])
            if isinstance(row, dict) and row.get("sid")
        ]
        for session_id in session_ids or [sid]:
            # A launch token has no Layer-1 summary; unlinking it is a harmless
            # no-op while keeping the legacy Session-only path compatible.
            _drop_summary(session_id)
        # 4. finalize the authoritative tombstone, then project it to the
        # compatibility assembler guard and derived dashboard.
        if iid:
            try:
                control_card = self._control_work_state(
                    iid, "deleted",
                    event_id=(base_event_id + "::deleted") if base_event_id else None,
                    **lifecycle_args,
                )
            except S._LifecycleCommandError as error:
                return self._reply_lifecycle_error(error)
            try:
                projection_sid = (
                    sid if sid in session_ids
                    else session_ids[0] if session_ids else ""
                )
                self._tombstone_card(iid, projection_sid)
            except Exception as error:
                return self._reply_projection_error(error, control_card, "deleted")
        # 5. DD-031「中途放弃 → 手动关」:closing either side of a merge (the
        # merge AGENT card or the original sub-card) must CANCEL its job — a
        # stuck 'resolving' job holds the serial gate and blocks every future
        # merge. Sweep the agent's leftovers, then start the next queued merge.
        if S._merge is not None:
            try:
                job = next((j for j in S._merge.load(str(S.MERGE_JOBS_JSON)).get("jobs", [])
                            if sid in (j.get("merge_sid"), j.get("sub_sid"))), None)
                if job:
                    if sid == job.get("sub_sid") and job.get("merge_slug"):
                        # sub-card closed mid-merge → its agent is now pointless
                        wt_dir = os.path.join(job["main_repo"], ".claude",
                                              "worktrees", job["merge_slug"])
                        if job.get("merge_sid"):
                            self._teardown_worktree_card(job["merge_sid"], force=True)
                        S._worktree._git(job["main_repo"], "worktree", "remove",
                                         "--force", wt_dir, timeout=20)
                        S._worktree._git(job["main_repo"], "worktree", "prune", timeout=10)
                        S._worktree._git(job["main_repo"], "branch", "-D",
                                         job["merge_slug"], timeout=10)
                    S._merge.remove_job(str(S.MERGE_JOBS_JSON), job["sub_sid"])
                    nxt = S._merge.next_queued(str(S.MERGE_JOBS_JSON))
                    if nxt:
                        self._start_merge_job(nxt)
            except Exception as e:
                print(f"[subcard-close] merge-job cancel failed: {e}", file=sys.stderr)
        return self._reply(200, {
            "ok": True,
            "removed_worktree": removed_wt,
            "card_id": iid,
            "work_state": "deleted",
        })

    # ---- DD-031: sub-card merge closure -----------------------------------


    def _parent_of_sid(self, sid: str) -> str:
        try:
            ent = self._created_entry_for_subcard(sid)
            if ent.get("parent"):
                return ent["parent"]
        except Exception:
            pass
        return ""


    def _teardown_worktree_card(self, sid: str, force: bool = True):
        """Remove a worktree card's worktree+branch, unregister, tombstone. Reused by
        merge auto-close (original sub-card AND the merge-agent)."""
        try:
            control_card = self._control_work_state(
                sid, "deleting",
                event_id="subcard-teardown::" + sid + "::deleting",
            )
        except S._LifecycleCommandError as error:
            print(f"[teardown] {sid[:12]}: lifecycle begin rejected: {error}",
                  file=sys.stderr)
            return None
        iid = (control_card or {}).get("id") or self._card_id_for_sid(sid)
        try:
            if not self._close_terminal(sid, kill_holder=True):
                print(f"[teardown] {sid[:12]}: terminal identity changed",
                      file=sys.stderr)
                return None
        except Exception:
            return None
        cl = None
        try:
            cwd = self._subcard_cwd(sid)
            cl = S._worktree.compute_code_location(cwd) if (cwd and S._worktree) else None
        except Exception:
            cl = None
        removed = None
        cleanup_failed = False
        if not (cl and cl.get("is_worktree") and cl.get("main_repo") and cl.get("worktree")):
            print(f"[teardown] {sid[:12]}: no worktree location resolved ({cl})",
                  file=sys.stderr)
        else:
            main_repo, wt, branch = cl["main_repo"], cl["worktree"], cl.get("branch")
            try:
                rm = ["worktree", "remove"] + (["--force"] if force else []) + [wt]
                if S._worktree._git(main_repo, *rm, timeout=20) is None:
                    print(f"[teardown] {sid[:12]}: worktree remove failed: {wt}",
                          file=sys.stderr)
                    if os.path.exists(wt):
                        cleanup_failed = True
                S._worktree._git(main_repo, "worktree", "prune", timeout=10)
                if branch and S._worktree._git(main_repo, "branch", "-D", branch,
                                             timeout=10) is None:
                    print(f"[teardown] {sid[:12]}: branch -D failed: {branch}",
                          file=sys.stderr)
                    if S._worktree._git(
                            main_repo, "rev-parse", "--verify", "--quiet", branch,
                            timeout=10) is not None:
                        cleanup_failed = True
                removed = wt
            except Exception as e:
                print(f"[teardown] {sid[:12]}: {e}", file=sys.stderr)
                cleanup_failed = True
        if cleanup_failed:
            return None
        try:
            if S._created:
                S._created.remove_by_sid(str(S.CREATED_JSON), sid)
        except Exception:
            pass
        _drop_summary(sid)
        if iid:
            try:
                control_card = self._control_work_state(
                    iid, "deleted",
                    event_id="subcard-teardown::" + sid + "::deleted",
                )
                self._tombstone_card(iid, sid)
            except Exception as error:
                print(f"[teardown] {sid[:12]}: finalize failed: {error}",
                      file=sys.stderr)
        return removed


    def _merge_instruction(self, target: str) -> str:
        return ("【把这张子卡合并回 " + target + " ——第一步,只需你做这一步】\n"
                "在当前分支运行: git merge " + target + " ,把 " + target + " 的最新代码合进来。"
                "若有冲突,理解双方代码的语义合出正确结果(不是简单二选一),"
                "然后 git add -A && git commit(默认合并提交信息即可)。"
                "若某处冲突拿不准怎么解,停下来把冲突点和疑问清楚地告诉用户,等用户回答。\n"
                "完成后无需再做别的:stray 会自动把 " + target + " 快进到你这个分支(因为 "
                + target + " 被主检出占用,只有 stray 能安全完成最后这步 fast-forward)。"
                "只做 git merge 这一件事,不要改与合并无关的东西,也不要尝试 checkout/"
                "push 到 " + target + "(git 会拒绝,且不需要)。")

    def _nudge_sub_session(self, sid: str, text: str) -> bool:
        """Deliver an instruction to the sub-card's OWN session if it's live in
        a tmux holder. Stable Card holder ownership outranks a guessed name:
        resumed Codex cards keep token-named holders while their current SID
        changes, so guessing stray-<sid8> can target a historical process."""
        identity = self._subcard_identity(sid)
        current = identity["current_sid"] or sid
        holders = []
        card_id = identity["card_id"]
        if card_id:
            try:
                store = S._control_store()
                durable = store.terminal_holders(
                    card_id=card_id, states=("active", "reserved"),
                ) if store is not None else []
                durable.sort(key=lambda row: (
                    str(row.get("session_id") or "") == current,
                    str(row.get("updated_at") or row.get("created_at") or ""),
                ), reverse=True)
                holders.extend(
                    row.get("holder_name") for row in durable
                    if row.get("holder_kind") == "tmux"
                    and (not current or not row.get("session_id")
                         or str(row.get("session_id")) == current)
                    and (not row.get("holder_namespace")
                         or row.get("holder_namespace") == S._TMUX_SOCKET)
                )
            except Exception:
                pass
        runtime_aliases = [current] if card_id and current else identity["aliases"]
        for alias in runtime_aliases:
            ent = S._TERMINALS.get(alias) or {}
            holders.append(ent.get("name"))
        holders.extend("stray-" + alias[:8] for alias in runtime_aliases)
        for holder in dict.fromkeys(value for value in holders if value):
            if holder and self._send_to_holder(holder, text):
                return True
        return False

    def _resume_sub_with(self, sid: str, text: str) -> bool:
        """The sub-card session is dead → resume it DETACHED in the standard
        holder, seeded with the instruction. It carries its full conversation
        context (it wrote the code — better at resolving its own conflicts than
        any fresh agent). The cockpit terminal later attaches to this SAME
        holder, so it stays single-driver."""
        identity = self._subcard_identity(sid)
        sid = identity["current_sid"] or sid
        cwd = self._subcard_cwd(sid)
        if not cwd or not os.path.isdir(cwd):
            return False
        agent = S._agent_for_sid(sid)
        launcher, tmux = shutil.which(agent.cli), shutil.which("tmux")
        if not (launcher and tmux):
            return False
        holder = "stray-" + sid[:8]
        parts = [launcher] + agent.resume_flags(sid) + [text]
        inner = ("cd " + shlex.quote(cwd) + " && exec "
                 + " ".join(shlex.quote(p) for p in parts))
        try:
            if not S._TMUX_CONF.exists():
                S._TMUX_CONF.write_text("set -g status off\nset -g mouse off\nset -g escape-time 10\n")
        except Exception:
            pass
        try:
            r = subprocess.run([tmux, "-L", S._TMUX_SOCKET, "-f", str(S._TMUX_CONF),
                                "new-session", "-d", "-s", holder, "bash", "-lc", inner],
                               capture_output=True, timeout=20)
            return r.returncode == 0
        except Exception:
            return False

    def _start_merge_job(self, job: dict) -> bool:
        """DD-034: the sub-card IS its own merge agent — no extra card, no
        merge-<slug> branch. Inject the merge instruction into the sub-card's
        own session (live holder → send-keys; dead → detached resume); it runs
        `git merge <target>` on ITS OWN branch, then landing fast-forwards the
        target to the sub branch tip."""
        sub_sid, target = job["sub_sid"], job["target_branch"]
        text = self._merge_instruction(target)
        ok = self._nudge_sub_session(sub_sid, text) or self._resume_sub_with(sub_sid, text)
        if ok:
            S._merge.update_job(str(S.MERGE_JOBS_JSON), sub_sid, state="resolving")
        return ok


    def _handle_subcard_merge(self, body: dict):
        """Start (or queue) a merge of a sub-card back to a target branch. DD-031."""
        if S._merge is None or S._worktree is None:
            return self._reply(503, {"error": "merge unavailable"})
        sid = (body.get("sid") or "").strip()
        target = (body.get("target") or "").strip()
        force = bool(body.get("force"))
        if not sid:
            return self._reply(400, {"error": "sid required"})
        # Merge is a stable-Card command even though the compatibility API still
        # accepts a SID. Normalize before resolving the worktree, base branch,
        # queue key and live holder so a resumed Card never wakes an old Session.
        sid = self._subcard_identity(sid)["current_sid"] or sid
        cwd = self._subcard_cwd(sid)
        cl = S._worktree.compute_code_location(cwd) if cwd else None
        if not cl or not cl.get("is_worktree"):
            return self._reply(400, {"error": "不是子卡 worktree", "hint": "只有 worktree 子卡能合并"})
        main_repo, sub_wt, sub_branch = cl["main_repo"], cl["worktree"], cl.get("branch") or ""
        sub_slug = (sub_branch[len("worktree-"):] if sub_branch.startswith("worktree-")
                    else os.path.basename(sub_wt.rstrip("/")))
        if not target:
            # Default to the branch this sub-card was FORKED from (recorded at spawn)
            # — that's the parent card's branch, the branch it should land on. Only
            # fall back to main_repo's live HEAD if nothing was recorded (legacy
            # sub-cards). Recompute-from-HEAD was the develop-instead-of-CR bug.
            target = self._recorded_base_branch(sid) \
                or (S._worktree._git(main_repo, "branch", "--show-current") or "").strip() \
                or "main"
        target_exists = S._worktree._git(main_repo, "rev-parse", "--verify", "--quiet", target) is not None
        commits_ahead = 0
        if target_exists and sub_branch:
            try:
                commits_ahead = int((S._worktree._git(
                    main_repo, "rev-list", "--count", target + ".." + sub_branch) or "0") or "0")
            except (TypeError, ValueError):
                commits_ahead = 0
        sub_dirty = bool((S._worktree._git(sub_wt, "status", "--porcelain") or "").strip())
        dec = S._merge.evaluate_precheck(commits_ahead, sub_dirty, target_exists)
        if not dec["ok"]:
            return self._reply(400, {"error": dec["reason"]})
        if dec["warn"] and not force:
            return self._reply(409, {"needs_confirm": True, "warn": dec["warn"]})
        job, started = S._merge.add_job(str(S.MERGE_JOBS_JSON), sub_sid=sid, sub_slug=sub_slug,
                                      target_branch=target, main_repo=main_repo)
        if started and job.get("state") == "queued":
            if not self._start_merge_job(job):
                # can't reach the sub session (no holder, no resumable cwd) —
                # don't leave a stuck job holding the serial gate
                S._merge.remove_job(str(S.MERGE_JOBS_JSON), sid)
                return self._reply(500, {"error": "无法唤起子卡会话来执行合并",
                                         "hint": "打开这张子卡的终端再点合并"})
        elif not started and job.get("state") in ("resolving",):
            # job already running: a re-click means "re-merge" — e.g. the target
            # advanced (you committed the WIP that was blocking the FF) and the
            # sub must re-absorb it. Re-nudge + clear any stale wip_block.
            target_tip = (S._worktree._git(main_repo, "rev-parse", target) or "").strip()
            S._merge.update_job(str(S.MERGE_JOBS_JSON), sid, wip_block=None,
                                land_error=None, land_error_kind=None,
                                land_error_detail=None, catchup_target_tip=target_tip,
                                catchup_sent_at=time.time())
            self._nudge_sub_session(sid, self._merge_instruction(target)) or \
                self._resume_sub_with(sid, self._merge_instruction(target))
            S._request_repo_codeloc_refresh(main_repo, sid)
            return self._reply(200, {"ok": True, "requeued": True, "target": target,
                                     "hint": "已让子卡重新合并 " + target})
        S._request_repo_codeloc_refresh(main_repo, sid)
        return self._reply(200, {"ok": True, "queued": not started, "target": target})


    @staticmethod
    def _send_to_holder(holder: str, text: str) -> bool:
        """Inject one message into a live tmux holder's interactive claude
        (send-keys text + Enter). False when the holder is gone/dead."""
        if not holder:
            return False
        tmux = shutil.which("tmux")
        if not tmux:
            return False
        if subprocess.run([tmux, "-L", S._TMUX_SOCKET, "has-session", "-t", holder],
                          capture_output=True, timeout=5).returncode != 0:
            return False
        try:
            subprocess.run([tmux, "-L", S._TMUX_SOCKET, "send-keys", "-t", holder,
                            "-l", text], capture_output=True, timeout=5, check=True)
            time.sleep(0.3)   # let the TUI ingest the paste before submitting
            subprocess.run([tmux, "-L", S._TMUX_SOCKET, "send-keys", "-t", holder,
                            "Enter"], capture_output=True, timeout=5, check=True)
            return True
        except Exception:
            return False

    def _land_blocked_catchup(self, job: dict, reason: str, instruction: str):
        """A landing that needs the sub-card to do more merge work first: nudge
        its own session automatically (the user shouldn't have to relay
        'git merge … 追上' by hand), then tell the UI what happened."""
        jobs_path = str(S.MERGE_JOBS_JSON)
        target_tip = (S._worktree._git(job["main_repo"], "rev-parse",
                                      job["target_branch"]) or "").strip()
        claimed = S._merge.claim_catchup_nudge(
            jobs_path, job["sub_sid"], target_tip)
        if not claimed:
            return self._reply(409, {
                "error": reason, "catchup_sent": False, "catchup_deduped": True,
                "hint": "已通知子卡处理这版目标分支，等待它完成即可"})
        sent = (self._nudge_sub_session(job["sub_sid"], instruction)
                or self._resume_sub_with(job["sub_sid"], instruction))
        if not sent:
            # A dead holder can be transient. Do not permanently consume this
            # target-tip reservation unless the instruction was delivered.
            S._merge.release_catchup_nudge(jobs_path, job["sub_sid"], target_tip)
        return self._reply(409, {
            "error": reason, "catchup_sent": sent,
            "hint": ("已自动让子卡处理,完成后再点落地" if sent else
                     "子卡会话无法唤起 —— 打开它的终端,让它 "
                     + instruction.splitlines()[0])})

    def _handle_subcard_land(self, body: dict):
        """DD-034: fast-forward the target branch to the SUB-CARD branch tip
        (the sub merged the target into itself beforehand), then start the next
        queued merge. The sub-card SURVIVES landing — it may keep working; the
        user closes it with × when done."""
        if S._merge is None or S._worktree is None:
            return self._reply(503, {"error": "merge unavailable"})
        msid = (body.get("merge_sid") or "").strip()
        sub_sid = (body.get("sub_sid") or "").strip()
        force = bool(body.get("force"))
        job = S._merge.job_by_merge_sid(str(S.MERGE_JOBS_JSON), msid) if msid else None
        if not job and sub_sid:
            job = next((j for j in S._merge.load(str(S.MERGE_JOBS_JSON)).get("jobs", [])
                        if j.get("sub_sid") == sub_sid), None)
        if not job and msid:
            # DD-034: no separate agent sid anymore — the sub IS the agent, so a
            # legacy client passing merge_sid may actually mean the sub itself.
            job = next((j for j in S._merge.load(str(S.MERGE_JOBS_JSON)).get("jobs", [])
                        if j.get("sub_sid") == msid), None)
        if not job:
            return self._reply(404, {"error": "找不到合并任务"})
        # A queued legacy job can predate attaching the workspace manifest.
        # Resolve the job's real child, including when a separate merge SID was
        # passed, before the old outer-repository fast-forward path.
        control = S._control_store()
        if control:
            workspace = S._workspace_api.service(control)
            identity = self._subcard_identity(job["sub_sid"])
            if identity.get("card_id") and workspace.binding(identity["card_id"]):
                return self._reply(409, {
                    "error": "workspace_delivery_not_supported",
                    "hint": "该卡已接入多仓库工作区，请按明确目标逐仓交付。",
                })
        main_repo, target = job["main_repo"], job["target_branch"]
        sub_branch = "worktree-" + (job.get("sub_slug") or "")
        if S._worktree._git(main_repo, "rev-parse", "--verify", "--quiet", sub_branch) is None:
            return self._reply(400, {"error": "子卡分支不存在:" + sub_branch})
        # Readiness = the sub branch CONTAINS the target (it merged target into
        # itself). Covers both "hasn't merged yet" and "target advanced since" —
        # either way, nudge the sub to (re-)merge. New sub commits made after
        # the merge are NOT a problem anymore: landing FFs to the sub TIP, so
        # they ride along instead of being dropped (the DD-031 gate is obsolete).
        if S._worktree._git(main_repo, "merge-base", "--is-ancestor",
                            target, sub_branch) is None:
            return self._land_blocked_catchup(
                job, "子卡还没合并目标分支(或目标又前进了)—— 已让子卡先 merge " + target,
                self._merge_instruction(target))
        cur = (S._worktree._git(main_repo, "branch", "--show-current") or "").strip()
        checked_out_here = (cur == target)
        # Attempt the FF and let GIT be the precise judge of WIP safety: a
        # `merge --ff-only` only refuses when the working tree has uncommitted
        # changes to a file the FF would update (verified 2026-06-11). Unrelated
        # WIP fast-forwards fine and is preserved — so we DON'T pre-block on a
        # merely-dirty checkout; we try, and treat a refusal as the genuine
        # same-file conflict it is.
        if checked_out_here:
            out, err = S._worktree._git2(main_repo, "merge", "--ff-only", sub_branch, timeout=40)
        else:  # target not checked out here → advance the ref (FF-enforced); no
               # working tree to conflict, so this never WIP-blocks.
            out, err = S._worktree._git2(main_repo, "push", ".", sub_branch + ":" + target, timeout=40)
        if out is None:
            blob = (err or "")
            failure = classify_land_failure(blob)
            # sub already contains target (readiness passed above), so a refusal
            # here is a same-file WIP conflict in the main checkout, NOT a
            # stale base. Record it on the job for the UI; do NOT nudge the sub.
            if failure["kind"] == "wip_conflict":
                files = [l.strip().lstrip(". \t") for l in blob.splitlines()
                         if l.startswith("\t")]
                S._merge.update_job(str(S.MERGE_JOBS_JSON), job["sub_sid"],
                                    wip_block=("、".join(files[:4]) or "若干文件"),
                                    land_error=failure["message"],
                                    land_error_kind=failure["kind"],
                                    land_error_detail=failure["detail"])
                return self._reply(409, {"wip_blocked": True,
                    "files": files,
                    "reason": "主卡(" + target + ")有未提交改动挡住落地:" + ("、".join(files[:4]) or ""),
                    "hint": "在主卡 git stash(落地后再 pop)即可自动落地;或 commit 那几个文件后重新点合并"})
            # The target can move in the small window between readiness and the
            # FF. Re-check ancestry before asking the sub-card to merge again.
            # Any other Git/OS failure must NOT become a prompt storm.
            if S._worktree._git(main_repo, "merge-base", "--is-ancestor",
                                target, sub_branch) is None:
                return self._land_blocked_catchup(
                    job, "目标分支刚刚前进了,这次落地不再是 fast-forward —— 已让子卡追上",
                    self._merge_instruction(target))
            S._merge.update_job(str(S.MERGE_JOBS_JSON), job["sub_sid"],
                                land_error=failure["message"],
                                land_error_kind=failure["kind"],
                                land_error_detail=failure["detail"])
            return self._reply(409, {
                "land_failed": True, "catchup_sent": False,
                "error": "目标分支仍是子卡祖先，但 Git 无法完成 fast-forward",
                "kind": failure["kind"],
                "detail": failure["detail"],
                "hint": failure["message"] + "；stray 将稍后重试落地"})
        # DD-034(用户决策): the sub-card SURVIVES landing. It may keep working
        # on the same branch; the user closes it with × when truly done. No
        # teardown, no auto-close — just clear the job and advance the queue.
        S._merge.remove_job(str(S.MERGE_JOBS_JSON), job["sub_sid"])
        nxt = S._merge.next_queued(str(S.MERGE_JOBS_JSON))
        if nxt:
            try:
                self._start_merge_job(nxt)
            except Exception:
                pass
        # Landing changed both the sub/target relationship and usually the main
        # checkout HEAD. Refresh only cards already known to belong to this repo.
        S._request_repo_codeloc_refresh(main_repo, job.get("sub_sid") or "")
        threading.Thread(target=S.regenerate_html, daemon=True).start()
        return self._reply(200, {"ok": True, "target": target, "landed": sub_branch,
                                 "kept": True,
                                 "hint": "子卡保留,可继续使用;不需要时点 × 关闭"})
