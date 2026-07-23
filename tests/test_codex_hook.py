import importlib.util
import json
import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("codex_hook", ROOT / "bin" / "codex-hook.py")
codex_hook = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(codex_hook)


def test_user_prompt_output_is_codex_hook_json():
    output = json.loads(codex_hook.user_prompt_output(["parent context\n", "resource context"]))
    assert output == {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": "parent context\n\nresource context",
        }
    }


def test_user_prompt_output_stays_silent_without_context():
    assert codex_hook.user_prompt_output(["", "  "]) == ""


def test_codex_main_wraps_shared_context_as_json(monkeypatch, capsys):
    monkeypatch.setattr(codex_hook, "PAYLOAD", json.dumps({
        "hook_event_name": "UserPromptSubmit", "session_id": "sid-1",
    }))
    monkeypatch.setattr(
        codex_hook._hook_runtime, "dispatch",
        lambda _payload, _agent: ["subcard update\n", "resource update\n"])
    assert codex_hook.main() == 0
    output = json.loads(capsys.readouterr().out)
    assert output["hookSpecificOutput"] == {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": "subcard update\n\nresource update",
    }


def test_claude_live_hook_keeps_shared_context_as_plain_stdout(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for filename in ("live-hook.py", "_hook_runtime.py"):
        (bin_dir / filename).write_text((ROOT / "bin" / filename).read_text())
    (bin_dir / "live-state.py").write_text(
        "def record_payload(payload, agent): pass\n")
    (bin_dir / "subcard-context.py").write_text(
        "def context_for_payload(payload): return 'subcard update'\n")
    (bin_dir / "resource-context.py").write_text(
        "def context_for_payload(payload): return 'resource update'\n")
    env = os.environ.copy()
    env["STRAY_REPO_ROOT"] = str(tmp_path)
    result = subprocess.run(
        ["bash", str(ROOT / "bin" / "live-hook.sh")],
        input=json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "sid-1"}),
        text=True, capture_output=True, env=env, check=True,
    )
    assert result.stdout == "subcard update\nresource update\n"


def test_claude_live_hook_starts_one_interpreter(tmp_path):
    """Prompt submission pays for one runtime, not one process per context."""
    repo_bin = tmp_path / "repo" / "bin"
    tools = tmp_path / "tools"
    repo_bin.mkdir(parents=True)
    tools.mkdir()
    (repo_bin / "live-hook.py").write_text("print('one runtime')\n")
    counter = tmp_path / "python-starts"
    fake_python = tools / "python3"
    fake_python.write_text(
        "#!/bin/sh\nprintf x >> \"$STRAY_TEST_COUNTER\"\n"
        "exec /usr/bin/python3 \"$@\"\n")
    fake_python.chmod(0o755)
    env = os.environ.copy()
    env.update({
        "PATH": str(tools) + os.pathsep + env["PATH"],
        "STRAY_REPO_ROOT": str(tmp_path / "repo"),
        "STRAY_TEST_COUNTER": str(counter),
    })
    result = subprocess.run(
        ["bash", str(ROOT / "bin" / "live-hook.sh")],
        input="{}", text=True, capture_output=True, env=env, check=True)
    assert result.stdout == "one runtime\n"
    assert counter.read_text() == "x"


def test_codex_prompt_hook_does_not_spawn_git_in_main_checkout(tmp_path):
    """The direct Codex entrypoint must share one zero-subprocess root answer."""
    repo = tmp_path / "repo"
    repo_bin = repo / "bin"
    tools = tmp_path / "tools"
    repo_bin.mkdir(parents=True)
    tools.mkdir()
    (repo / ".git").mkdir()
    for filename in ("codex-hook.py", "_hook_runtime.py"):
        (repo_bin / filename).write_text((ROOT / "bin" / filename).read_text())
    (repo_bin / "live-state.py").write_text(
        "def record_payload(payload, agent): pass\n")
    (repo_bin / "subcard-context.py").write_text(
        "def context_for_payload(payload): return ''\n")
    (repo_bin / "resource-context.py").write_text(
        "def context_for_payload(payload): return ''\n")
    git_calls = tmp_path / "git-calls"
    fake_git = tools / "git"
    fake_git.write_text(
        "#!/bin/sh\nprintf x >> \"$STRAY_TEST_GIT_CALLS\"\nexit 99\n")
    fake_git.chmod(0o755)
    env = os.environ.copy()
    env.pop("STRAY_REPO_ROOT", None)
    env.update({
        "PATH": str(tools) + os.pathsep + env["PATH"],
        "STRAY_TEST_GIT_CALLS": str(git_calls),
    })
    result = subprocess.run(
        ["python3", str(repo_bin / "codex-hook.py")],
        input=json.dumps({
            "hook_event_name": "UserPromptSubmit",
            "session_id": "sid-1",
        }),
        text=True, capture_output=True, env=env, check=True,
    )
    assert result.stdout == ""
    assert not git_calls.exists()
