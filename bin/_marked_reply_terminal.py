"""Validate a browser xterm color snapshot against one transcript-backed reply."""
from __future__ import annotations

import json
import re

_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def _letters(value: str) -> str:
    # TUI Markdown omits syntax punctuation and may wrap at different columns.
    return "".join(c.casefold() for c in value if c.isalnum())


def verified_snapshot(reply_text: str, candidate: object) -> str | None:
    if isinstance(candidate, dict) and candidate.get("version") == 2:
        return _physical_snapshot(reply_text, candidate)
    return _legacy_snapshot(reply_text, candidate)


def _physical_snapshot(reply_text: str, candidate: dict) -> str | None:
    """Crop one complete reply from one buffer without reconstructing its rows.

    Blank cells, table rules, repeated text and paragraph gaps are presentation
    data. Only the outer reply boundary is matched against the transcript.
    """
    if candidate.get("source") != "xterm-buffer":
        return None
    terminal = candidate.get("terminal")
    if not isinstance(terminal, dict):
        return None
    cols = terminal.get("cols")
    if type(cols) is not int or not 2 <= cols <= 500:
        return None
    options = {"cols": cols}
    version = terminal.get("unicodeVersion")
    if version is not None:
        if not isinstance(version, str) or not re.fullmatch(r"[\w.-]{1,32}", version):
            return None
        options["unicodeVersion"] = version
    smoothing = terminal.get("fontSmoothing")
    if smoothing is not None:
        if smoothing not in ("auto", "antialiased", "subpixel-antialiased"):
            return None
        options["fontSmoothing"] = smoothing
    bounds = {"fontSize": (6, 40), "lineHeight": (1, 3),
              "letterSpacing": (-5, 20), "minimumContrastRatio": (1, 21)}
    for key, (low, high) in bounds.items():
        value = terminal.get(key)
        if value is not None:
            if type(value) not in (int, float) or not low <= value <= high:
                return None
            options[key] = value
    for key in ("fontWeight", "fontWeightBold"):
        value = terminal.get(key)
        if value is not None:
            if value not in ("normal", "bold") and not (
                    type(value) is int and 100 <= value <= 900):
                return None
            options[key] = value
    family = terminal.get("fontFamily")
    if family is not None:
        if not isinstance(family, str) or len(family) > 300 or any(ord(c) < 32 for c in family):
            return None
        options["fontFamily"] = family
    bright = terminal.get("drawBoldTextInBrightColors")
    if bright is not None:
        if type(bright) is not bool:
            return None
        options["drawBoldTextInBrightColors"] = bright
    theme = terminal.get("theme")
    colors = ("foreground", "background", "black", "red", "green", "yellow",
              "blue", "magenta", "cyan", "white", "brightBlack", "brightRed",
              "brightGreen", "brightYellow", "brightBlue", "brightMagenta",
              "brightCyan", "brightWhite")
    if not isinstance(theme, dict) or not all(k in theme for k in ("foreground", "background")):
        return None
    options["theme"] = {}
    for key in colors:
        if key in theme:
            if not isinstance(theme[key], str) or not _COLOR.fullmatch(theme[key]):
                return None
            options["theme"][key] = theme[key]
    rows = candidate.get("rows")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 1800:
        return None
    text_rows = []
    total_chars = 0
    for row in rows:
        if not isinstance(row, list) or len(row) > cols:
            return None
        chars = []
        for run in row:
            if (not isinstance(run, list) or len(run) != 10
                    or not isinstance(run[0], str) or len(run[0]) > 1500
                    or any(ord(c) < 32 or ord(c) == 127 for c in run[0])
                    or not all(isinstance(c, str) and _COLOR.fullmatch(c) for c in run[1:3])
                    or not all(type(flag) is bool for flag in run[3:])):
                return None
            chars.append(run[0])
        value = "".join(chars)
        total_chars += len(value)
        if len(value) > cols * 3 or total_chars > 540000:
            return None
        text_rows.append(_letters(value))
    # A displayed Markdown link contains its label, not its destination.
    source = _letters(re.sub(r"!?\[([^\]\n]+)\]\([^\s)]+\)", r"\1", reply_text))
    if not 8 <= len(source) <= 200000:
        return None
    # Prefer the latest complete rendering, never stitch earlier streaming
    # prefixes or different table layouts together. A partial screen falls back.
    text = "".join(text_rows)
    start = text.rfind(source)
    if start < 0:
        return None
    stop = start + len(source)
    offset = 0
    first = last = None
    for index, value in enumerate(text_rows):
        end = offset + len(value)
        if value and offset == start:
            first = index
        if value and end == stop:
            last = index
            break
        offset = end
    if first is None or last is None:
        return None
    def table_rule(index: int) -> bool:
        value = "".join(run[0] for run in rows[index]).strip()
        return bool(value and re.fullmatch(r"[\s|+\-─━│┃┌┐└┘├┤┬┴┼╭╮╰╯┏┓┗┛┣┫┳┻╋═║╔╗╚╝╠╣╦╩╬]+", value))
    while first > 0 and table_rule(first - 1):
        first -= 1
    while last + 1 < len(rows) and table_rule(last + 1):
        last += 1
    selected = rows[first:last + 1]
    encoded = json.dumps({"version": 2, "terminal": options, "rows": selected},
                         ensure_ascii=False, separators=(",", ":"))
    return encoded if len(encoded.encode("utf-8")) <= 512_000 else None


def _legacy_snapshot(reply_text: str, candidate: object) -> str | None:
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
