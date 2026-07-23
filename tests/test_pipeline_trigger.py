"""Hook pipeline fan-in: bursts queue work but never overlap extract runs."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
TRIGGER = ROOT / "bin" / "pipeline-trigger.sh"


def test_pipeline_trigger_serializes_and_drains_distinct_sessions(tmp_path):
    repo = tmp_path / "repo"
    bin_dir = repo / "bin"
    bin_dir.mkdir(parents=True)
    calls = tmp_path / "calls"
    overlap = tmp_path / "overlap"
    running = tmp_path / "running"
    fake = bin_dir / "pipeline-run.sh"
    fake.write_text(
        "#!/bin/bash\n"
        f"if ! mkdir {running} 2>/dev/null; then echo overlap >> {overlap}; fi\n"
        f"echo \"$*\" >> {calls}\n"
        "sleep 0.12\n"
        f"rmdir {running} 2>/dev/null || true\n")
    fake.chmod(0o755)
    env = os.environ.copy()
    env.update({
        "STRAY_REPO_ROOT": str(repo),
        "STRAY_CACHE_DIR": str(tmp_path / "cache"),
        "STRAY_PIPELINE_LOG": str(tmp_path / "pipeline.log"),
    })

    owner = subprocess.Popen(
        ["bash", str(TRIGGER), "--sid", "sid-a"], env=env)
    time.sleep(0.03)
    queued = [
        subprocess.Popen(["bash", str(TRIGGER), "--sid", sid], env=env)
        for sid in ("sid-b", "sid-a")
    ]
    for process in queued:
        assert process.wait(timeout=5) == 0
    assert owner.wait(timeout=5) == 0

    lines = calls.read_text().splitlines()
    assert "--sid sid-a" in lines
    assert "--sid sid-b" in lines
    assert not overlap.exists()
    assert not list((tmp_path / "cache" / ".locks").glob("pipeline.pending.*"))
    assert not (tmp_path / "cache" / ".locks" / "pipeline.lock.d").exists()


def test_pipeline_trigger_rejects_unsafe_sid(tmp_path):
    env = os.environ.copy()
    env.update({
        "STRAY_REPO_ROOT": str(tmp_path),
        "STRAY_CACHE_DIR": str(tmp_path / "cache"),
        "STRAY_PIPELINE_LOG": str(tmp_path / "pipeline.log"),
    })
    result = subprocess.run(
        ["bash", str(TRIGGER), "--sid", "../bad"],
        env=env, text=True, capture_output=True)
    assert result.returncode == 2
    assert "invalid sid" in result.stderr
