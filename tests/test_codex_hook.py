import importlib.util
import json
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
