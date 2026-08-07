"""Source-first desktop onboarding contracts.

These checks never launch the real desktop or touch production port 9876.
"""

import shutil
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def test_desktop_command_delegates_to_source_runner():
    cli = (ROOT / "bin" / "stray").read_text()
    runner = (ROOT / "desktop" / "dev" / "run-real.sh").read_text()

    assert 'exec bash "$REPO_ROOT/desktop/dev/run-real.sh" "$@"' in cli
    assert "cargo build --no-default-features" in runner
    assert 'export STRAY_SERVE_PY="$WORKTREE_ROOT/bin/serve.py"' in runner
    assert "STRAY_DESKTOP_MANAGE_SERVE=1" in runner
    assert "STRAY_DESKTOP_MANAGE_SERVE=0" in runner


def test_desktop_command_executes_source_runner_with_arguments(tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "desktop" / "dev").mkdir(parents=True)
    shutil.copy2(ROOT / "bin" / "stray", tmp_path / "bin" / "stray")
    runner = tmp_path / "desktop" / "dev" / "run-real.sh"
    runner.write_text('#!/usr/bin/env bash\nprintf "runner:%s\\n" "$*"\n')
    runner.chmod(0o755)

    result = subprocess.run(
        [str(tmp_path / "bin" / "stray"), "desktop", "--probe"],
        text=True,
        capture_output=True,
        timeout=5,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "runner:--probe\n"


def test_installer_does_not_package_or_launch_an_app_bundle():
    installer = (ROOT / "install.sh").read_text()

    assert "install-desktop.sh" not in installer
    assert "Straydeck.app" not in installer
    assert "NO_DESKTOP" not in installer
    assert '$STRAY_CMD desktop' in installer
    assert not (ROOT / "bin" / "install-desktop.sh").exists()


def test_macos_installer_requires_the_source_build_toolchain():
    installer = (ROOT / "install.sh").read_text()

    assert "cargo not found" in installer
    assert "https://rustup.rs" in installer
    assert 'die "cargo not found' in installer


def test_first_sync_shell_layers_share_the_isolated_cache_contract():
    pipeline = (ROOT / "bin" / "pipeline-run.sh").read_text()
    layer2 = (ROOT / "bin" / "layer2-trigger.sh").read_text()

    expected = 'CACHE_DIR="${STRAY_CACHE_DIR:-$REPO_ROOT/cache}"'
    assert expected in pipeline
    assert expected in layer2


def test_first_sync_failure_can_retry_in_place_in_both_languages():
    cockpit = (ROOT / "bin" / "cockpit.html").read_text()

    assert "function retryFirstSync()" in cockpit
    assert "retryFirstSync()" in cockpit
    assert "重试首次同步" in cockpit
    assert "Retry first sync" in cockpit
    assert "then refresh" not in cockpit


def test_user_docs_describe_the_source_first_entrypoint_concisely():
    english = (ROOT / "README.md").read_text()
    chinese = (ROOT / "docs" / "README.zh-CN.md").read_text()
    guide_en = (ROOT / "docs" / "GETTING_STARTED.md").read_text()
    guide_zh = (ROOT / "docs" / "GETTING_STARTED.zh-CN.md").read_text()

    assert "stray desktop" in english
    assert "stray desktop" in chinese
    assert "current checkout" in english
    assert "当前 checkout" in chinese
    assert "No app reinstall is needed" in guide_en
    assert "无需重新安装 App" in guide_zh
    assert "stray desktop install" not in "\n".join(
        (english, chinese, guide_en, guide_zh)
    )
