#!/usr/bin/env python3
"""
Incrementally extract session summaries from Claude Code jsonl logs.

Reads ~/.claude/projects/**/*.jsonl, tracks per-file (mtime, byte_offset) in
cache/state.json, and writes per-session summaries to cache/sessions/<id>.json.

Prefers the native `away_summary` recap when present; otherwise falls back to
the first user prompt as a lightweight stand-in (Level-1 AI summarization can
fill this later).
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

HOME = Path.home()
# STRAY_PROJECTS_DIR overrides the source dir (test isolation; matches serve.py).
PROJECTS_DIR = Path(os.environ.get("STRAY_PROJECTS_DIR") or (HOME / ".claude" / "projects"))

# DD-045 Phase 0: session enumeration + the subagents-namespace skip belong to
# the Agent seam so codex (date-sharded dirs) can own its own layout. Hard
# dependency — _agent is a sibling in bin/; a failed import means a broken deploy
# and should surface, not silently fall back to a duplicated glob.
from _agent import ClaudeAgent, CodexAgent
import _codex_extract

_TRANSCRIPT = ClaudeAgent(projects_dir=PROJECTS_DIR).transcript

# DD-045 Phase 2 + DD-057: Codex rollout ingestion is a persisted capability.
# New installs with the Codex CLI default it on so a Codex-only user's recent
# history can produce the first card. Existing explicit false remains an opt-out.
# The env var is still useful for one-off and isolated runs.
def _codex_ingest_enabled() -> bool:
    if (os.environ.get("STRAY_CODEX_INGEST") or "").lower() in ("1", "true", "yes"):
        return True
    try:
        cfg = json.loads((CACHE_DIR / "config.json").read_text())
        return bool(cfg.get("codex_ingest"))
    except Exception:
        return False


_CODEX_TRANSCRIPT = CodexAgent().transcript

REPO_ROOT = Path(__file__).resolve().parent.parent
# STRAY_CACHE_DIR: test / isolated-run / Docker override (same contract as
# classify.py and serve.py). Lets an isolated pipeline write to its own cache.
CACHE_DIR = Path(os.environ.get("STRAY_CACHE_DIR") or (REPO_ROOT / "cache"))
SESSIONS_DIR = CACHE_DIR / "sessions"
STATE_FILE = CACHE_DIR / "state.json"

# Bump when the derived Codex SessionSummary gains a field that must be
# backfilled even if an old rollout has not changed since the previous scan.
# Version 2 adds image_generation_end.saved_path → sent_files. Version 3 adds
# Codex 0.147 item_completed UserMessage/AgentMessage conversation turns.
_CODEX_SUMMARY_VERSION = 4
_CODEX_INCREMENTAL_SEED_VERSION = 3


@dataclass
class SessionSummary:
    session_id: str
    agent: str = "claude"  # which CLI produced this session (DD-045)
    cwd: str | None = None
    source_file: str = ""
    started_at: str | None = None
    last_activity_at: str | None = None
    message_count: int = 0
    user_message_count: int = 0
    first_user_prompt: str | None = None
    recap: str | None = None  # away_summary content (latest wins)
    tools_used: list[str] = field(default_factory=list)
    # --- progress signals (richer input for the classifier) ---
    recent_user_prompts: list[str] = field(default_factory=list)  # last 3 real prompts
    last_assistant_summary: str | None = None  # first paragraph of most recent text reply
    edited_files: list[str] = field(default_factory=list)  # unique Write/Edit targets
    mentioned_files: list[str] = field(default_factory=list)  # explicit local paths in conversation
    task_events: list[str] = field(default_factory=list)  # "created: …" / "completed: …"
    is_automation: bool = False  # set true for self-referential classify/agent runs
    # Files the agent handed the user via SendUserFile. The terminal CLI can't render
    # images inline, so the cockpit surfaces them instead. Each: {paths, caption,
    # status, at}. Paths feed the allowlist for serve.py's /api/artifact endpoint.
    sent_files: list[dict] = field(default_factory=list)
    # Resource URLs in Codex assistant messages reach the dock independently of
    # the asynchronous Layer-1 summary refresh.
    artifacts: list[dict] = field(default_factory=list)


def load_state() -> dict[str, dict[str, Any]]:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {}


def save_state(state: dict[str, dict[str, Any]]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    temporary = STATE_FILE.with_name(
        f".{STATE_FILE.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(state, indent=2, ensure_ascii=False))
        os.replace(temporary, STATE_FILE)
    finally:
        if temporary.exists():
            temporary.unlink()


def load_session(session_id: str) -> SessionSummary | None:
    path = SESSIONS_DIR / f"{session_id}.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    # Drop unknown keys so SessionSummary(**data) doesn't choke after a
    # schema change. New fields pick up their dataclass defaults.
    valid = {f.name for f in SessionSummary.__dataclass_fields__.values()}
    return SessionSummary(**{k: v for k, v in data.items() if k in valid})


def save_session(summary: SessionSummary) -> None:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    path = SESSIONS_DIR / f"{summary.session_id}.json"
    path.write_text(json.dumps(asdict(summary), indent=2, ensure_ascii=False))


def extract_text_from_message(msg: Any) -> str:
    """Claude Code message content can be a string or a list of blocks."""
    if isinstance(msg, str):
        return msg
    if isinstance(msg, dict):
        content = msg.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(block.get("text", ""))
            return "\n".join(parts)
    return ""


RECENT_PROMPT_LIMIT = 5
# Retain enough explicit file history for long-lived cards' curated resource
# rail.  The rail applies its own material filter and display bound.
EDITED_FILES_LIMIT = 200
TASK_EVENTS_LIMIT = 20
SENT_FILES_LIMIT = 30
PROMPT_TRIM = 400
# last_assistant_summary previously captured only the first paragraph,
# which often missed the actual content (when the assistant opened with
# "Good question, let me think..."). Now we keep up to this many chars
# from the full text. 1500 fits comfortably in the prompt while capturing
# meaningful technical reasoning.
SUMMARY_TRIM = 1500
# Self-referential detection: refresh.sh / summarize.py / classify.py each
# feed a prompt template to `claude -p`, which CC itself logs as a new
# session (new jsonl). Those self-invocations must be skipped so the tool
# doesn't summarize-its-own-summarize-prompt in an infinite loop. Match
# the leading sentence of every prompt template under prompts/.
#
# Marker miss = silent runaway cost: on 2026-05-14 the P14 cutover renamed
# both prompts but left the old marker, so 1642 self-recursive sessions
# accumulated overnight at $0.03 each (~$51 lost). Update this list any
# time a prompt template is added or its opening line is reworded.
AUTOMATION_PROMPT_MARKERS = (
    "You are analyzing a developer's Claude Code session history",   # legacy P13 classify
    "You are summarizing a single Claude Code session",              # Layer 1 summarize
    "You are doing cross-session classification",                    # Layer 2 classify
)


def _is_automation_prompt(text: str) -> bool:
    return any(text.lstrip().startswith(m) for m in AUTOMATION_PROMPT_MARKERS)


def _summarize_assistant(text: str, limit: int = SUMMARY_TRIM) -> str:
    """
    Return up to `limit` characters of the assistant's text. Tries to
    end on a sentence boundary so the cut isn't mid-word. Keeps full
    text when short. Strips empty leading lines.

    Previously this took just the first paragraph; that lost content
    when the reply opened with a stock preamble like "Good question, let
    me think about this." The classifier needs the actual reasoning.
    """
    text = text.strip()
    if not text:
        return ""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    # Prefer last paragraph break, then sentence terminator, then newline
    for sep in ("\n\n", "。", ". ", "\n"):
        idx = cut.rfind(sep)
        if idx > limit * 0.5:
            return cut[: idx + len(sep)].strip()
    return cut.strip()


def apply_record(summary: SessionSummary, rec: dict[str, Any]) -> None:
    t = rec.get("type")
    ts = rec.get("timestamp")
    if ts:
        if summary.started_at is None or ts < summary.started_at:
            summary.started_at = ts
        if summary.last_activity_at is None or ts > summary.last_activity_at:
            summary.last_activity_at = ts
    if summary.cwd is None:
        summary.cwd = rec.get("cwd")

    if t == "user":
        summary.message_count += 1
        msg = rec.get("message") or {}
        # Skip tool_result pseudo-user messages: real prompts have string or text blocks
        text = extract_text_from_message(msg).strip()
        if text and not rec.get("toolUseResult"):
            summary.user_message_count += 1
            if summary.first_user_prompt is None:
                summary.first_user_prompt = text[:PROMPT_TRIM]
                if _is_automation_prompt(text):
                    summary.is_automation = True
            summary.recent_user_prompts.append(text[:PROMPT_TRIM])
            if len(summary.recent_user_prompts) > RECENT_PROMPT_LIMIT:
                summary.recent_user_prompts = summary.recent_user_prompts[-RECENT_PROMPT_LIMIT:]
    elif t == "assistant":
        summary.message_count += 1
        msg = rec.get("message") or {}
        content = msg.get("content") if isinstance(msg, dict) else None
        if isinstance(content, list):
            text_parts = []
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "tool_use":
                    name = block.get("name")
                    if name and name not in summary.tools_used:
                        summary.tools_used.append(name)
                    inp = block.get("input") or {}
                    # Track files touched by Write/Edit for concrete "what got done" signal.
                    if name in ("Write", "Edit", "NotebookEdit"):
                        fp = inp.get("file_path") or inp.get("notebook_path")
                        if fp:
                            if fp in summary.edited_files:
                                summary.edited_files.remove(fp)
                            summary.edited_files.append(fp)
                            if len(summary.edited_files) > EDITED_FILES_LIMIT:
                                summary.edited_files = summary.edited_files[-EDITED_FILES_LIMIT:]
                    # Task tool usage is a direct progress log when the user relies on it.
                    elif name == "TaskCreate":
                        subj = (inp.get("subject") or "").strip()
                        if subj:
                            summary.task_events.append(f"created: {subj[:120]}")
                    elif name == "TaskUpdate":
                        status = (inp.get("status") or "").strip()
                        tid = inp.get("taskId")
                        if status and tid:
                            summary.task_events.append(f"{status}: #{tid}")
                    # SendUserFile: a file the agent handed the user (screenshot, report,
                    # diagram). Surfaced by the cockpit since the terminal can't show it.
                    elif name == "SendUserFile":
                        paths = [p for p in (inp.get("files") or []) if isinstance(p, str) and p.strip()]
                        if paths:
                            summary.sent_files.append({
                                "paths": paths,
                                "caption": (inp.get("caption") or "").strip()[:280],
                                "status": (inp.get("status") or "normal").strip(),
                                "at": ts,
                            })
                            if len(summary.sent_files) > SENT_FILES_LIMIT:
                                summary.sent_files = summary.sent_files[-SENT_FILES_LIMIT:]
                    if len(summary.task_events) > TASK_EVENTS_LIMIT:
                        summary.task_events = summary.task_events[-TASK_EVENTS_LIMIT:]
                elif btype == "text":
                    txt = block.get("text", "")
                    if txt:
                        text_parts.append(txt)
            if text_parts:
                combined = "\n\n".join(text_parts).strip()
                if combined:
                    summary.last_assistant_summary = _summarize_assistant(combined)
    elif t == "system":
        if rec.get("subtype") == "away_summary":
            content = rec.get("content")
            if isinstance(content, str) and content.strip():
                summary.recap = content.strip()


def process_file(path: Path, state: dict[str, dict[str, Any]]) -> int:
    """Read a single jsonl, return number of records applied."""
    key = str(path)
    stat = path.stat()
    prev = state.get(key, {})
    prev_mtime = prev.get("mtime", 0)
    prev_offset = prev.get("offset", 0)

    if stat.st_mtime == prev_mtime and stat.st_size == prev.get("size", 0):
        return 0

    # If file shrank (rotation/rewrite), restart from 0.
    start = prev_offset if stat.st_size >= prev_offset else 0

    session_id = path.stem
    summary = load_session(session_id) or SessionSummary(
        session_id=session_id, source_file=key
    )

    applied = 0
    with path.open("rb") as f:
        f.seek(start)
        for raw in f:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            apply_record(summary, rec)
            applied += 1

    if applied:
        save_session(summary)

    state[key] = {
        "mtime": stat.st_mtime,
        "size": stat.st_size,
        "offset": stat.st_size,
    }
    return applied


def _target_files(transcript, sids: list[str]) -> list[Path]:
    files = []
    seen = set()
    for sid in sids:
        path = transcript.find_session(sid)
        if path and str(path) not in seen:
            files.append(Path(path))
            seen.add(str(path))
    return files


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Extract Stray transcript projections")
    parser.add_argument("--sid", action="append", default=[],
                        help="extract only this session; may be repeated")
    args = parser.parse_args([] if argv is None else argv)
    target_sids = list(dict.fromkeys(args.sid))
    locks_dir = CACHE_DIR / ".locks"
    locks_dir.mkdir(parents=True, exist_ok=True)
    with (locks_dir / "extract.lock").open("a+") as lock:
        # Hook batches, first-sync and explicit all-dirty maintenance may arrive
        # concurrently. They share one append-offset table, so Layer 0 itself is
        # a single-writer boundary even though later Layer 1 work is per SID.
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            return _extract_targets(target_sids)
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _extract_targets(target_sids: list[str]) -> int:
    from _control_plane import managed_session_card_map
    enrolled = managed_session_card_map(CACHE_DIR)
    target_sids = ([sid for sid in target_sids if sid in enrolled]
                   if target_sids else list(enrolled))
    if not target_sids:
        print("scanned 0 files: no enrolled Card conversations")
        return 0
    state = load_state()
    # Real Claude Code sessions live under cwd-encoded project dirs (the abs path
    # with '/'→'-', so they start with '-'). Claude Code's teammate / subagent
    # transcripts live in a special `subagents/` namespace (and aren't standalone
    # human sessions) — the Transcript seam excludes the `subagents/` namespace
    # so agent-teams mode never leaks junk cards into the cockpit. (We card only
    # independent, human-drivable sessions.)
    # Claude and Codex are independent history sources. A Codex-only user often
    # has no ~/.claude/projects at all; that is an empty Claude source, not a
    # fatal extraction error that may prevent the Codex scan below.
    if target_sids:
        files = _target_files(_TRANSCRIPT, target_sids)
    else:
        files = _TRANSCRIPT.iter_sessions() if PROJECTS_DIR.exists() else []
    total_applied = 0
    touched_files = 0

    for f in files:
        applied = process_file(f, state)
        if applied:
            touched_files += 1
            total_applied += applied

    # DD-045 Phase 2: also ingest codex rollouts (opt-in). Codex sids never
    # collide with claude's, so summaries land in distinct cache/sessions files.
    codex_files: list = []
    if target_sids:
        codex_files = (_target_files(_CODEX_TRANSCRIPT, target_sids)
                       if target_sids else _CODEX_TRANSCRIPT.iter_sessions())
        for f in codex_files:
            if process_codex_file(f, state):
                touched_files += 1
                total_applied += 1

    save_state(state)
    print(
        f"scanned {len(files) + len(codex_files)} files, updated {touched_files}, "
        f"applied {total_applied} new records"
    )
    return 0


def process_codex_file(path: Path, state: dict[str, dict[str, Any]]) -> bool:
    """Incrementally project one append-only Codex rollout."""
    key = str(path)
    try:
        stat = path.stat()
    except OSError:
        return False
    prev = state.get(key, {})
    if (stat.st_mtime == prev.get("mtime", 0)
            and stat.st_size == prev.get("size", 0)
            and prev.get("summary_version") == _CODEX_SUMMARY_VERSION
            and isinstance(prev.get("codex_accumulator"), dict)):
        return False
    can_resume = (
        prev.get("summary_version") == _CODEX_SUMMARY_VERSION
        and isinstance(prev.get("codex_accumulator"), dict)
        and 0 <= int(prev.get("offset", 0)) <= stat.st_size
    )
    seeded = False
    accumulator = prev.get("codex_accumulator") if can_resume else None
    offset = int(prev.get("offset", 0)) if can_resume else 0
    if (not can_resume
            and prev.get("summary_version") == _CODEX_INCREMENTAL_SEED_VERSION
            and 0 <= int(prev.get("offset", 0)) <= stat.st_size):
        existing = load_session(_codex_extract._sid_from_filename(path))
        if existing and existing.source_file == key:
            accumulator = _codex_extract.seed_rollout_accumulator(
                path, asdict(existing))
            offset = int(prev.get("offset", 0))
            can_resume = True
            seeded = True
    try:
        fields, accumulator, next_offset, applied = (
            _codex_extract.read_rollout_increment(path, accumulator, offset)
        )
    except Exception:
        return False
    if not fields.get("session_id"):
        return False
    valid = {f.name for f in SessionSummary.__dataclass_fields__.values()}
    summary = SessionSummary(**{k: v for k, v in fields.items() if k in valid})
    if applied or not can_resume:
        save_session(summary)
    state[key] = {
        "mtime": stat.st_mtime,
        "size": stat.st_size,
        "offset": next_offset,
        "summary_version": _CODEX_SUMMARY_VERSION,
        "codex_accumulator": accumulator,
    }
    # Seeding only upgrades extraction state. It does not dirty the public
    # Session projection or trigger a redundant AI summary when no bytes were
    # appended after the old offset.
    return bool(applied or (not can_resume and not seeded))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
