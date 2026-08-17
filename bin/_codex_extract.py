"""DD-045 Phase 2: codex rollout → SessionSummary fields.

extract.py understands claude's jsonl (message blocks, Write/Edit tool_use).
codex's rollout is a different shape entirely (verified against 31 real rollouts
in ~/.codex/sessions):

  {"type":"session_meta",  "payload":{"id","cwd","timestamp","git",...}}
  {"type":"event_msg",     "payload":{"type":"user_message",  "message": "..."}}
  {"type":"event_msg",     "payload":{"type":"agent_message", "message": "..."}}
  {"type":"response_item", "payload":{"type":"function_call","name":"shell_command",
                                      "arguments":"{\"command\":\"ls\",...}"}}
  {"type":"response_item", "payload":{"type":"custom_tool_call","name":"apply_patch",
                                      "input":"*** Begin Patch\n*** Add File: p\n+..."}}

So:
  * user/assistant text comes from event_msg.{user_message,agent_message}.message
    — cleaner than claude's block tree (no tool-result pseudo-messages to filter).
  * edited_files comes from apply_patch's `input` patch text (custom_tool_call,
    NOT function_call; the text is in `input`, not `arguments`). Path grammar is
    codex's own: `*** Add File: ` / `*** Update File: ` / `*** Delete File: ` /
    `*** Move to: ` (apply-patch/src/parser.rs:37-45).
  * task_events / recap still have no codex analog → empty.
  * successful image generation emits ``event_msg.image_generation_end`` with
    a durable ``saved_path``; that is Codex's structured ``sent_files`` source.

Pure: takes a path, returns a plain dict of SessionSummary fields. extract.py
wraps it into a SessionSummary (avoids a circular import).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import _resources

# codex's apply_patch path markers (apply-patch/src/parser.rs:37-45).
_PATCH_FILE_MARKERS = (
    "*** Add File: ",
    "*** Update File: ",
    "*** Delete File: ",
    "*** Move to: ",       # rename target of a preceding Update File
)

# Long-lived Stray cards routinely span more than twenty touched files.  This
# list also feeds the curated resource rail, so a tiny cap silently forgets a
# newly-created document once the card has accumulated enough source edits.
# The reader still displays at most MAX_CURATED_FILES and filters for material
# paths; this larger metadata window is memory, not mechanical UI collection.
_EDITED_FILES_LIMIT = 200
_MENTIONED_FILES_LIMIT = 100
_RECENT_PROMPTS = 5
_ASSISTANT_SUMMARY_MAX = 1500
_SENT_FILES_LIMIT = 30
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".avif"}

# Local resources are resolved and permission-checked later by ``_reader``.
# Here we only retain path-shaped strings that the human or agent explicitly
# named in conversational messages.  In particular, a second Codex run may
# inspect an already-existing document without applying a patch; treating the
# final answer's file list as card memory keeps that document visible instead
# of collapsing everything into a single Git diff row.
_FILE_PATH = re.compile(
    r"(?<![\w.-])((?:~?/|\.{1,2}/)?(?:[\w.@+()-]+/)*"
    r"[\w.@+()-]+\.(?:md|markdown|html?|txt|log|csv|tsv|json|ya?ml|toml|xml|"
    r"pdf|png|jpe?g|gif|webp|svg|py|js|jsx|ts|tsx|java|kt|rs|go|sh|zsh|bash))"
    r"(?=$|[\s`'\"，。；：、)\]}])", re.I,
)


def edited_files_from_patch(patch_text: str) -> list[str]:
    """Every file path named by an apply_patch body, in order, de-duplicated."""
    out: list[str] = []
    for line in (patch_text or "").splitlines():
        for marker in _PATCH_FILE_MARKERS:
            if line.startswith(marker):
                path = line[len(marker):].strip()
                if path and path not in out:
                    out.append(path)
                break
    return out


def edited_files_from_exec(exec_input: str) -> list[str]:
    """Extract apply_patch paths embedded in the current JS ``exec`` tool.

    Codex now commonly calls ``tools.apply_patch(patch)`` from JavaScript.  The
    custom-tool input therefore contains a quoted string whose newlines are
    represented as ``\\n`` instead of a direct apply_patch body.
    """
    out: list[str] = []
    marker = re.compile(
        r"\*\*\* (?:Add|Update|Delete) File: (.*?)(?=\\n|\r?\n|['\"]|$)"
        r"|\*\*\* Move to: (.*?)(?=\\n|\r?\n|['\"]|$)"
    )
    for match in marker.finditer(exec_input or ""):
        path = (match.group(1) or match.group(2) or "").strip()
        if path and path not in out:
            out.append(path)
    return out


def _remember_edited(edited: list[str], path: str) -> None:
    """Keep unique paths ordered by their most recent edit."""
    if path in edited:
        edited.remove(path)
    edited.append(path)


def _sent_file_from_image_event(payload: dict, timestamp: str | None) -> dict | None:
    """Map a successful Codex image-generation event to ``sent_files``.

    ``saved_path`` is emitted by Codex itself, so it is a stronger signal than
    scraping an assistant message for path-shaped text.  The file may later be
    removed by Codex or macOS; ``/api/sent-files`` already filters missing files
    at read time, matching the existing Claude ``SendUserFile`` contract.
    """
    if payload.get("status") != "completed":
        return None
    saved_path = payload.get("saved_path")
    if not isinstance(saved_path, str) or not saved_path.strip():
        return None
    saved_path = saved_path.strip()
    if Path(saved_path).suffix.lower() not in _IMAGE_SUFFIXES:
        return None
    caption = " ".join(str(payload.get("revised_prompt") or "").split())[:280]
    return {
        "paths": [saved_path],
        "caption": caption,
        "status": "normal",
        "at": timestamp,
    }


def mentioned_files_from_text(text: str) -> list[str]:
    """File paths explicitly named in user/assistant prose, in stable order."""
    out: list[str] = []
    for match in _FILE_PATH.finditer(text or ""):
        path = match.group(1)
        if path and path not in out:
            out.append(path)
    return out


def _sid_from_filename(path: Path) -> str:
    """rollout-<ISO with dashes>-<uuidv7>.jsonl → the uuid (last 5 dash-groups).
    Fallback only; session_meta.id is authoritative when present."""
    parts = path.stem.split("-")
    return "-".join(parts[-5:]) if len(parts) >= 5 else path.stem


def _message_text(content) -> str:
    """Return visible text from a Codex message's content blocks.

    Current rollouts use ``Text`` inside ``item_completed`` while persisted
    response messages use ``input_text``/``output_text``.  Keep this helper
    deliberately limited to message blocks; tool output is not conversation.
    """
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if str(block.get("type") or "").lower() not in {
                "text", "input_text", "output_text"}:
            continue
        text = (block.get("text") or "").strip()
        if text:
            parts.append(text)
    return "\n".join(parts).strip()


def _visible_message(row: dict, record_index: int) \
        -> tuple[str, str, str, str, int] | None:
    """Return one normalized visible event_msg message candidate."""
    if row.get("type") != "event_msg":
        return None
    payload = row.get("payload") or {}
    payload_type = payload.get("type")
    role = {"user_message": "user", "agent_message": "assistant"}.get(
        payload_type)
    source = "legacy"
    text = (payload.get("message") or "").strip() if role else ""
    if payload_type == "item_completed":
        item = payload.get("item") or {}
        role = {"UserMessage": "user", "AgentMessage": "assistant"}.get(
            item.get("type"))
        source = "item"
        text = _message_text(item.get("content")) if role else ""
    if not role or not text:
        return None
    return role, str(row.get("timestamp") or ""), text, source, record_index


def _transition_duplicate(
    candidate: tuple[str, str, str, str, int],
    previous: tuple[str, str, str, str, int] | None,
) -> bool:
    return bool(
        previous
        and previous[0] == candidate[0] and previous[2] == candidate[2]
        and previous[3] != candidate[3]
        and candidate[4] - previous[4] <= 3
    )


def turns_from_rollout(path) -> list[tuple[str, str, str]]:
    """Ordered visible turns from old and current Codex rollout schemas.

    Older Codex versions emitted ``event_msg.user_message/agent_message``.
    Current versions emit ``event_msg.item_completed`` whose item is a
    ``UserMessage`` or ``AgentMessage``.  ``response_item.message(role=user)``
    is intentionally not a fallback: Codex also persists injected AGENTS and
    environment context with that shape, so treating it as human input gives
    cards bogus titles and progress.

    A short-lived transition build may emit both event shapes.  De-duplicate
    adjacent cross-channel copies while preserving a legitimately repeated
    prompt later in the conversation.
    """
    turns: list[tuple[str, str, str]] = []
    previous = None
    for record_index, line in enumerate(Path(path).open(errors="ignore")):
        line = line.strip()
        if not line:
            continue
        try:
            o = json.loads(line)
        except json.JSONDecodeError:
            continue
        candidate = _visible_message(o, record_index)
        if candidate:
            if not _transition_duplicate(candidate, previous):
                turns.append(candidate[:3])
            previous = candidate
    return turns


def new_rollout_accumulator() -> dict:
    """Serializable, bounded state for one append-only Codex rollout.

    The old extractor re-read the complete rollout after every turn. Long-lived
    Cards can have multi-gigabyte rollouts, so a hook marker accidentally made
    transcript history part of synchronous workstation load. This accumulator
    keeps only the fields needed by SessionSummary plus the one previous visible
    event needed to de-duplicate Codex's legacy/current transition records.
    """
    return {
        "session_id": None,
        "cwd": None,
        "started_at": None,
        "last_activity_at": None,
        "message_count": 0,
        "user_message_count": 0,
        "first_user_prompt": None,
        "recent_user_prompts": [],
        "last_assistant_summary": None,
        "tools_used": [],
        "edited_files": [],
        "mentioned_files": [],
        "sent_files": [],
        "artifacts": [],
        "previous_visible": None,
        "record_index": 0,
    }


def seed_rollout_accumulator(path, fields: dict, tail_bytes: int = 262144) -> dict:
    """Upgrade a v3 SessionSummary without re-reading the rollout from byte 0.

    v3 already persisted every public summary field. Only the cross-append
    transition de-duplication boundary is missing, so recover that from a
    bounded tail. Relative record indexes are sufficient because the rule only
    asks whether two visible records are within three JSONL positions.
    """
    acc = new_rollout_accumulator()
    for key in (
        "session_id", "cwd", "started_at", "last_activity_at",
        "message_count", "user_message_count", "first_user_prompt",
        "recent_user_prompts", "last_assistant_summary", "tools_used",
        "edited_files", "mentioned_files", "sent_files", "artifacts",
    ):
        value = fields.get(key)
        if value is not None:
            acc[key] = value

    path = Path(path)
    try:
        size = path.stat().st_size
        start = max(0, size - max(4096, int(tail_bytes)))
        with path.open("rb") as stream:
            stream.seek(start)
            if start:
                stream.readline()  # discard a partial first record
            index = 0
            previous = None
            for raw in stream:
                text = raw.decode("utf-8", errors="replace").strip()
                if text:
                    try:
                        visible = _visible_message(json.loads(text), index)
                    except json.JSONDecodeError:
                        visible = None
                    if visible:
                        previous = list(visible)
                index += 1
            acc["record_index"] = index
            acc["previous_visible"] = previous
    except OSError:
        pass
    return acc


def _remember_first(items: list, value, limit: int) -> None:
    if value and value not in items:
        items.append(value)
        if len(items) > limit:
            del items[:-limit]


def _merge_artifacts(items: list[dict], additions: list[dict]) -> None:
    positions = {item.get("identity"): i for i, item in enumerate(items)
                 if item.get("identity")}
    for item in additions:
        identity = item.get("identity")
        if identity and identity in positions:
            items[positions[identity]] = item
        else:
            positions[identity] = len(items)
            items.append(item)


def apply_rollout_record(acc: dict, row: dict, record_index: int) -> None:
    """Fold one rollout record into the bounded persisted accumulator."""
    t = row.get("type")
    payload = row.get("payload") or {}
    timestamp = row.get("timestamp")
    if timestamp:
        acc["last_activity_at"] = timestamp

    visible = _visible_message(row, record_index)
    if visible:
        previous = acc.get("previous_visible")
        if not _transition_duplicate(visible, previous):
            role, _, message, _, _ = visible
            acc["message_count"] = int(acc.get("message_count") or 0) + 1
            for mentioned in mentioned_files_from_text(message):
                _remember_first(acc["mentioned_files"], mentioned,
                                _MENTIONED_FILES_LIMIT)
            if role == "user":
                acc["user_message_count"] = int(
                    acc.get("user_message_count") or 0) + 1
                if not acc.get("first_user_prompt"):
                    acc["first_user_prompt"] = message
                acc["recent_user_prompts"].append(message)
                if len(acc["recent_user_prompts"]) > _RECENT_PROMPTS:
                    del acc["recent_user_prompts"][:-_RECENT_PROMPTS]
            else:
                acc["last_assistant_summary"] = message[:_ASSISTANT_SUMMARY_MAX]
                _merge_artifacts(
                    acc["artifacts"],
                    _resources.harvest_artifacts(message, timestamp or ""),
                )
        # The duplicate itself is the comparison point for the next row, which
        # exactly preserves the old whole-file transition behaviour.
        acc["previous_visible"] = list(visible)

    if t == "session_meta":
        acc["session_id"] = payload.get("id") or acc.get("session_id")
        acc["cwd"] = payload.get("cwd") or acc.get("cwd")
        acc["started_at"] = (payload.get("timestamp") or timestamp
                             or acc.get("started_at"))
    elif t == "event_msg" and payload.get("type") == "image_generation_end":
        sent = _sent_file_from_image_event(payload, timestamp)
        if sent:
            path_key = sent["paths"][0]
            acc["sent_files"] = [
                item for item in acc["sent_files"]
                if (item.get("paths") or [None])[0] != path_key
            ]
            acc["sent_files"].append(sent)
            if len(acc["sent_files"]) > _SENT_FILES_LIMIT:
                del acc["sent_files"][:-_SENT_FILES_LIMIT]
    elif t == "response_item":
        payload_type = payload.get("type")
        if payload_type in ("function_call", "custom_tool_call"):
            name = payload.get("name")
            if name and name not in acc["tools_used"]:
                acc["tools_used"].append(name)
            edited = []
            if payload_type == "custom_tool_call" and name == "apply_patch":
                edited = edited_files_from_patch(payload.get("input") or "")
            elif payload_type == "custom_tool_call" and name == "exec":
                edited = edited_files_from_exec(payload.get("input") or "")
            for file_path in edited:
                _remember_edited(acc["edited_files"], file_path)
            if len(acc["edited_files"]) > _EDITED_FILES_LIMIT:
                del acc["edited_files"][:-_EDITED_FILES_LIMIT]


def read_rollout_increment(path, accumulator=None, offset: int = 0):
    """Read only bytes appended after ``offset``.

    Returns ``(fields, accumulator, next_offset, applied_records)``. A malformed
    unterminated tail is left unread so a later append can complete it.
    """
    path = Path(path)
    acc = accumulator or new_rollout_accumulator()
    applied = 0
    next_offset = max(0, int(offset or 0))
    with path.open("rb") as stream:
        stream.seek(next_offset)
        while True:
            line_start = stream.tell()
            raw = stream.readline()
            if not raw:
                break
            record_index = int(acc.get("record_index") or 0)
            acc["record_index"] = record_index + 1
            text = raw.decode("utf-8", errors="replace").strip()
            if not text:
                next_offset = stream.tell()
                continue
            try:
                row = json.loads(text)
            except json.JSONDecodeError:
                if not raw.endswith(b"\n"):
                    acc["record_index"] = record_index
                    next_offset = line_start
                    break
                next_offset = stream.tell()
                continue
            apply_rollout_record(acc, row, record_index)
            applied += 1
            next_offset = stream.tell()
    return rollout_fields(path, acc), acc, next_offset, applied


def rollout_fields(path, acc: dict) -> dict:
    path = Path(path)
    return {
        "session_id": acc.get("session_id") or _sid_from_filename(path),
        "agent": "codex",
        "cwd": acc.get("cwd"),
        "source_file": str(path),
        "started_at": acc.get("started_at"),
        "last_activity_at": acc.get("last_activity_at"),
        "message_count": acc.get("message_count", 0),
        "user_message_count": acc.get("user_message_count", 0),
        "first_user_prompt": acc.get("first_user_prompt"),
        "recent_user_prompts": acc.get("recent_user_prompts", []),
        "last_assistant_summary": acc.get("last_assistant_summary"),
        "tools_used": acc.get("tools_used", []),
        "edited_files": acc.get("edited_files", [])[-_EDITED_FILES_LIMIT:],
        "mentioned_files": acc.get("mentioned_files", [])[-_MENTIONED_FILES_LIMIT:],
        # Codex still has no analog for these Claude-specific signals:
        "recap": None,
        "task_events": [],
        "sent_files": acc.get("sent_files", [])[-_SENT_FILES_LIMIT:],
        # Only real assistant messages, never raw tool/source output. Scanning
        # the whole rollout would collect example URLs from files inspected by
        # `rg`/`sed` and pollute the card with fake resources.
        "artifacts": acc.get("artifacts", []),
        "is_automation": False,
    }


def summarize_rollout(path) -> dict:
    """Parse a complete Codex rollout (compatibility/pure-test entry point)."""
    fields, _, _, _ = read_rollout_increment(path)
    return fields
