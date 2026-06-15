#!/usr/bin/env python3
"""DD-037: milestone-bounded autonomy — front-load + triage, NO watchdog.

Front-load a large, clear, *checkable* milestone for a card and write it as a
standing autonomous mandate into the card's **worktree `CLAUDE.local.md`** — the
only Claude Code memory home that BOTH survives context compaction (root-level →
re-read from disk) AND scopes to a single card (one card = one worktree, DD-022).
A long run will compact; the mandate must not get dropped. See DD-037 §2.

stray's role is front-load (handoff prep) + triage the return (the existing
Layer-1 + attention bands). It does NOT watch/drive/auto-continue the session —
that would rebuild an agent supervisor, which the project constitution forbids
(DD-037 §Rejected). The autonomy and its drift / premature-done safeguards live
INSIDE Claude Code, as the mandate text below.

Lifecycle: write the block on `set`; REMOVE it on `reached` / `clear` — worktrees
get reused, and a stale mandate must never leak into the next session there.

Pure string helpers (render/upsert/remove) are separated from file IO so they
unit-test without a real repo. Run via `stray milestone …`.

Usage:
  stray milestone set <sid> --goal "…" --done "c1" --done "c2" [--out "x"]
  stray milestone set <sid> --json <file|->          # {goal,done_criteria,out_of_scope}
  stray milestone show <sid>
  stray milestone reached <sid>                       # state=reached, clear mandate
  stray milestone clear <sid>                         # state=abandoned, clear mandate
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone

BLOCK_START = "<!-- stray:milestone:start -->"
BLOCK_END = "<!-- stray:milestone:end -->"
_BLOCK_RE = re.compile(re.escape(BLOCK_START) + r".*?" + re.escape(BLOCK_END),
                       re.DOTALL)


# ---------- pure string helpers (unit-tested) -------------------------------


def render_block(m: dict) -> str:
    """Render the delimited CLAUDE.local.md mandate block for a milestone.
    Pure: same input → same output. Includes the start/end markers."""
    lines = [
        BLOCK_START,
        "## 里程碑(stray 托管 · 勿手改)",
        "",
        f"**目标**:{(m.get('goal') or '').strip()}",
        "",
        "**done 标准(全部满足才算完成)**:",
    ]
    for c in (m.get("done_criteria") or []):
        c = str(c).strip()
        if c:
            lines.append(f"- [ ] {c}")
    out = [str(x).strip() for x in (m.get("out_of_scope") or []) if str(x).strip()]
    if out:
        lines.append("")
        lines.append("**范围外(别碰)**:" + "、".join(out))
    lines += [
        "",
        "自主授权:朝这个里程碑持续推进,不要每跑一小步就停下来确认。",
        "宣布完成前,逐条核验 done 标准并给出证据;任一条没法证明就别说做完了。",
        "撞上里程碑范围外的决定、或真卡住了,停下来把问题交出来,不要自己猜。",
        BLOCK_END,
    ]
    return "\n".join(lines)


def upsert_block(content: str, block: str) -> str:
    """Insert `block` into `content`, replacing any existing stray:milestone
    block. Preserves the user's own surrounding text. Pure."""
    content = content or ""
    if _BLOCK_RE.search(content):
        return _BLOCK_RE.sub(lambda _m: block, content)
    base = content.rstrip("\n")
    if not base:
        return block + "\n"
    return base + "\n\n" + block + "\n"


def remove_block(content: str) -> str:
    """Strip the stray:milestone block, tidy blank lines. Pure. Returns "" when
    nothing else remains (caller may then delete the file)."""
    content = content or ""
    new = _BLOCK_RE.sub("", content)
    new = re.sub(r"\n{3,}", "\n\n", new).strip("\n")
    return (new + "\n") if new else ""


# ---------- IO helpers ------------------------------------------------------


