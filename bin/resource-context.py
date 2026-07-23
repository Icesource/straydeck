#!/usr/bin/env python3
"""把【本卡的外部资源 + 最新状态】喂给卡里正在驱动的 agent。

用户 2026-06-24 的 gap:驾驶舱右侧给人看的 MR/CR/发布单及 live 状态,卡内会话的
agent 却看不到 —— 它在盲目地催一个早已合并的 CR、或不知道发布已回滚。

走和 subcard-context.py 同一条天然同步点:UserPromptSubmit hook 的 stdout 会作为
上下文附进该轮(零额外对话轮、零状态污染)。注入节奏(用户拍板):
  · 每 3 轮重注一次(全量,把资源态顶回最近上下文 → 扛住长会话压缩),
  · 任一资源状态相比上次注入有变化时立刻重注(别错过 CR 合并 / 发布回滚)。
首轮天然命中(无快照=视作变化)。没有外部资源的会话 → 零输出、零开销。

状态来源 = dashboard.json 的 artifacts + resource-status.json sidecar(实查结果),
与右侧面板同源。永不失败、永不阻塞(任何异常静默吞,exit 0)。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

try:
    from _repo_root import repo_root
    REPO_ROOT = repo_root()
except Exception:
    REPO_ROOT = Path(__file__).resolve().parent.parent

EVERY_N_TURNS = 3                       # 每 N 轮重注一次(顶回最近上下文)
_CODELOC = {"branch", "tag", "worktree", "dir"}      # 非外部资源,跳过
_TYPE_LABEL = {"mr": "MR", "cr": "CR", "pr": "PR", "deployment": "DP", "issue": "ISSUE"}
# 状态枚举 → 简短中文(与 cockpit RES_ST 对齐);pending 对发布单读「发布中」
_ST_LABEL = {"pending": "待评审", "open": "待处理", "active": "活跃",
             "approved": "已通过", "live": "已发布", "merged": "已合并",
             "released": "已发布", "closed": "已关闭", "wontfix": "不修复",
             "stale": "已过期", "rolled-back": "已回滚", "unknown": "状态未知"}
_TERMINAL = {"merged", "closed", "wontfix", "released", "rolled-back", "stale", "live"}


def _read_stdin() -> dict:
    try:
        import select
        if sys.stdin.isatty():
            return {}
        r, _, _ = select.select([sys.stdin], [], [], 0.5)
        if not r:
            return {}
        return json.loads(sys.stdin.read() or "{}")
    except Exception:
        return {}


def _st_label(status: str, typ: str) -> str:
    if status == "pending" and typ in ("deployment", "publish", "deploy"):
        return "发布中"
    return _ST_LABEL.get(status, status or "状态未知")


def _card_artifacts(dash: dict, sid: str):
    """Artifacts of the card the agent is DRIVING. Prefer the ACTIVE card (its
    `sessions` contains sid, not sealed) — a sealed card (sessions:[], origin==sid)
    is frozen history (DD-019) and would otherwise shadow the live one. Falls back
    to any sid-owned card so a session that only has a sealed card still shows."""
    fallback = None
    for ws in (dash or {}).get("workspaces", []) or []:
        for it in (ws.get("initiatives") or []):
            if sid in (it.get("sessions") or []) and not it.get("sealed"):
                return it.get("artifacts") or []
            if fallback is None and (sid in (it.get("sessions") or [])
                                     or it.get("origin_session") == sid):
                fallback = it.get("artifacts") or []
    return fallback


def digest(artifacts, sidecar, eff_status, state: dict) -> tuple[str, dict]:
    """Pure: given the card's artifacts + status sidecar + an effective-status fn,
    decide whether to (re)inject and build the block. Returns (text, new_state).

    Inject when: turns-since-last >= EVERY_N_TURNS, OR the status snapshot changed
    since the last injection. Otherwise "" (just bumps the turn counter)."""
    snap = {}
    by_ref = {}                                          # (type, ref) → (rank, t, ref, st, title)
    for a in (artifacts or []):
        if not isinstance(a, dict):
            continue
        t = (a.get("type") or "").lower()
        ref = str(a.get("ref_id") or "").strip()
        if t in _CODELOC or not ref or t not in _TYPE_LABEL:
            continue
        st = eff_status(a) or (a.get("status") or "")
        snap[a.get("identity") or f"{t}:{ref}"] = st
        rank = 2 if st in _TERMINAL else (0 if st in ("approved", "rolled-back") else 1)
        title = ((a.get("title") or "").strip().splitlines() or [""])[0][:46]
        # dedup by (type, ref): the same number can appear as two artifacts with
        # conflicting status (e.g. 待评审 + 已合并) — keep the settled one (rank 2)
        # so the agent sees one truthful line, not a contradiction.
        prev = by_ref.get((t, ref))
        if prev is None or rank > prev[0]:
            by_ref[(t, ref)] = (rank, t, ref, st, title)
    rows = list(by_ref.values())

    turns = int(state.get("turns", 0)) + 1
    changed = snap != (state.get("snap") if isinstance(state.get("snap"), dict) else None)
    if not rows:
        return "", {"turns": 0, "snap": {}}              # nothing to show; keep cheap
    if not (turns >= EVERY_N_TURNS or changed):
        return "", {"turns": turns, "snap": state.get("snap")}   # not due yet

    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    lines = []
    for _, t, ref, st, title in rows[:20]:
        lbl = _TYPE_LABEL.get(t, t.upper())
        lines.append(f"· {lbl} {ref} {_st_label(st, t)}" + (f" — {title}" if title else ""))
    block = ("[stray] 本卡外部资源(你正在驱动这张卡,以下是它挂着的 MR/CR/发布单及"
             "最新状态;已合并/已关闭/已发布=已落地,别重复催办):\n" + "\n".join(lines))
    return block, {"turns": 0, "snap": snap}


def context_for_payload(payload: dict) -> str:
    """Return resource context for one decoded prompt and persist cadence state."""
    if (payload.get("hook_event_name") or "") not in ("", "UserPromptSubmit"):
        return ""
    sid = payload.get("session_id") or os.environ.get("CLAUDE_SESSION_ID") or ""
    if not sid:
        return ""
    cache = REPO_ROOT / "cache"
    try:
        dash = json.loads((cache / "dashboard.json").read_text())
    except Exception:
        return ""
    artifacts = _card_artifacts(dash, sid)
    if artifacts is None:
        return ""
    # canonicalize identities + load the live-status sidecar so we read the SAME
    # statuses the cockpit panel shows. Imports are pure libs (no serve startup,
    # no network — the sidecar is the cached live result).
    sys.path.insert(0, str(REPO_ROOT / "bin"))
    try:
        import _resources
        _resources.canonicalize_all(artifacts)
    except Exception:
        pass
    sidecar = {}
    eff = lambda a: (a.get("status") or "")
    try:
        import _status_refresh
        try:
            sidecar = json.loads((cache / "resource-status.json").read_text()) or {}
        except Exception:
            sidecar = {}
        eff = lambda a: _status_refresh.effective_status(a, sidecar)
    except Exception:
        pass

    state_dir = cache / "resource-notify"
    state_file = state_dir / f"{sid}.json"
    try:
        state = json.loads(state_file.read_text())
        if not isinstance(state, dict):
            state = {}
    except Exception:
        state = {}
    block, new_state = digest(artifacts, sidecar, eff, state)
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        tmp = str(state_file) + ".tmp"
        with open(tmp, "w") as f:
            json.dump(new_state, f, ensure_ascii=False)
        os.replace(tmp, state_file)
    except Exception:
        pass
    return block


def main() -> int:
    block = context_for_payload(_read_stdin())
    if block:
        print(block)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
