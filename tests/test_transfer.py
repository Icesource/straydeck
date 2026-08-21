"""DD-053 portable export/import contracts."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))

from _control_plane import Store  # noqa: E402
from _agent import ClaudeAgent, CodexAgent  # noqa: E402
from _transfer import (TransferError, export_pack, export_plan, import_pack,
                       inspect_pack)  # noqa: E402


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args], check=True,
        capture_output=True, text=True,
    )
    return result.stdout.strip()


def _seed_source(tmp_path: Path) -> dict:
    source = tmp_path / "source"
    cache = source / "cache"
    home = source / "home"
    project = source / "code" / "demo"
    project.mkdir(parents=True)
    _git(project, "init", "-b", "main")
    _git(project, "config", "user.email", "stray@example.test")
    _git(project, "config", "user.name", "Stray Test")
    (project / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    (project / "tracked.txt").write_text("committed\n", encoding="utf-8")
    (project / "deleted.txt").write_text("delete me\n", encoding="utf-8")
    (project / "clean.txt").write_text("clean committed\n", encoding="utf-8")
    (project / "staged-delete.txt").write_text("rm me\n", encoding="utf-8")
    _git(project, "add", ".")
    _git(project, "commit", "-m", "seed")
    head = _git(project, "rev-parse", "HEAD")
    (project / "tracked.txt").write_text("dirty working tree\n", encoding="utf-8")
    (project / "deleted.txt").unlink()
    _git(project, "rm", "--quiet", "--cached", "staged-delete.txt")
    (project / "staged-delete.txt").unlink()
    (project / "untracked.txt").write_text("portable untracked\n", encoding="utf-8")
    (project / "ignored.txt").write_text("must stay local\n", encoding="utf-8")

    store = Store(cache / "control-plane.sqlite")
    parent = store.create_card(
        name="parent", agent="claude", cwd=str(project),
        idempotency_key="parent", launch_token="launch-parent",
    )
    child = store.create_card(
        name="child", agent="codex", cwd=str(project / "subdir"),
        parent_id=parent["card_id"], worktree=str(project),
        idempotency_key="child", launch_token="launch-child",
    )
    (project / "subdir").mkdir()
    claude_transcript = (
        home / ".claude" / "projects" /
        str(project.resolve()).replace("/", "-") / "sid-parent.jsonl"
    )
    claude_transcript.parent.mkdir(parents=True)
    claude_transcript.write_text('{"type":"user","message":"hello"}\n', encoding="utf-8")
    codex_transcript = (
        home / ".codex" / "sessions" / "2026" / "08" / "02" /
        "rollout-test-sid-child.jsonl"
    )
    codex_transcript.parent.mkdir(parents=True)
    codex_transcript.write_text('{"type":"session_meta","id":"sid-child"}\n', encoding="utf-8")
    store.bind_session(
        sid="sid-parent", agent="claude", launch_token="launch-parent",
        transcript_path=str(claude_transcript),
    )
    store.bind_session(
        sid="sid-child", agent="codex", launch_token="launch-child",
        transcript_path=str(codex_transcript),
    )
    store.set_resource_override(
        parent["card_id"], "file::README", title="Read me", pinned=True,
    )
    current = store.workbench()
    store.apply_reader_intent(
        parent["card_id"], "open", resource_id="file::README",
        expected_revision=current["revision"],
    )
    (cache / "sessions").mkdir(parents=True)
    (cache / "sessions" / "sid-parent.json").write_text(json.dumps({
        "session_id": "sid-parent", "source_file": str(claude_transcript),
        "cwd": str(project), "summary": "hello",
    }), encoding="utf-8")
    (cache / "summaries").mkdir(parents=True)
    (cache / "summaries" / "sid-parent.md").write_text("# Summary\n", encoding="utf-8")
    (cache / "config.json").write_text(json.dumps({
        "lang": "zh", "default_agent": "codex",
        "term_theme": {"key": "dark", "palette": {"background": "#000000"}},
        "lan_token": "secret-must-not-export",
    }), encoding="utf-8")
    skill = home / ".claude" / "skills" / "my-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# My skill\n", encoding="utf-8")
    system_skill = home / ".codex" / "skills" / ".system" / "builtin" / "SKILL.md"
    system_skill.parent.mkdir(parents=True)
    system_skill.write_text("# Built in\n", encoding="utf-8")
    return {
        "source": source, "cache": cache, "home": home, "project": project,
        "store": store, "parent": parent["card_id"], "child": child["card_id"],
        "head": head,
    }


def _tree_hash(root: Path, *, exclude: set[str] | None = None) -> str:
    digest = hashlib.sha256()
    excluded = exclude or set()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root).as_posix()
        if any(relative == prefix or relative.startswith(prefix + "/") for prefix in excluded):
            continue
        digest.update(relative.encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def test_empty_export_is_read_only_and_does_not_create_a_control_plane(tmp_path):
    cache = tmp_path / "cache"
    pack = tmp_path / "empty.straypack"
    result = export_pack(pack, cache=cache, home=tmp_path / "home", repo_root=REPO)
    assert result["cards"] == 0
    assert pack.is_file()
    assert not (cache / "control-plane.sqlite").exists()
    assert not cache.exists()


def test_export_import_restores_logical_state_projects_agents_and_skills(tmp_path):
    seeded = _seed_source(tmp_path)
    pack = tmp_path / "move-to-mini.straypack"
    logical_before = seeded["store"].portable_snapshot()
    tree_before = _tree_hash(seeded["source"], exclude={"cache/control-plane.sqlite-shm"})

    exported = export_pack(
        pack, cache=seeded["cache"], home=seeded["home"], repo_root=REPO,
    )

    assert exported["ok"] is True
    assert inspect_pack(pack)["files"] > 5
    assert seeded["store"].portable_snapshot() == logical_before
    assert _tree_hash(seeded["source"], exclude={"cache/control-plane.sqlite-shm"}) == tree_before

    target = tmp_path / "target"
    target_cache = target / "cache"
    target_home = target / "home"
    projects_root = target / "code"
    imported = import_pack(
        pack, cache=target_cache, home=target_home, projects_root=projects_root,
    )

    assert imported["ok"] is True
    target_store = Store(target_cache / "control-plane.sqlite")
    cards = {item["id"]: item for item in target_store.cards(include_deleted=True)}
    assert cards[seeded["child"]]["parent_id"] == seeded["parent"]
    assert cards[seeded["parent"]]["cwd"] == str((projects_root / "demo").resolve())
    assert cards[seeded["child"]]["cwd"] == str((projects_root / "demo" / "subdir").resolve())
    assert cards[seeded["child"]]["worktree"] == str((projects_root / "demo").resolve())
    assert target_store.card(seeded["parent"])["attempts"] == []
    assert target_store.card(seeded["parent"])["terminals"] == []
    assert target_store.resource_overrides(seeded["parent"])["file::README"]["pinned"] is True
    assert target_store.workbench()["open_tab_refs"] == logical_before["workbenches"][0]["open_tab_refs"]
    assert target_store.audit()["ok"] is True

    restored = projects_root / "demo"
    assert _git(restored, "rev-parse", "HEAD") == seeded["head"]
    assert _git(restored, "branch", "--show-current") == "main"
    assert (restored / "tracked.txt").read_text(encoding="utf-8") == "dirty working tree\n"
    assert not (restored / "deleted.txt").exists()
    assert (restored / "untracked.txt").read_text(encoding="utf-8") == "portable untracked\n"
    assert not (restored / "ignored.txt").exists()
    # Clean tracked files come from the bundle clone, not pack members …
    assert (restored / "clean.txt").read_text(encoding="utf-8") == "clean committed\n"
    with zipfile.ZipFile(pack) as archive:
        member_names = archive.namelist()
    assert not any(name.endswith("/files/clean.txt") for name in member_names)
    # … and a staged `git rm` stays deleted instead of resurrecting.
    assert not (restored / "staged-delete.txt").exists()

    assert (target_home / ".claude" / "skills" / "my-skill" / "SKILL.md").is_file()
    assert not (target_home / ".codex" / "skills" / ".system").exists()
    parent_session = next(item for item in target_store.card(seeded["parent"])["sessions"]
                          if item["sid"] == "sid-parent")
    assert Path(parent_session["transcript_path"]).is_file()
    codex_path = (target_home / ".codex" / "sessions" / "2026" / "08" / "02" /
                  "rollout-test-sid-child.jsonl")
    assert codex_path.is_file()
    assert ClaudeAgent(target_home / ".claude" / "projects").transcript.find_session(
        "sid-parent") == Path(parent_session["transcript_path"])
    assert CodexAgent(target_home / ".codex" / "sessions").transcript.find_session(
        "sid-child") == codex_path
    cached = json.loads((target_cache / "sessions" / "sid-parent.json").read_text())
    assert cached["cwd"] == str(restored.resolve())
    assert cached["source_file"] == parent_session["transcript_path"]
    config = json.loads((target_cache / "config.json").read_text())
    assert config["default_agent"] == "codex"
    assert "lan_token" not in config

    repeated = import_pack(
        pack, cache=target_cache, home=target_home, projects_root=projects_root,
    )
    assert repeated == {"ok": True, "already_imported": True,
                        "export_id": exported["export_id"]}


def test_corrupt_pack_fails_before_business_state_is_written(tmp_path):
    seeded = _seed_source(tmp_path)
    pack = tmp_path / "valid.straypack"
    export_pack(pack, cache=seeded["cache"], home=seeded["home"], repo_root=REPO)
    corrupt = tmp_path / "corrupt.straypack"
    with zipfile.ZipFile(pack) as source, zipfile.ZipFile(corrupt, "w") as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "state/control-plane.json":
                data += b"corrupt"
            target.writestr(info, data)

    target = tmp_path / "target"
    with pytest.raises(TransferError, match="hash mismatch"):
        import_pack(
            corrupt, cache=target / "cache", home=target / "home",
            projects_root=target / "code",
        )
    assert not (target / "cache" / "control-plane.sqlite").exists()
    assert not (target / "code").exists()
    assert not (target / "home").exists()


def test_card_conflict_is_detected_before_project_or_skill_restore(tmp_path):
    seeded = _seed_source(tmp_path)
    pack = tmp_path / "conflict.straypack"
    export_pack(pack, cache=seeded["cache"], home=seeded["home"], repo_root=REPO)
    target = tmp_path / "target"
    conflicting = Store(target / "cache" / "control-plane.sqlite")
    conflicting.create_card(
        card_id=seeded["parent"], name="different", cwd="/different",
        idempotency_key="conflict", launch_token="conflict-token",
    )

    with pytest.raises(Exception, match="Card id conflict"):
        import_pack(
            pack, cache=target / "cache", home=target / "home",
            projects_root=target / "code",
        )
    assert not (target / "code").exists()
    assert not (target / "home" / ".claude" / "skills" / "my-skill").exists()


def test_manifest_target_path_traversal_is_rejected_before_restore(tmp_path):
    seeded = _seed_source(tmp_path)
    pack = tmp_path / "valid.straypack"
    export_pack(pack, cache=seeded["cache"], home=seeded["home"], repo_root=REPO)
    malicious = tmp_path / "path-traversal.straypack"
    with zipfile.ZipFile(pack) as source, zipfile.ZipFile(malicious, "w") as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "manifest.json":
                manifest = json.loads(data)
                manifest["skills"][0]["files"][0]["path"] = "../../escaped-skill"
                data = (json.dumps(manifest) + "\n").encode()
            target.writestr(info, data)

    target = tmp_path / "target"
    with pytest.raises(TransferError, match="unsafe archive path"):
        import_pack(
            malicious, cache=target / "cache", home=target / "home",
            projects_root=target / "code",
        )
    assert not (tmp_path / "escaped-skill").exists()
    assert not (target / "home").exists()
    assert not (target / "code").exists()


def test_linked_git_worktree_is_rebuilt_with_branch_and_dirty_files(tmp_path):
    source = tmp_path / "source"
    cache = source / "cache"
    home = source / "home"
    main = source / "code" / "demo"
    feature = source / "code" / "demo-feature"
    main.mkdir(parents=True)
    _git(main, "init", "-b", "main")
    _git(main, "config", "user.email", "stray@example.test")
    _git(main, "config", "user.name", "Stray Test")
    (main / "README.md").write_text("main\n", encoding="utf-8")
    _git(main, "add", ".")
    _git(main, "commit", "-m", "seed")
    _git(main, "branch", "feature")
    _git(main, "worktree", "add", str(feature), "feature")
    (feature / "README.md").write_text("dirty feature\n", encoding="utf-8")
    (feature / "note.txt").write_text("untracked feature\n", encoding="utf-8")

    store = Store(cache / "control-plane.sqlite")
    first = store.create_card(
        name="main", cwd=str(main), idempotency_key="main", launch_token="main-token",
    )
    second = store.create_card(
        name="feature", cwd=str(feature), worktree=str(feature),
        parent_id=first["card_id"], idempotency_key="feature",
        launch_token="feature-token",
    )
    pack = tmp_path / "worktrees.straypack"
    export_pack(pack, cache=cache, home=home, repo_root=REPO)

    target = tmp_path / "target"
    projects = target / "code"
    import_pack(pack, cache=target / "cache", home=target / "home",
                projects_root=projects)

    restored_main = projects / "demo"
    restored_feature = projects / "demo-feature"
    assert _git(restored_main, "branch", "--show-current") == "main"
    assert _git(restored_feature, "branch", "--show-current") == "feature"
    assert (restored_feature / "README.md").read_text() == "dirty feature\n"
    assert (restored_feature / "note.txt").read_text() == "untracked feature\n"
    target_store = Store(target / "cache" / "control-plane.sqlite")
    feature_card = target_store.card(second["card_id"])
    assert feature_card["cwd"] == str(restored_feature.resolve())
    assert feature_card["worktree"] == str(restored_feature.resolve())


def test_deleted_card_cwd_is_excluded_from_project_discovery(tmp_path):
    """DD-059: a deleted Card is a tombstone — its stale cwd (for example the
    user's home directory) must not pull a directory into the pack."""
    seeded = _seed_source(tmp_path)
    private = seeded["source"] / "private-home"
    private.mkdir()
    (private / "secret.txt").write_text("must stay local\n", encoding="utf-8")
    doomed = seeded["store"].create_card(
        name="doomed", agent="claude", cwd=str(private),
        idempotency_key="doomed", launch_token="launch-doomed",
    )
    seeded["store"].set_work_state(doomed["card_id"], "deleted")

    pack = tmp_path / "no-tombstone-projects.straypack"
    exported = export_pack(
        pack, cache=seeded["cache"], home=seeded["home"], repo_root=REPO,
    )
    assert exported["ok"] is True
    assert not any("private-home" in warning for warning in exported["warnings"])

    with zipfile.ZipFile(pack) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        names = archive.namelist()
        snapshot = json.loads(archive.read("state/control-plane.json"))
    assert not any("secret.txt" in name for name in names)
    roots = {
        checkout["source_root"]
        for group in manifest["projects"]["git_repositories"]
        for checkout in group["checkouts"]
    } | {plain["source_root"] for plain in manifest["projects"]["plain_directories"]}
    assert str(private.resolve()) not in roots
    # The tombstone row itself still travels in the control-plane snapshot.
    deleted = {card["id"] for card in snapshot["cards"] if card.get("deleted_at")}
    assert doomed["card_id"] in deleted

    target = tmp_path / "target"
    imported = import_pack(
        pack, cache=target / "cache", home=target / "home",
        projects_root=target / "code",
    )
    assert imported["ok"] is True
    restored = Store(target / "cache" / "control-plane.sqlite").card(
        doomed["card_id"],
    )
    assert restored["deleted_at"] is not None
    assert restored["agent_activity"] is None


def test_large_transcript_members_stream_through_export_verify_and_import(
        tmp_path, monkeypatch):
    """A codex rollout can exceed 10GB; export, verify and import must move
    such members in bounded chunks.  Whole-file reads (`Path.read_bytes` /
    `ZipFile.read`) of large members are the memory-exhaustion bug that killed
    a real export at ~28GB RSS, so this test makes them fail loudly."""
    seeded = _seed_source(tmp_path)
    big = (seeded["home"] / ".codex" / "sessions" / "2026" / "08" / "02" /
           "rollout-test-sid-child.jsonl")
    line = json.dumps({"type": "event_msg", "payload": "x" * 4096}) + "\n"
    with big.open("a", encoding="utf-8") as handle:
        for _ in range(3000):  # ~12 MiB, comfortably above the guard limit
            handle.write(line)
    expected_size = big.stat().st_size

    limit = 8 * 1024 * 1024
    real_read_bytes = Path.read_bytes

    def guarded_read_bytes(self):
        if self.is_file() and self.stat().st_size > limit:
            raise AssertionError(f"whole-file read of large member: {self}")
        return real_read_bytes(self)

    real_zip_read = zipfile.ZipFile.read

    def guarded_zip_read(self, name, *args, **kwargs):
        member = name if isinstance(name, str) else name.filename
        if self.getinfo(member).file_size > limit:
            raise AssertionError(f"whole-member read of large member: {member}")
        return real_zip_read(self, name, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    monkeypatch.setattr(zipfile.ZipFile, "read", guarded_zip_read)

    pack = tmp_path / "streamed.straypack"
    exported = export_pack(
        pack, cache=seeded["cache"], home=seeded["home"], repo_root=REPO,
    )
    assert exported["ok"] is True
    assert inspect_pack(pack)["ok"] is True

    target = tmp_path / "target"
    imported = import_pack(
        pack, cache=target / "cache", home=target / "home",
        projects_root=target / "code",
    )
    assert imported["ok"] is True

    restored = (target / "home" / ".codex" / "sessions" / "2026" / "08" / "02" /
                "rollout-test-sid-child.jsonl")
    assert restored.stat().st_size == expected_size

    def streamed_sha(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
        return digest.hexdigest()

    assert streamed_sha(restored) == streamed_sha(big)


def _codex_line(record: dict) -> bytes:
    return (json.dumps(record, separators=(",", ":")) + "\n").encode("utf-8")


def _replay_codex(lines: list[bytes]) -> list:
    """Codex resume reconstruction: a compacted record replaces the working
    history with its self-contained replacement_history; response items
    append."""
    history: list = []
    for line in lines:
        record = json.loads(line)
        if record.get("type") == "compacted":
            history = list(record["payload"]["replacement_history"])
        elif record.get("type") == "response_item":
            history.append(record["payload"])
    return history


def test_export_trims_superseded_codex_compacted_snapshots(tmp_path):
    """Only the final compacted snapshot matters for resume; intermediate
    snapshots dominated a real 14GB rollout and must not enter the pack.
    The source rollout on disk stays byte-identical."""
    seeded = _seed_source(tmp_path)
    rollout = (seeded["home"] / ".codex" / "sessions" / "2026" / "08" / "02" /
               "rollout-test-sid-child.jsonl")

    def item(text: str) -> dict:
        return {"type": "message", "role": "user",
                "content": [{"type": "input_text", "text": text}]}

    with rollout.open("ab") as handle:
        handle.write(_codex_line({
            "timestamp": "2026-08-02T01:00:00.000Z", "type": "response_item",
            "payload": item("m1"),
        }))
        # Older layout: no ordinal field.
        handle.write(_codex_line({
            "timestamp": "2026-08-02T01:10:00.000Z", "type": "compacted",
            "payload": {"message": "", "replacement_history": [item("r1")],
                        "window_number": 1},
        }))
        handle.write(_codex_line({
            "timestamp": "2026-08-02T02:00:00.000Z", "ordinal": 7,
            "type": "response_item", "payload": item("m2"),
        }))
        # Newer layout: ordinal between timestamp and type.
        handle.write(_codex_line({
            "timestamp": "2026-08-02T02:10:00.000Z", "ordinal": 9,
            "type": "compacted",
            "payload": {"message": "", "window_number": 2,
                        "replacement_history": [item("r1"), item("r2")]},
        }))
        handle.write(_codex_line({
            "timestamp": "2026-08-02T03:00:00.000Z", "ordinal": 11,
            "type": "response_item", "payload": item("m3"),
        }))
    source_bytes = rollout.read_bytes()
    source_lines = source_bytes.splitlines(keepends=True)
    claude_source = next(
        (seeded["home"] / ".claude" / "projects").rglob("sid-parent.jsonl"))

    pack = tmp_path / "trimmed.straypack"
    exported = export_pack(
        pack, cache=seeded["cache"], home=seeded["home"], repo_root=REPO,
    )
    assert exported["ok"] is True
    assert rollout.read_bytes() == source_bytes  # source file untouched

    with zipfile.ZipFile(pack) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        member_lines = archive.read("agents/codex/sid-child.jsonl") \
            .splitlines(keepends=True)
        claude_member = archive.read("agents/claude/sid-parent.jsonl")

    compacted_kept = [line for line in member_lines
                      if json.loads(line).get("type") == "compacted"]
    assert len(compacted_kept) == 1
    assert json.loads(compacted_kept[0])["payload"]["window_number"] == 2
    # Every non-compacted line survives byte-identically, in order.
    assert [line for line in member_lines
            if json.loads(line).get("type") != "compacted"] == \
        [line for line in source_lines
         if json.loads(line).get("type") != "compacted"]
    # Resume reconstruction is equivalent.
    assert _replay_codex(member_lines) == _replay_codex(source_lines)
    # Claude transcripts are packed verbatim.
    assert claude_member == claude_source.read_bytes()
    entry = next(item for item in manifest["agents"] if item["sid"] == "sid-child")
    assert entry["trimmed"]["dropped_records"] == 1
    assert entry["trimmed"]["dropped_compacted"] == 1
    assert "trimmed" not in next(
        item for item in manifest["agents"] if item["sid"] == "sid-parent")

    target = tmp_path / "target"
    imported = import_pack(
        pack, cache=target / "cache", home=target / "home",
        projects_root=target / "code",
    )
    assert imported["ok"] is True
    restored = (target / "home" / ".codex" / "sessions" / "2026" / "08" / "02" /
                "rollout-test-sid-child.jsonl")
    assert restored.read_bytes() == b"".join(member_lines)


def test_export_snapshot_survives_checkpointed_wal_sidecars(tmp_path):
    """A WAL checkpoint removes the -wal/-shm coordination files between
    serve requests; the export reader must still open the store (mode=ro
    intermittently fails then) while writing nothing to it."""
    seeded = _seed_source(tmp_path)
    db = seeded["cache"] / "control-plane.sqlite"
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(db) + suffix)
        if sidecar.exists():
            sidecar.unlink()
    before = db.read_bytes()

    pack = tmp_path / "sidecarless.straypack"
    exported = export_pack(
        pack, cache=seeded["cache"], home=seeded["home"], repo_root=REPO,
    )
    assert exported["ok"] is True
    assert exported["cards"] == 2
    assert db.read_bytes() == before


def test_transcript_cap_keeps_resume_core_and_newest_history(tmp_path):
    """The per-session budget must never cut into the resume core (final
    compacted + tail); older records back-fill newest-first until the cap."""
    seeded = _seed_source(tmp_path)
    rollout = (seeded["home"] / ".codex" / "sessions" / "2026" / "08" / "02" /
               "rollout-test-sid-child.jsonl")

    def item(text: str) -> dict:
        return {"type": "message", "role": "user",
                "content": [{"type": "input_text", "text": text}]}

    filler = "x" * (256 * 1024)
    with rollout.open("ab") as handle:
        for index in range(8):  # ~2MiB of pre-compact history
            handle.write(_codex_line({
                "timestamp": f"2026-08-02T01:00:0{index}.000Z",
                "type": "response_item", "payload": item(f"old-{index}-{filler}"),
            }))
        handle.write(_codex_line({
            "timestamp": "2026-08-02T02:00:00.000Z", "type": "compacted",
            "payload": {"message": "", "window_number": 1,
                        "replacement_history": [item("summary")]},
        }))
        handle.write(_codex_line({
            "timestamp": "2026-08-02T03:00:00.000Z", "type": "response_item",
            "payload": item("tail"),
        }))
    source_lines = rollout.read_bytes().splitlines(keepends=True)

    pack = tmp_path / "capped.straypack"
    exported = export_pack(
        pack, cache=seeded["cache"], home=seeded["home"], repo_root=REPO,
        transcript_cap=1024 * 1024,  # 1MiB: fits core + a few newest records
    )
    assert exported["ok"] is True
    with zipfile.ZipFile(pack) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        member_lines = archive.read("agents/codex/sid-child.jsonl") \
            .splitlines(keepends=True)

    # Resume core intact: session_meta head, the compacted snapshot, the tail.
    assert member_lines[0] == source_lines[0]
    assert member_lines[-1] == source_lines[-1]
    assert member_lines[-2] == source_lines[-2]
    assert _replay_codex(member_lines) == _replay_codex(source_lines)
    # The cap dropped the oldest history and kept the newest below the core.
    kept_texts = b"".join(member_lines)
    assert b"old-0-" not in kept_texts
    assert sum(len(line) for line in member_lines) <= 1024 * 1024 + len(source_lines[-2])
    trimmed = next(item for item in manifest["agents"]
                   if item["sid"] == "sid-child")["trimmed"]
    assert trimmed["dropped_records"] >= 4
    assert trimmed["source_bytes"] == sum(len(line) for line in source_lines)


def test_archived_card_migrates_history_but_not_transcript_or_project(tmp_path):
    """An archived Card's summary and snapshot row travel; its transcript and
    working directory stay behind."""
    seeded = _seed_source(tmp_path)
    closed = seeded["source"] / "closed-project"
    closed.mkdir()
    (closed / "notes.txt").write_text("finished work\n", encoding="utf-8")
    card = seeded["store"].create_card(
        name="closed", agent="codex", cwd=str(closed),
        idempotency_key="closed", launch_token="launch-closed",
    )
    transcript = (seeded["home"] / ".codex" / "sessions" / "2026" / "08" / "03" /
                  "rollout-test-sid-closed.jsonl")
    transcript.parent.mkdir(parents=True)
    transcript.write_text('{"type":"session_meta","id":"sid-closed"}\n',
                          encoding="utf-8")
    seeded["store"].bind_session(
        sid="sid-closed", agent="codex", launch_token="launch-closed",
        transcript_path=str(transcript),
    )
    (seeded["cache"] / "summaries" / "sid-closed.md").write_text(
        "# Closed summary\n", encoding="utf-8")
    seeded["store"].set_work_state(card["card_id"], "archived")

    pack = tmp_path / "archived.straypack"
    exported = export_pack(
        pack, cache=seeded["cache"], home=seeded["home"], repo_root=REPO,
    )
    assert exported["ok"] is True
    assert not any("sid-closed" in warning for warning in exported["warnings"])
    with zipfile.ZipFile(pack) as archive:
        names = archive.namelist()
        manifest = json.loads(archive.read("manifest.json"))
        snapshot = json.loads(archive.read("state/control-plane.json"))
    assert "state/summarys/sid-closed.md" in names
    assert "agents/codex/sid-closed.jsonl" not in names
    assert not any("notes.txt" in name for name in names)
    roots = {
        checkout["source_root"]
        for group in manifest["projects"]["git_repositories"]
        for checkout in group["checkouts"]
    } | {plain["source_root"] for plain in manifest["projects"]["plain_directories"]}
    assert str(closed.resolve()) not in roots
    archived_row = next(row for row in snapshot["cards"]
                        if row["id"] == card["card_id"])
    assert archived_row["work_state"] == "archived"

    target = tmp_path / "target"
    imported = import_pack(
        pack, cache=target / "cache", home=target / "home",
        projects_root=target / "code",
    )
    assert imported["ok"] is True
    target_store = Store(target / "cache" / "control-plane.sqlite")
    assert target_store.card(card["card_id"])["work_state"] == "archived"
    assert (target / "cache" / "summaries" / "sid-closed.md").is_file()


def test_session_bound_to_unknown_card_is_excluded(tmp_path):
    """A dashboard chat panel session has no Card row; packing its transcript
    used to crash import inside the snapshot rewrite card lookup."""
    seeded = _seed_source(tmp_path)
    transcript = (seeded["home"] / ".codex" / "sessions" / "2026" / "08" / "04" /
                  "rollout-test-sid-chat.jsonl")
    transcript.parent.mkdir(parents=True)
    transcript.write_text('{"type":"session_meta","id":"sid-chat"}\n',
                          encoding="utf-8")
    # Legacy writers created chat-panel session rows without a Card row;
    # simulate that historical state with foreign keys off.
    import sqlite3
    raw = sqlite3.connect(seeded["cache"] / "control-plane.sqlite")
    with raw:
        raw.execute(
            "INSERT INTO sessions (sid, card_id, ordinal, agent, source,"
            " transcript_path, started_at)"
            " VALUES ('sid-chat', 'chat::panel', 1, 'codex', 'hook', ?, ?)",
            (str(transcript), "2026-08-04T00:00:00Z"),
        )
    raw.close()

    pack = tmp_path / "chatless.straypack"
    exported = export_pack(
        pack, cache=seeded["cache"], home=seeded["home"], repo_root=REPO,
    )
    assert exported["ok"] is True
    with zipfile.ZipFile(pack) as archive:
        names = archive.namelist()
    assert "agents/codex/sid-chat.jsonl" not in names

    target = tmp_path / "target"
    imported = import_pack(
        pack, cache=target / "cache", home=target / "home",
        projects_root=target / "code",
    )
    assert imported["ok"] is True


def test_export_dry_run_reports_scope_and_sizes_without_writing(tmp_path):
    """--dry-run must answer "what would travel and how big" before any
    multi-gigabyte export is started, while writing nothing at all."""
    seeded = _seed_source(tmp_path)
    tree_before = _tree_hash(seeded["source"], exclude={"cache/control-plane.sqlite-shm"})

    plan = export_plan(
        cache=seeded["cache"], home=seeded["home"], repo_root=REPO,
    )

    assert plan["ok"] is True and plan["dry_run"] is True
    assert plan["cards"]["full"] == 2
    assert plan["cards"]["history_only_archived"] == 0
    project = next(item for item in plan["projects"]
                   if str(seeded["project"]) in item["roots"])
    assert project["kind"] == "git"
    assert project["files_bytes"] > 0
    assert "parent" in project["cards"]
    sids = {item["sid"]: item for item in plan["transcripts"]}
    assert sids["sid-parent"]["kept_bytes"] == sids["sid-parent"]["source_bytes"]
    assert sids["sid-child"]["agent"] == "codex"
    total = plan["estimated_bytes"]["total_uncompressed"]
    assert total >= plan["estimated_bytes"]["projects"] > 0

    # Read-only: no pack file, no source mutation.
    assert not list(tmp_path.glob("*.straypack"))
    assert _tree_hash(seeded["source"], exclude={"cache/control-plane.sqlite-shm"}) == tree_before