def _iso(now=None) -> str:
    dt = now or datetime.now(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def store_path(cache_dir: str, sid: str) -> str:
    return os.path.join(cache_dir, "milestones", f"{sid}.json")


def load_milestone(path: str) -> dict | None:
    try:
        d = json.load(open(path))
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def save_milestone(path: str, m: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _claude_local(worktree: str) -> str:
    return os.path.join(worktree, "CLAUDE.local.md")


def write_mandate(worktree: str, m: dict) -> str:
    """Upsert the mandate block into <worktree>/CLAUDE.local.md. Returns the path."""
    p = _claude_local(worktree)
    cur = ""
    if os.path.exists(p):
        cur = open(p, encoding="utf-8").read()
    new = upsert_block(cur, render_block(m))
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(new)
    os.replace(tmp, p)
    return p


def clear_mandate(worktree: str) -> bool:
    """Remove the mandate block from <worktree>/CLAUDE.local.md. Deletes the file
    if nothing else remains. Returns True if a block was present."""
    p = _claude_local(worktree)
    if not os.path.exists(p):
        return False
    cur = open(p, encoding="utf-8").read()
    if not _BLOCK_RE.search(cur):
        return False
    new = remove_block(cur)
    if new:
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(new)
        os.replace(tmp, p)
    else:
        os.remove(p)
    return True


def worktree_for_sid(created_file: str, sid: str) -> str | None:
    """Resolve a card's worktree path from the created-cards registry (DD-030).
    v1 covers sub-cards, which record `worktree_path` at spawn. Returns an
    existing directory path or None."""
    try:
        import _created  # sibling in bin/ (sys.path[0] when run as a script)
        ent = _created.by_sid(_created.load(created_file)).get(sid) or {}
    except Exception:
        ent = {}
    wt = ent.get("worktree_path")
    if wt and os.path.isdir(wt):
        return wt
    return None


# ---------- CLI -------------------------------------------------------------


def _repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _resolve_worktree(args, created_file) -> str | None:
    if getattr(args, "worktree", None):
        return args.worktree if os.path.isdir(args.worktree) else None
    return worktree_for_sid(created_file, args.sid)


def cmd_set(args, cache_dir, created_file) -> int:
    if args.json:
        raw = sys.stdin.read() if args.json == "-" else open(args.json).read()
        try:
            spec = json.loads(raw)
        except json.JSONDecodeError as e:
            print(f"milestone set: bad --json: {e}", file=sys.stderr)
            return 2
        goal = (spec.get("goal") or "").strip()
        done = [str(x).strip() for x in (spec.get("done_criteria") or []) if str(x).strip()]
        out = [str(x).strip() for x in (spec.get("out_of_scope") or []) if str(x).strip()]
    else:
        goal = (args.goal or "").strip()
        done = [c.strip() for c in (args.done or []) if c.strip()]
        out = [x.strip() for x in (args.out or []) if x.strip()]

    if not goal:
        print("milestone set: 需要 --goal(里程碑目标)", file=sys.stderr)
        return 2
    if not done:
        # The checkable-criteria gate (DD-037 §1): no machine-checkable done
        # standard → the watchdog-free design can't self-verify done. Refuse.
        print("milestone set: 至少要一条可机检的 done 标准(--done),"
              "否则 CC 无法自证完成 —— v1 只收交付型任务。", file=sys.stderr)
        return 2

    wt = _resolve_worktree(args, created_file)
    if not wt:
        print(f"milestone set: 找不到 {args.sid} 的 worktree。"
              "DD-037 v1 只支持有独立 worktree 的卡(子卡);"
              "主卡无隔离 worktree,记忆会泄给同目录其他会话,本版不支持。",
              file=sys.stderr)
        return 3

    m = {
        "sid": args.sid,
        "goal": goal,
        "done_criteria": done,
        "out_of_scope": out,
        "set_at": _iso(),
        "state": "running",
        "worktree": wt,
    }
    save_milestone(store_path(cache_dir, args.sid), m)
    path = write_mandate(wt, m)
    print(f"✓ 里程碑已设 · {args.sid}")
    print(f"  目标:{goal}")
    print(f"  done 标准:{len(done)} 条 · 范围外:{len(out)} 条")
    print(f"  常驻授权已写入:{path}")
    print("  CC 在这张卡里会读到它、朝里程碑长跑;reached/clear 时自动撤掉。")
    return 0


def cmd_show(args, cache_dir, created_file) -> int:
    m = load_milestone(store_path(cache_dir, args.sid))
    if not m:
        print(f"(没有里程碑:{args.sid})")
        return 1
    print(json.dumps(m, ensure_ascii=False, indent=2))
    return 0


def _end(args, cache_dir, created_file, state) -> int:
    p = store_path(cache_dir, args.sid)
    m = load_milestone(p)
    if m:
        m["state"] = state
        m["ended_at"] = _iso()
        save_milestone(p, m)
    wt = _resolve_worktree(args, created_file) or (m or {}).get("worktree")
    cleared = clear_mandate(wt) if wt and os.path.isdir(wt) else False
    verb = "达成" if state == "reached" else "撤销"
    print(f"✓ 里程碑{verb} · {args.sid}" + ("" if cleared else "(无常驻授权块可清)"))
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    repo = _repo_root()
    cache_dir = os.environ.get("STRAY_CACHE_DIR") or os.path.join(repo, "cache")
    created_file = os.path.join(cache_dir, "created-cards.json")

    ap = argparse.ArgumentParser(prog="stray milestone")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("set", help="设一个里程碑并写入常驻自主授权")
    sp.add_argument("sid")
    sp.add_argument("--goal")
    sp.add_argument("--done", action="append", help="可机检的 done 标准(可重复)")
    sp.add_argument("--out", action="append", help="范围外清单(可重复)")
    sp.add_argument("--json", help="从文件或 - (stdin) 读 {goal,done_criteria,out_of_scope}")
    sp.add_argument("--worktree", help="显式 worktree 路径(默认从 created-cards 解析)")

    for name in ("show",):
        s = sub.add_parser(name)
        s.add_argument("sid")
    for name in ("reached", "clear"):
        s = sub.add_parser(name)
        s.add_argument("sid")
        s.add_argument("--worktree")

    args = ap.parse_args(argv)
    if args.cmd == "set":
        return cmd_set(args, cache_dir, created_file)
    if args.cmd == "show":
        return cmd_show(args, cache_dir, created_file)
    if args.cmd == "reached":
        return _end(args, cache_dir, created_file, "reached")
    if args.cmd == "clear":
        return _end(args, cache_dir, created_file, "abandoned")
    ap.error("unknown command")
    return 2


if __name__ == "__main__":
    sys.exit(main())
