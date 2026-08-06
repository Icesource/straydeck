"""Desktop-first onboarding contracts.

The packaging test uses a fake bundle and never builds or launches the real
macOS app.  It proves that an installed bundle is self-sufficient enough to
find the checkout when opened later from Finder.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def test_installer_copies_bundle_and_records_repo_root(tmp_path):
    source = tmp_path / "source" / "Straydeck.app"
    (source / "Contents" / "MacOS").mkdir(parents=True)
    executable = source / "Contents" / "MacOS" / "stray-desktop"
    executable.write_text("binary")
    executable.chmod(0o755)
    app_home = tmp_path / "Applications"
    env = {
        **os.environ,
        "STRAY_REPO_ROOT": str(ROOT),
        "STRAY_APP_HOME": str(app_home),
        "STRAY_DESKTOP_PLATFORM": "Darwin",
        "STRAY_DESKTOP_SKIP_BUILD": "1",
        "STRAY_DESKTOP_BUNDLE": str(source),
        "STRAY_DESKTOP_MIGRATE_OWNER": "0",
        "HOME": str(tmp_path / "home"),
    }

    result = subprocess.run(
        ["bash", str(ROOT / "bin" / "install-desktop.sh"), "--no-launch"],
        env=env,
        text=True,
        capture_output=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    installed = app_home / "Straydeck.app"
    assert (installed / "Contents" / "MacOS" / "stray-desktop").is_file()
    board = installed / "Contents" / "MacOS" / "stray-desktop-board"
    assert board.read_bytes() == (
        installed / "Contents" / "MacOS" / "stray-desktop"
    ).read_bytes()
    assert os.access(board, os.X_OK)
    assert (
        installed / "Contents" / "Resources" / "stray-repo-root"
    ).read_text().strip() == str(ROOT)


def test_user_docs_make_desktop_the_primary_entrypoint():
    english = (ROOT / "docs" / "GETTING_STARTED.md").read_text()
    chinese = (ROOT / "docs" / "GETTING_STARTED.zh-CN.md").read_text()

    assert "stray desktop" in english
    assert "stray desktop" in chinese
    assert "Do not start another `stray serve`" in english
    assert "不要再额外运行 `stray serve`" in chinese
    assert "browser cockpit is the supported installation path" not in english
    assert "浏览器驾驶舱是\n当前正式安装路径" not in chinese
