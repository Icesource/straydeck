#!/usr/bin/env python3
"""DD-045: install stray's codex lifecycle hooks into $CODEX_HOME/hooks.json.

codex has its own hook system (source enum HookEventName, protocol.rs:1483) that
stray uses for live status, sid binding, context injection, and Stop extraction.
This installs the five
events stray needs (SessionStart / UserPromptSubmit / Stop / PermissionRequest /
SessionEnd),
appending to whatever hooks the user already has (superset / r2c / audit) WITHOUT
clobbering them, and idempotently (re-running never stacks duplicates).

Usage:  python3 install-codex-hooks.py [REPO_ROOT] [--uninstall]

Standalone + importing the merge from _agent so the logic has one home. Codex
also has a hook-trust gate (0.143+): stray's hook must be trusted once, either
interactively in codex or via `--dangerously-bypass-hook-trust` for automation.
This script only writes the config; trust is the user's one-time action.
"""
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") \
    else Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "bin"))

from _agent import codex_hook_install_plan, merge_codex_hooks  # noqa: E402

CODEX_HOME = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
HOOKS_JSON = CODEX_HOME / "hooks.json"
STRAY_MARKERS = ("bin/codex-hook.py", "bin/live-state.py")


def _strip_stray(doc: dict) -> dict:
    """Remove stray's own hook groups (for uninstall) — leave everything else."""
    out = json.loads(json.dumps(doc or {}))
    for event, groups in list(out.get("hooks", {}).items()):
        kept = [g for g in groups
                if not any(any(marker in (h.get("command") or "")
                               for marker in STRAY_MARKERS)
                           for h in (g.get("hooks") or []))]
        if kept:
            out["hooks"][event] = kept
        else:
            del out["hooks"][event]
    return out


def main() -> int:
    uninstall = "--uninstall" in sys.argv
    try:
        existing = json.loads(HOOKS_JSON.read_text()) if HOOKS_JSON.exists() else {}
        if not isinstance(existing, dict):
            existing = {}
    except Exception:
        existing = {}

    if uninstall:
        new_doc = _strip_stray(existing)
        action = "removed stray codex hooks"
    else:
        plan = codex_hook_install_plan(str(REPO_ROOT))
        new_doc = merge_codex_hooks(existing, plan)
        action = "installed stray codex hooks (append, idempotent)"

    CODEX_HOME.mkdir(parents=True, exist_ok=True)
    tmp = str(HOOKS_JSON) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(new_doc, f, ensure_ascii=False, indent=2)
    os.replace(tmp, HOOKS_JSON)

    # codex needs `[features] hooks = true` in config.toml to run hooks at all.
    cfg = CODEX_HOME / "config.toml"
    try:
        txt = cfg.read_text() if cfg.exists() else ""
    except Exception:
        txt = ""
    if not uninstall and "hooks = true" not in txt:
        block = "\n[features]\nhooks = true\n" if "[features]" not in txt else ""
        if "[features]" in txt and "hooks" not in txt.split("[features]", 1)[1][:200]:
            txt = txt.replace("[features]", "[features]\nhooks = true", 1)
            block = ""
        if block or txt:
            try:
                cfg.write_text((txt + block) if block else txt)
            except Exception:
                pass

    print(f"[codex-hooks] {action} -> {HOOKS_JSON}")
    if not uninstall:
        print("[codex-hooks] NOTE: codex 0.143+ gates hooks behind a one-time "
              "trust prompt. On next `codex` start, choose 'Trust all and continue' "
              "(or the stray-installed hook won't run).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
