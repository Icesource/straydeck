"""Read human-visible assistant replies from one authoritative Conversation."""
from __future__ import annotations

import json
import re
import threading
from collections import OrderedDict
from pathlib import Path

from _codex_extract import _visible_message, _transition_duplicate


# Only recognize a top-level type after known scalar envelope fields. Unknown
# key orders fall back to JSON parsing; a nested tool's "type" is not evidence.
_CODEX_TYPE = re.compile(
    rb'^\s*\{\s*(?:(?:"timestamp"\s*:\s*"(?:[^"\\]|\\.)*"|'
    rb'"ordinal"\s*:\s*\d+)\s*,\s*)*"type"\s*:\s*"([^"\\]*)"')
_REPLY_CACHE = OrderedDict()
_CACHE_LOCK = threading.Lock()
_CACHE_ENTRIES = 8
_CACHE_TEXT_LIMIT = 2_000_000


def _records(path: Path, agent: str, last: int | None = None):
    """Skip non-message Codex records without allocating their large payloads."""
    with path.open("rb", buffering=1024 * 1024) as stream:
        index = 0
        while last is None or index <= last:
            chunk = stream.readline(65536)
            if not chunk:
                break
            kind = _CODEX_TYPE.match(chunk) if agent == "codex" else None
            skip = kind is not None and kind[1] != b"event_msg"
            chunks = [] if skip else [chunk]
            while not chunk.endswith(b"\n"):
                chunk = stream.readline(65536)
                if not chunk:
                    break
                if not skip:
                    chunks.append(chunk)
            if not skip:
                try:
                    row = json.loads(b"".join(chunks).decode("utf-8", "replace"))
                except (ValueError, TypeError):
                    pass
                else:
                    if isinstance(row, dict):
                        yield index, row
            index += 1


def _signature(path: Path):
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        str(block.get("text") or "") for block in content
        if isinstance(block, dict) and block.get("type") in
        ("text", "input_text", "output_text") and block.get("text")
    )


def _claude_message(row: dict, index: int):
    kind = row.get("type")
    if kind not in ("user", "assistant"):
        return None
    message = row.get("message") or {}
    if kind == "user" and isinstance(message.get("content"), list):
        # Tool results are represented as user records but are not prompts.
        if not any(isinstance(b, dict) and b.get("type") == "text"
                   for b in message["content"]):
            return None
    value = _text(message.get("content"))
    return (kind, value, index, row.get("uuid")) if value.strip() else None


def replies(path: str | Path, agent: str) -> list[dict]:
    """Group assistant text between actual user prompts; never include tools."""
    path = Path(path).resolve()
    key, signature = (str(path), agent), _signature(path)
    with _CACHE_LOCK:
        cached = _REPLY_CACHE.pop(key, None)
        if cached is not None and cached[0] == signature:
            _REPLY_CACHE[key] = cached
            return [row.copy() for row in cached[1]]
    rows = _read_replies(path, agent)
    # Cache only unchanged inputs, bounded by both conversations and text size.
    # Any append, replacement or truncation rebuilds from transcript authority.
    if (sum(len(r["text"]) + len(r["question"]) + 128 for r in rows)
            <= _CACHE_TEXT_LIMIT and _signature(path) == signature):
        with _CACHE_LOCK:
            _REPLY_CACHE[key] = (signature, rows)
            _REPLY_CACHE.move_to_end(key)
            while len(_REPLY_CACHE) > _CACHE_ENTRIES:
                _REPLY_CACHE.popitem(last=False)
    return [row.copy() for row in rows]


def _read_replies(path: Path, agent: str) -> list[dict]:
    out: list[dict] = []
    parts: list[str] = []
    first = -1
    question = ""
    seen_claude: set[str] = set()
    previous_codex = None

    def flush():
        nonlocal parts, first
        if parts:
            out.append({"source_index": first, "text": "\n\n".join(parts),
                        "question": question})
        parts, first = [], -1

    for index, row in _records(path, agent):
        if agent == "codex":
            candidate = _visible_message(row, index)
            if not candidate or _transition_duplicate(candidate, previous_codex):
                continue
            previous_codex = candidate
            role, _, value, _, _ = candidate
        else:
            candidate = _claude_message(row, index)
            if not candidate:
                continue
            role, value, _, uuid = candidate
            if uuid and uuid in seen_claude:
                continue
            if uuid:
                seen_claude.add(uuid)
        if role == "user":
            flush()
            question = value
        elif value:
            if first < 0:
                first = index
            parts.append(value)
    flush()
    return out


def question_preview(question: str) -> str:
    """Keep both ends of a long prompt so the reply remains recognizable."""
    compact = " ".join(question.split())
    if len(compact) <= 180:
        return compact
    return compact[:110].rstrip() + " … " + compact[-60:].lstrip()


def questions_at_sources(path: str | Path, agent: str,
                         source_indices: set[int]) -> dict[int, str]:
    """Recover questions for older marks without reading past their last reply."""
    if not source_indices:
        return {}
    found: dict[int, str] = {}
    question = ""
    previous_codex = None
    last = max(source_indices)
    for index, row in _records(Path(path), agent, last):
        if agent == "codex":
            candidate = _visible_message(row, index)
            if not candidate or _transition_duplicate(candidate, previous_codex):
                continue
            previous_codex = candidate
            role, _, value, _, _ = candidate
        else:
            candidate = _claude_message(row, index)
            if not candidate:
                continue
            role, value, _, _ = candidate
        if role == "user":
            question = value
        elif index in source_indices:
            found[index] = question_preview(question)
    return found


def _normalized(text: str) -> str:
    return re.sub(r"\s+", "", text).casefold()


def candidates(rows: list[dict], selection: str, *, offset: int = 0,
               limit: int = 12) -> tuple[list[dict], bool, int]:
    """Page newest-first replies; selected text narrows the choices when possible."""
    needle = _normalized(selection)
    matches = ([row for row in rows if needle in _normalized(row["text"])]
               if len(needle) >= 4 else [])
    choices = matches if matches else rows
    page = choices[::-1][offset:offset + limit]
    return page, bool(matches), len(choices)
