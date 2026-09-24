"""Read human-visible assistant replies from one authoritative Conversation."""
from __future__ import annotations

import json
import re
from pathlib import Path

from _codex_extract import _visible_message, _transition_duplicate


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

    with Path(path).open(encoding="utf-8", errors="replace") as stream:
        for index, line in enumerate(stream):
            try:
                row = json.loads(line)
            except (ValueError, TypeError):
                continue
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
    with Path(path).open(encoding="utf-8", errors="replace") as stream:
        for index, line in enumerate(stream):
            if index > last:
                break
            try:
                row = json.loads(line)
            except (ValueError, TypeError):
                continue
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
