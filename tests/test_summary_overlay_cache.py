"""Performance contract for the real-time Layer-1 summary overlay."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from unittest import mock


REPO = Path(__file__).resolve().parent.parent
os.environ.setdefault("STRAY_NO_BG", "1")
sys.path.insert(0, str(REPO / "bin"))
SPEC = importlib.util.spec_from_file_location(
    "serve_summary_overlay", REPO / "bin" / "serve.py",
)
serve = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(serve)


def _summary(current: str, *, title: str = "当前任务", scan_line: str = "验证最新状态") -> str:
    return f"""---
title: "{title}"
scan_line: "{scan_line}"
last_activity_at: 2026-07-30T14:00:00Z
next_step: 继续验证
awaiting_user:
---
# 当前状态
{current}
"""


def test_summary_overlay_parses_each_file_revision_once(tmp_path):
    path = tmp_path / "session.md"
    path.write_text(_summary("第一次状态"))
    serve._SUMMARY_OVERLAY_CACHE.clear()

    with mock.patch.object(
            serve, "_parse_summary_overlay",
            wraps=serve._parse_summary_overlay) as parse:
        first = serve._summary_overlay_fields(path, path.stat())
        second = serve._summary_overlay_fields(path, path.stat())
        assert first == second
        assert first[1] == "第一次状态"
        assert first[5] == "验证最新状态"
        parse.assert_called_once()

        # Size changes even on filesystems whose mtime granularity is coarse,
        # so the exact revision signature must invalidate immediately.
        path.write_text(_summary("第二次状态，内容更长", title="新的任务", scan_line="收口第二次状态"))
        third = serve._summary_overlay_fields(path, path.stat())
        assert third[1] == "第二次状态，内容更长"
        assert third[4] == "新的任务"
        assert third[5] == "收口第二次状态"
        assert parse.call_count == 2
