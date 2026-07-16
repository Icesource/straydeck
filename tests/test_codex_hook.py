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

    def fake_run(argv, **_kwargs):
        command = str(argv[-1])
        if command.endswith("subcard-context.py"):
            return "subcard update\n"
        if command.endswith("resource-context.py"):
            return "resource update\n"
        return ""

    monkeypatch.setattr(codex_hook, "run", fake_run)
    assert codex_hook.main() == 0
    output = json.loads(capsys.readouterr().out)
    assert output["hookSpecificOutput"] == {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": "subcard update\n\nresource update",
    }


def test_claude_live_hook_keeps_shared_context_as_plain_stdout(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "live-state.py").write_text("import sys; sys.stdin.read()\n")
    (bin_dir / "subcard-context.py").write_text("import sys; sys.stdin.read(); print('subcard update')\n")
    (bin_dir / "resource-context.py").write_text("import sys; sys.stdin.read(); print('resource update')\n")
    env = os.environ.copy()
    env["STRAY_REPO_ROOT"] = str(tmp_path)
    result = subprocess.run(
        ["bash", str(ROOT / "bin" / "live-hook.sh")],
        input=json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "sid-1"}),
        text=True, capture_output=True, env=env, check=True,
    )
    assert result.stdout == "subcard update\nresource update\n"
