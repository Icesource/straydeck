"""Validate a browser xterm color snapshot against one transcript-backed reply."""
from __future__ import annotations

import json
import re

_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def _letters(value: str) -> str:
    # TUI Markdown omits syntax punctuation and may wrap at different columns.
    return "".join(c.casefold() for c in value if c.isalnum())


def verified_snapshot(reply_text: str, candidate: object) -> str | None:
    """Keep only rows that occur in the authoritative reply, in source order.

    A partial viewport or an unrelated terminal screen is never labelled an
    exact rendering. Invalid client style data is ignored, not interpreted as
    HTML or accepted as reply content.
    """
    if not isinstance(candidate, dict) or candidate.get("source") != "xterm-buffer":
        return None
    rows = candidate.get("rows")
    if not isinstance(rows, list) or len(rows) > 1800:
        return None
    source = _letters(reply_text)
    if len(source) < 8 or len(source) > 200000:
        return None
    found: list[tuple[int, int, list]] = []
    for row in rows:
        if not isinstance(row, list) or len(row) > 256:
            return None
        chars = []
        for run in row:
            if (not isinstance(run, list) or len(run) != 6
                    or not isinstance(run[0], str) or len(run[0]) > 500
                    or any(ord(char) < 32 or ord(char) == 127 for char in run[0])
                    or not all(isinstance(x, str) and _COLOR.fullmatch(x)
                               for x in run[1:3])
                    or not all(type(x) is bool for x in run[3:])):
                return None
            chars.append(run[0])
        value = _letters("".join(chars))
        if len(value) < 4:
            continue
        index = source.find(value)
        if index >= 0:
            found.append((index, index + len(value), row))
    if not found:
        return None
    # Streaming TUIs redraw growing prefixes. Prefer the final, longest line
    # at one source position; never display overlapping transient fragments.
    found.sort(key=lambda entry: (entry[0], -entry[1]))
    selected = []
    covered = end = 0
    for start, stop, row in found:
        if start < end:
            continue
        covered += stop - start
        end = stop
        selected.append(row)
    if covered / len(source) < .85:
        return None
    encoded = json.dumps({"rows": selected}, ensure_ascii=False, separators=(",", ":"))
    return encoded if len(encoded.encode("utf-8")) <= 512_000 else None
