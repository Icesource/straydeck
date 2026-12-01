"""Exercise discovery, context repair and removal with isolated user homes."""
from pathlib import Path
import os
import subprocess

import pytest


ROOT = Path(__file__).resolve().parent.parent
NAMES = ("stray", "stray-subcard", "stray-subcards", "stray-progress", "stray-context")
START = "<!-- claude-stray:resource-prompt START -->"
END = "<!-- claude-stray:resource-prompt END -->"


def run(tmp_path, script="install-skill.sh", *args, **overrides):
    home = tmp_path / "home"
    env = {**os.environ, "HOME": str(home), "CODEX_HOME": str(home / ".codex"),
           "NO_RESOURCE_PROMPT": "0", **overrides}
    command = "python3" if script.endswith(".py") else "bash"
    return subprocess.run([command, str(ROOT / "bin" / script), *args],
                          env=env, text=True, capture_output=True, timeout=20)


def test_installs_both_hosts_idempotently_and_preserves_user_context(tmp_path):
    home = tmp_path / "home"
    paths = (home / ".claude/CLAUDE.md", home / ".codex/AGENTS.md")
    original = f"# User preference\n\n{START}\nold Stray rules\n{END}\n\nKeep my footer.\n"
    for path in paths:
        path.parent.mkdir(parents=True)
        path.write_text(original)
    result = run(tmp_path)
    assert result.returncode == 0, result.stderr
    before = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    result = run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert before == {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    for folder in (".claude/skills", ".agents/skills"):
        for name in NAMES:
            source = ROOT / ("SKILL.md" if name == "stray" else f"skills/{name}/SKILL.md")
            assert (home / folder / name / "SKILL.md").read_bytes() == source.read_bytes()
    for path in paths:
        text = path.read_text()
        assert text.startswith("# User preference\n\n")
        assert text.endswith("\n\nKeep my footer.\n")
        assert text.count(START) == 1 and "old Stray rules" not in text
        assert 'stray spawn "<task>"' in text and "full URL" in text
        backups = list(path.parent.glob(path.name + ".stray-backup-*"))
        assert len(backups) == 1 and backups[0].read_text() == original


@pytest.mark.parametrize("override_text", ["# Profile override\n", ""])
def test_custom_codex_home_uses_effective_instruction_file(tmp_path, override_text):
    profile = tmp_path / "custom codex"
    profile.mkdir()
    override = profile / "AGENTS.override.md"
    override.write_text(override_text)
    result = run(tmp_path, CODEX_HOME=str(profile))
    assert result.returncode == 0, result.stderr
    target = override if override_text else profile / "AGENTS.md"
    assert START in target.read_text()
    assert not (tmp_path / "home/.codex/AGENTS.md").exists()
    if override_text:
        assert target.read_text().startswith(override_text)
        assert not (profile / "AGENTS.md").exists()


def test_context_opt_out_still_installs_skills(tmp_path):
    result = run(tmp_path, NO_RESOURCE_PROMPT="1")
    assert result.returncode == 0, result.stderr
    home = tmp_path / "home"
    assert (home / ".agents/skills/stray/SKILL.md").exists()
    assert not (home / ".codex/AGENTS.md").exists()
    assert not (home / ".claude/CLAUDE.md").exists()


def test_uninstall_removes_stray_from_both_hosts_but_keeps_user_files(tmp_path):
    assert run(tmp_path).returncode == 0
    home = tmp_path / "home"
    for folder in (".claude/skills", ".agents/skills"):
        other = home / folder / "user-skill/SKILL.md"
        other.parent.mkdir()
        other.write_text("My own skill")
    for file in (home / ".claude/CLAUDE.md", home / ".codex/AGENTS.md"):
        file.write_text("# My preferences\n\n" + file.read_text() + "\nMy footer.\n")
    # No native teardown can run, even when these tests run on macOS.
    fake = tmp_path / "bin"
    fake.mkdir()
    for name, body in (("uname", "echo Linux"), ("pgrep", "exit 1")):
        file = fake / name
        file.write_text("#!/bin/sh\n" + body + "\n")
        file.chmod(0o755)
    result = run(tmp_path, "uninstall.sh", PATH=str(fake) + os.pathsep + os.environ["PATH"])
    assert result.returncode == 0, result.stdout + result.stderr
    for folder in (".claude/skills", ".agents/skills"):
        assert (home / folder / "user-skill/SKILL.md").read_text() == "My own skill"
        assert all(not (home / folder / name).exists() for name in NAMES)
    for file in (home / ".claude/CLAUDE.md", home / ".codex/AGENTS.md"):
        text = file.read_text()
        assert START not in text and END not in text
        assert text.startswith("# My preferences\n\n") and text.endswith("\nMy footer.\n")


def test_incomplete_marker_refuses_to_overwrite_instructions(tmp_path):
    path = tmp_path / "home/.codex/AGENTS.md"
    path.parent.mkdir(parents=True)
    old = f"# Important\n{START}\nUnclosed user-edited block.\n"
    path.write_text(old)
    result = run(tmp_path, "install-agent-context.py")
    assert result.returncode != 0
    assert "Incomplete or duplicate" in result.stderr
    assert path.read_text() == old
