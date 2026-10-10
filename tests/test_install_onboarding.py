"""New-install Agent selection must match the CLI that can actually run.

The public install contract supports Claude Code, Codex, or both. Exercise the
real shell installer against a throwaway HOME/repo so a Codex-only machine can
never silently fall back to the absent Claude background worker again.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
TOOLS = (
    "bash", "cp", "date", "dirname", "grep", "ln", "mkdir", "python3",
    "rm", "sed", "tr", "true", "uname",
)


def _copy_fixture(repo: Path) -> None:
    (repo / "bin").mkdir(parents=True)
    (repo / "commands").mkdir()
    for relative in (
        "bin/install.sh",
        "bin/_repo-root.sh",
        "bin/install-codex-hooks.py",
        "bin/install-agent-context.py",
        "bin/_agent.py",
        "bin/stray",
        "commands/stray.md",
    ):
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, target)


def _tool_path(fake_bin: Path, agents: tuple[str, ...]) -> str:
    fake_bin.mkdir()
    for tool in TOOLS:
        source = shutil.which(tool)
        assert source, f"test host is missing required tool: {tool}"
        (fake_bin / tool).symlink_to(source)
    true_path = fake_bin / "true"
    for agent in agents:
        (fake_bin / agent).symlink_to(true_path)
    return str(fake_bin)


def _run_install(tmp_path: Path, agents: tuple[str, ...], existing=None,
                 *, context=False) -> dict:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    fake_bin = tmp_path / "fake-bin"
    _copy_fixture(repo)
    home.mkdir()
    if existing is not None:
        (repo / "cache").mkdir()
        (repo / "cache" / "config.json").write_text(json.dumps(existing))
    env = {
        **os.environ,
        "HOME": str(home),
        "CODEX_HOME": str(home / ".codex"),
        "PATH": _tool_path(fake_bin, agents),
        "STRAY_REPO_ROOT": str(repo),
        "NO_RESOURCE_PROMPT": "0" if context else "1",
    }
    proc = subprocess.run(
        [str(fake_bin / "bash"), str(repo / "bin" / "install.sh"),
         "--lang", "en"],
        env=env,
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads((repo / "cache" / "config.json").read_text())


def test_codex_only_new_install_selects_codex(tmp_path):
    config = _run_install(tmp_path, ("codex",))
    assert config["default_agent"] == "codex"
    assert config["codex_ingest"] is True


def test_main_installer_writes_context_for_both_agents(tmp_path):
    _run_install(tmp_path, ("claude", "codex"), context=True)
    home = tmp_path / "home"
    for file in (home / ".claude/CLAUDE.md", home / ".codex/AGENTS.md"):
        text = file.read_text()
        assert 'stray spawn "<task>"' in text
        assert "stray-progress" in text


def test_both_agents_new_install_keeps_claude_default(tmp_path):
    config = _run_install(tmp_path, ("claude", "codex"))
    assert config["default_agent"] == "claude"
    assert config["codex_ingest"] is True


def test_claude_only_new_install_does_not_enable_absent_codex_history(tmp_path):
    assert _run_install(tmp_path, ("claude",))["codex_ingest"] is False


def test_reinstall_preserves_existing_explicit_agent(tmp_path):
    config = _run_install(
        tmp_path,
        ("claude", "codex"),
        existing={"lang": "zh-CN", "default_agent": "codex", "version": 1},
    )
    assert config["default_agent"] == "codex"
    assert config["lang"] == "en"


def test_reinstall_preserves_explicit_codex_history_opt_out(tmp_path):
    config = _run_install(
        tmp_path,
        ("claude", "codex"),
        existing={
            "lang": "zh-CN",
            "default_agent": "claude",
            "codex_ingest": False,
            "version": 1,
        },
    )
    assert config["codex_ingest"] is False
