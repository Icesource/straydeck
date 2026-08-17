"""Hook pipeline fan-in: bursts queue work but never overlap extract runs."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
TRIGGER = ROOT / "bin" / "pipeline-trigger.sh"
PIPELINE = ROOT / "bin" / "pipeline-run.sh"


def _wait_until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition did not become true before timeout")


def test_all_dirty_scope_is_valid_with_empty_sid_array_under_bash_nounset(tmp_path):
    repo = tmp_path / "repo"
    bin_dir = repo / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "pipeline-run.sh").write_bytes(PIPELINE.read_bytes())
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    fake_python = fake_bin / "python3"
    fake_python.write_text("#!/bin/bash\nexit 0\n")
    fake_python.chmod(0o755)
    env = os.environ.copy()
    env.update({
        "PATH": str(fake_bin) + os.pathsep + env.get("PATH", ""),
        "STRAY_REPO_ROOT": str(repo),
        "STRAY_CACHE_DIR": str(tmp_path / "cache"),
    })

    result = subprocess.run(
        ["bash", str(bin_dir / "pipeline-run.sh"), "--all-dirty"],
        env=env, text=True, capture_output=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert "Layer 1: 0 session(s) dirty" in result.stdout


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
    assert 1 <= len(lines) <= 2
    assert all(line.startswith("--sid ") for line in lines)
    assert any("sid-a" in line.split() for line in lines)
    assert any("sid-b" in line.split() for line in lines)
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


def test_pipeline_trigger_term_exits_without_poisoning_lock_or_losing_work(tmp_path):
    repo = tmp_path / "repo"
    bin_dir = repo / "bin"
    bin_dir.mkdir(parents=True)
    calls = tmp_path / "calls"
    started = tmp_path / "started"
    allow_finish = tmp_path / "allow-finish"
    fake = bin_dir / "pipeline-run.sh"
    fake.write_text(
        "#!/bin/bash\n"
        f"echo \"$*\" >> {calls}\n"
        "if [ \"$2\" = sid-a ]; then\n"
        f"  touch {started}\n"
        f"  while [ ! -f {allow_finish} ]; do sleep 0.01; done\n"
        "fi\n")
    fake.chmod(0o755)
    cache = tmp_path / "cache"
    env = os.environ.copy()
    env.update({
        "STRAY_REPO_ROOT": str(repo),
        "STRAY_CACHE_DIR": str(cache),
        "STRAY_PIPELINE_LOG": str(tmp_path / "pipeline.log"),
    })

    owner = subprocess.Popen(
        ["bash", str(TRIGGER), "--sid", "sid-a"], env=env)
    _wait_until(started.exists)
    queued = subprocess.run(
        ["bash", str(TRIGGER), "--sid", "sid-b"], env=env,
        text=True, capture_output=True, timeout=5)
    assert queued.returncode == 0

    owner.terminate()
    allow_finish.touch()
    assert owner.wait(timeout=5) == 143

    locks = cache / ".locks"
    lock = locks / "pipeline.lock.d"
    assert not lock.exists()
    assert (locks / "pipeline.pending.sid.sid-a").exists()
    assert (locks / "pipeline.pending.sid.sid-b").exists()

    resumed = subprocess.run(
        ["bash", str(TRIGGER), "--sid", "sid-c"], env=env,
        text=True, capture_output=True, timeout=5)
    assert resumed.returncode == 0, resumed.stderr
    lines = calls.read_text().splitlines()
    assert lines[0] == "--sid sid-a"
    assert len(lines) == 2
    assert set(lines[1].split()) == {"--sid", "sid-a", "sid-b", "sid-c"}
    assert not list(locks.glob("pipeline.pending.*"))
    assert not lock.exists()


def test_pipeline_trigger_recovers_non_directory_lock(tmp_path):
    repo = tmp_path / "repo"
    bin_dir = repo / "bin"
    bin_dir.mkdir(parents=True)
    calls = tmp_path / "calls"
    fake = bin_dir / "pipeline-run.sh"
    fake.write_text(
        "#!/bin/bash\n"
        f"echo \"$*\" >> {calls}\n")
    fake.chmod(0o755)
    cache = tmp_path / "cache"
    locks = cache / ".locks"
    locks.mkdir(parents=True)
    lock = locks / "pipeline.lock.d"
    lock.write_text("")
    log = tmp_path / "pipeline.log"
    env = os.environ.copy()
    env.update({
        "STRAY_REPO_ROOT": str(repo),
        "STRAY_CACHE_DIR": str(cache),
        "STRAY_PIPELINE_LOG": str(log),
    })

    result = subprocess.run(
        ["bash", str(TRIGGER), "--sid", "sid-a"], env=env,
        text=True, capture_output=True, timeout=5)

    assert result.returncode == 0, result.stderr
    assert calls.read_text().splitlines() == ["--sid sid-a"]
    assert "recovered invalid non-directory lock" in log.read_text()
    assert not list(locks.glob("pipeline.pending.*"))
    assert not lock.exists()


def test_pipeline_trigger_does_not_steal_stale_heartbeat_from_live_owner(tmp_path):
    repo = tmp_path / "repo"
    bin_dir = repo / "bin"
    bin_dir.mkdir(parents=True)
    calls = tmp_path / "calls"
    started = tmp_path / "started"
    allow_finish = tmp_path / "allow-finish"
    fake = bin_dir / "pipeline-run.sh"
    fake.write_text(
        "#!/bin/bash\n"
        f"echo \"$*\" >> {calls}\n"
        "if [ \"$2\" = sid-a ]; then\n"
        f"  touch {started}\n"
        f"  while [ ! -f {allow_finish} ]; do sleep 0.01; done\n"
        "fi\n")
    fake.chmod(0o755)
    cache = tmp_path / "cache"
    env = os.environ.copy()
    env.update({
        "STRAY_REPO_ROOT": str(repo),
        "STRAY_CACHE_DIR": str(cache),
        "STRAY_PIPELINE_LOG": str(tmp_path / "pipeline.log"),
    })

    owner = subprocess.Popen(
        ["bash", str(TRIGGER), "--sid", "sid-a"], env=env)
    _wait_until(started.exists)
    heartbeat = cache / ".locks" / "pipeline.lock.d" / "heartbeat"
    old = time.time() - 31 * 60
    os.utime(heartbeat, (old, old))

    queued = subprocess.run(
        ["bash", str(TRIGGER), "--sid", "sid-b"], env=env,
        text=True, capture_output=True, timeout=5)
    assert queued.returncode == 0
    assert calls.read_text().splitlines() == ["--sid sid-a"]

    allow_finish.touch()
    assert owner.wait(timeout=5) == 0
    assert calls.read_text().splitlines() == ["--sid sid-a", "--sid sid-b"]
    locks = cache / ".locks"
    assert not list(locks.glob("pipeline.pending.*"))
    assert not (locks / "pipeline.lock.d").exists()
