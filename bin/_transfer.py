#!/usr/bin/env python3
"""Create, inspect and restore DD-053 ``.straypack`` archives.

The archive contains logical state and portable files only.  Import is an
explicit offline maintenance operation; the CLI owns the cache lease while it
restores files and commits the control-plane snapshot.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

from _control_plane import ConflictError, SCHEMA_VERSION, Store
from _runtime_identity import source_identity
from _serve_owner import ServeOwnerBusy, acquire as acquire_cache_owner


FORMAT = "straypack"
FORMAT_VERSION = 1
CONFIG_ALLOWLIST = frozenset({"lang", "default_agent", "term_theme"})
SKILL_ROOTS = ("claude", "codex", "agents")


class TransferError(RuntimeError):
    pass


class PackConflictError(TransferError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(
        value, ensure_ascii=False, indent=2, sort_keys=True,
    ) + "\n").encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Pack members include multi-gigabyte agent transcripts.  Every archive
# read/write below must stream in bounded chunks; loading one member whole
# (`read_bytes`/`ZipFile.read`) is a memory-exhaustion bug, not a style choice.
_STREAM_CHUNK = 4 * 1024 * 1024


def _files_equal(left: Path, right: Path) -> bool:
    try:
        if left.stat().st_size != right.stat().st_size:
            return False
    except OSError:
        return False
    with left.open("rb") as first, right.open("rb") as second:
        while True:
            chunk = first.read(_STREAM_CHUNK)
            if chunk != second.read(_STREAM_CHUNK):
                return False
            if not chunk:
                return True


# A codex rollout line is `{"timestamp":...,("ordinal":N,)?"type":...,...}`.
# Match the outer record type exactly; an unrecognized layout fails safe
# (the line is kept, never dropped).
_COMPACTED_PREFIX = re.compile(
    rb'\A\{"timestamp":"[^"]{0,64}"(?:,"ordinal":\d+)?,"type":"compacted",')


def _iter_rollout_lines(source: Path, budget: int) -> Iterable[bytes]:
    """Yield rollout lines whose start offset is below ``budget``.

    A live codex process may append while we read; bounding both trim scan
    passes by the same byte budget makes them see an identical line sequence.
    """
    with source.open("rb") as reader:
        start = 0
        while start < budget:
            line = reader.readline()
            if not line:
                break
            yield line
            start += len(line)


def _run(args: list[str], *, cwd: Path | None = None,
         check: bool = True) -> subprocess.CompletedProcess[bytes]:
    try:
        result = subprocess.run(
            args, cwd=str(cwd) if cwd else None, capture_output=True,
            check=False, timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise TransferError(f"command failed: {' '.join(args)}: {error}") from error
    if check and result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise TransferError(f"command failed: {' '.join(args)}: {detail}")
    return result


def _git_output(root: Path, *args: str) -> str | None:
    result = _run(["git", "-C", str(root), *args], check=False)
    if result.returncode:
        return None
    return result.stdout.decode("utf-8", "replace").strip()


def _safe_member(name: str) -> PurePosixPath:
    if not name or "\\" in name:
        raise TransferError(f"unsafe archive path: {name!r}")
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise TransferError(f"unsafe archive path: {name!r}")
    return path


def _safe_relative(value: Any, *, allow_dot: bool = False) -> PurePosixPath:
    text = str(value or "")
    if allow_dot and text == ".":
        return PurePosixPath()
    return _safe_member(text)


def _safe_leaf(value: Any, section: str) -> str:
    text = str(value or "")
    path = _safe_member(text)
    if len(path.parts) != 1:
        raise TransferError(f"unsafe {section}: {text!r}")
    return text


def _safe_sid(value: Any) -> str:
    sid = str(value or "")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", sid):
        raise TransferError(f"unsafe Session id in archive: {sid!r}")
    return sid


def _validate_manifest_paths(manifest: dict[str, Any]) -> None:
    files = manifest["files"]

    def member(value: Any) -> str:
        name = str(_safe_member(str(value or "")))
        if name not in files:
            raise TransferError(f"manifest references a missing member: {name}")
        return name

    if "state/control-plane.json" not in files:
        raise TransferError("manifest has no control-plane snapshot")
    for item in manifest.get("agents") or []:
        if not isinstance(item, dict):
            raise TransferError("invalid agent entry in manifest")
        _safe_sid(item.get("sid"))
        member(item.get("member"))
        if item.get("storage_relative") is not None:
            _safe_relative(item.get("storage_relative"))
    for item in manifest.get("cache_artifacts") or []:
        if not isinstance(item, dict) or item.get("kind") not in {"session", "summary"}:
            raise TransferError("invalid cache artifact in manifest")
        _safe_sid(item.get("sid"))
        member(item.get("member"))
    for root in manifest.get("skills") or []:
        if not isinstance(root, dict) or root.get("provider") not in SKILL_ROOTS:
            raise TransferError("invalid Skill root in manifest")
        for item in root.get("files") or []:
            if not isinstance(item, dict):
                raise TransferError("invalid Skill file in manifest")
            _safe_relative(item.get("path"))
            member(item.get("member"))
    projects = manifest.get("projects") or {}
    if not isinstance(projects, dict):
        raise TransferError("invalid projects section in manifest")
    for group in projects.get("git_repositories") or []:
        if not isinstance(group, dict):
            raise TransferError("invalid Git repository in manifest")
        _safe_leaf(group.get("id"), "repository id")
        member(group.get("bundle"))
        for checkout in group.get("checkouts") or []:
            if not isinstance(checkout, dict):
                raise TransferError("invalid Git checkout in manifest")
            _safe_leaf(checkout.get("id"), "checkout id")
            _safe_leaf(checkout.get("target_name"), "project target")
            for card in checkout.get("cards") or []:
                if not isinstance(card, dict) or not str(card.get("card_id") or ""):
                    raise TransferError("invalid checkout Card mapping")
                _safe_relative(card.get("cwd_relative"), allow_dot=True)
                if card.get("worktree_relative") is not None:
                    _safe_relative(card.get("worktree_relative"), allow_dot=True)
            for item in checkout.get("files") or []:
                if not isinstance(item, dict):
                    raise TransferError("invalid checkout file")
                _safe_relative(item.get("path"))
                member(item.get("member"))
            for relative in checkout.get("deleted_tracked") or []:
                _safe_relative(relative)
    for plain in projects.get("plain_directories") or []:
        if not isinstance(plain, dict):
            raise TransferError("invalid plain project in manifest")
        _safe_leaf(plain.get("id"), "plain project id")
        _safe_leaf(plain.get("target_name"), "project target")
        for card in plain.get("cards") or []:
            if not isinstance(card, dict) or not str(card.get("card_id") or ""):
                raise TransferError("invalid plain-project Card mapping")
            _safe_relative(card.get("cwd_relative"), allow_dot=True)
            if card.get("worktree_relative") is not None:
                _safe_relative(card.get("worktree_relative"), allow_dot=True)
        for item in plain.get("files") or []:
            if not isinstance(item, dict):
                raise TransferError("invalid plain-project file")
            _safe_relative(item.get("path"))
            member(item.get("member"))


def _iter_files(root: Path) -> Iterable[tuple[Path, Path]]:
    if not root.is_dir():
        return
    for directory, names, files in os.walk(root, followlinks=False):
        directory_path = Path(directory)
        names[:] = sorted(name for name in names
                          if not (directory_path / name).is_symlink())
        for name in sorted(files):
            path = directory_path / name
            if path.is_file() and not path.is_symlink():
                yield path, path.relative_to(root)


def _read_nul(result: subprocess.CompletedProcess[bytes]) -> list[str]:
    return [part.decode("utf-8", "surrogateescape")
            for part in result.stdout.split(b"\0") if part]


class PackWriter:
    def __init__(self, output: Path):
        self.output = output
        self.files: dict[str, dict[str, Any]] = {}
        self._zip: zipfile.ZipFile | None = None

    def __enter__(self) -> "PackWriter":
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self._zip = zipfile.ZipFile(
            self.output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6,
        )
        return self

    def _member_info(self, name: str, mode: int) -> zipfile.ZipInfo:
        member = str(_safe_member(name))
        if member == "manifest.json" or member in self.files:
            raise TransferError(f"duplicate archive member: {member}")
        info = zipfile.ZipInfo(member)
        info.date_time = (1980, 1, 1, 0, 0, 0)
        info.external_attr = (stat.S_IFREG | mode) << 16
        info.compress_type = zipfile.ZIP_DEFLATED
        return info

    def add_bytes(self, name: str, data: bytes, *, mode: int = 0o644) -> None:
        info = self._member_info(name, mode)
        assert self._zip is not None
        self._zip.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
        self.files[info.filename] = {"size": len(data), "sha256": _sha256(data)}

    def add_stream(self, name: str, chunks: Iterable[bytes], *,
                   mode: int = 0o644) -> None:
        # Stream in bounded chunks: a member may be a multi-gigabyte agent
        # transcript, and materializing it whole exhausts memory.
        info = self._member_info(name, mode)
        assert self._zip is not None
        digest = hashlib.sha256()
        size = 0
        with self._zip.open(info, "w", force_zip64=True) as target:
            for chunk in chunks:
                digest.update(chunk)
                size += len(chunk)
                target.write(chunk)
        self.files[info.filename] = {"size": size, "sha256": digest.hexdigest()}

    def add_file(self, name: str, source: Path) -> None:
        def chunks() -> Iterable[bytes]:
            with source.open("rb") as reader:
                while True:
                    chunk = reader.read(_STREAM_CHUNK)
                    if not chunk:
                        break
                    yield chunk

        self.add_stream(name, chunks(), mode=stat.S_IMODE(source.stat().st_mode))

    def finish(self, manifest: dict[str, Any]) -> None:
        manifest["files"] = dict(sorted(self.files.items()))
        info = zipfile.ZipInfo("manifest.json")
        info.date_time = (1980, 1, 1, 0, 0, 0)
        info.external_attr = (stat.S_IFREG | 0o644) << 16
        assert self._zip is not None
        self._zip.writestr(info, _json_bytes(manifest),
                           compress_type=zipfile.ZIP_DEFLATED)

    def __exit__(self, exc_type, exc, traceback) -> None:
        assert self._zip is not None
        self._zip.close()
        if exc_type is not None:
            self.output.unlink(missing_ok=True)


def _git_root(cwd: Path) -> Path | None:
    value = _git_output(cwd, "rev-parse", "--show-toplevel")
    return Path(value).resolve() if value else None


def _common_git_dir(root: Path) -> Path:
    value = _git_output(root, "rev-parse", "--git-common-dir") or ".git"
    path = Path(value)
    return (root / path).resolve() if not path.is_absolute() else path.resolve()


def _safe_slug(value: str, fallback: str) -> str:
    cleaned = "".join(char if char.isalnum() or char in "._-" else "-"
                      for char in value).strip(".-")
    return cleaned or fallback


def _card_scopes(snapshot: dict[str, Any]) -> tuple[set[str], set[str]]:
    """Split non-deleted Cards into full-migration and history-only scope.

    An archived Card migrates its history (snapshot row, cached session
    summary) but not its transcript or working directory: closed work only
    needs to stay readable on the new machine.  A deleted Card is an
    irreversible tombstone and contributes nothing.  Active and snoozed
    Cards migrate in full.
    """
    full: set[str] = set()
    history: set[str] = set()
    for card in snapshot["cards"]:
        if card.get("deleted_at"):
            continue
        card_id = str(card["id"])
        if str(card.get("work_state") or "active") == "archived":
            history.add(card_id)
        else:
            full.add(card_id)
    return full, history


def _discover_projects(snapshot: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return Git common-repo groups and plain directory entries."""
    git_roots: dict[Path, dict[str, Any]] = {}
    plain_roots: dict[Path, dict[str, Any]] = {}
    full_scope, _ = _card_scopes(snapshot)
    for card in snapshot["cards"]:
        # Only Cards in full migration scope pull their working directory
        # into the pack: a deleted Card is a tombstone (its stale cwd — for
        # example a user's home directory — must not be bundled) and an
        # archived Card migrates history only.
        if str(card["id"]) not in full_scope:
            continue
        cwd_text = str(card.get("cwd") or "")
        if not cwd_text:
            continue
        cwd = Path(cwd_text).expanduser().resolve()
        if not cwd.is_dir():
            continue
        root = _git_root(cwd)
        if root:
            item = git_roots.setdefault(root, {
                "source_root": str(root), "cards": [],
            })
            card_mapping = {
                "card_id": card["id"],
                "cwd_relative": os.path.relpath(cwd, root),
                "worktree_relative": None,
            }
            worktree_text = str(card.get("worktree") or "")
            if worktree_text:
                worktree = Path(worktree_text).expanduser().resolve()
                try:
                    card_mapping["worktree_relative"] = str(worktree.relative_to(root)) or "."
                except ValueError:
                    pass
            item["cards"].append(card_mapping)
        else:
            item = plain_roots.setdefault(cwd, {
                "source_root": str(cwd), "cards": [],
            })
            item["cards"].append({
                "card_id": card["id"], "cwd_relative": ".",
                "worktree_relative": "." if card.get("worktree") else None,
            })

    common: dict[Path, list[dict[str, Any]]] = {}
    for root, checkout in git_roots.items():
        common.setdefault(_common_git_dir(root), []).append(checkout)
    groups: list[dict[str, Any]] = []
    for index, (common_dir, checkouts) in enumerate(sorted(common.items(), key=lambda x: str(x[0]))):
        ordered = sorted(
            checkouts,
            key=lambda value: (not (Path(value["source_root"]) / ".git").is_dir(),
                               value["source_root"]),
        )
        group_id = f"repo-{index + 1}"
        groups.append({
            "id": group_id,
            "source_common_dir": str(common_dir),
            "bundle": f"projects/{group_id}/repository.bundle",
            "checkouts": ordered,
        })
    plains = [plain_roots[key] for key in sorted(plain_roots, key=str)]
    return groups, plains


def _checkout_changes(root: Path) -> tuple[list[str], list[str]]:
    """Return (files to pack, tracked files deleted vs HEAD) for a checkout.

    The bundle clone already restores every clean tracked file, so the pack
    carries only content that differs from HEAD: staged and unstaged changes
    plus untracked non-ignored files.  Deletions are diffed against HEAD so
    a staged ``git rm`` is honored too (``ls-files --deleted`` only saw
    unstaged deletions and let import resurrect the file).
    """
    changed = _read_nul(_run(
        ["git", "-C", str(root), "diff", "-z", "--name-only", "--no-renames",
         "--diff-filter=ACMT", "HEAD"]))
    untracked = _read_nul(_run(
        ["git", "-C", str(root), "ls-files", "-z", "--others",
         "--exclude-standard"]))
    deleted = _read_nul(_run(
        ["git", "-C", str(root), "diff", "-z", "--name-only", "--no-renames",
         "--diff-filter=D", "HEAD"]))
    seen: set[str] = set()
    ordered: list[str] = []
    for relative in changed + untracked:
        if relative not in seen:
            seen.add(relative)
            ordered.append(relative)
    return ordered, deleted


def _add_projects(writer: PackWriter, snapshot: dict[str, Any],
                  warnings: list[str]) -> dict[str, Any]:
    full_scope, _ = _card_scopes(snapshot)
    for card in snapshot["cards"]:
        if str(card["id"]) not in full_scope:
            continue
        cwd = str(card.get("cwd") or "")
        if cwd and not Path(cwd).expanduser().is_dir():
            warnings.append(f"Card project directory not found: {cwd}")
    groups, plains = _discover_projects(snapshot)
    used_names: set[str] = set()

    def destination_name(source: str, fallback: str) -> str:
        base = _safe_slug(Path(source).name, fallback)
        candidate = base
        suffix = 2
        while candidate in used_names:
            candidate = f"{base}-{suffix}"
            suffix += 1
        used_names.add(candidate)
        return candidate

    with tempfile.TemporaryDirectory(prefix="stray-export-") as temporary:
        temp = Path(temporary)
        retained_groups = []
        for group in groups:
            first = Path(group["checkouts"][0]["source_root"])
            bundle = temp / f"{group['id']}.bundle"
            result = _run(
                ["git", "-C", str(first), "bundle", "create", str(bundle), "--all"],
                check=False,
            )
            if result.returncode or not bundle.is_file():
                warnings.append(
                    f"Git repository has no exportable refs; restored as files only: {first}"
                )
                for checkout in group["checkouts"]:
                    plains.append({**checkout, "exclude_git": True})
                continue
            writer.add_file(group["bundle"], bundle)
            for checkout_index, checkout in enumerate(group["checkouts"]):
                root = Path(checkout["source_root"])
                checkout_id = f"checkout-{checkout_index + 1}"
                checkout["id"] = checkout_id
                checkout["target_name"] = destination_name(str(root), checkout_id)
                checkout["branch"] = _git_output(root, "symbolic-ref", "--quiet", "--short", "HEAD")
                checkout["head"] = _git_output(root, "rev-parse", "HEAD")
                checkout["is_main"] = (root / ".git").is_dir()
                changed, deleted = _checkout_changes(root)
                files = []
                for relative in changed:
                    source = root / relative
                    if not source.is_file() or source.is_symlink():
                        continue
                    if source.resolve() == writer.output:
                        continue
                    member = f"projects/{group['id']}/{checkout_id}/files/{PurePosixPath(relative)}"
                    writer.add_file(member, source)
                    files.append({
                        "path": relative,
                        "member": member,
                        "mode": stat.S_IMODE(source.stat().st_mode),
                    })
                checkout["files"] = files
                checkout["deleted_tracked"] = deleted
            retained_groups.append(group)

        plain_entries = []
        for index, plain in enumerate(plains):
            root = Path(plain["source_root"])
            plain_id = f"plain-{index + 1}"
            plain["id"] = plain_id
            plain["target_name"] = destination_name(str(root), plain_id)
            plain["files"] = []
            total_size = 0
            for source, relative in _iter_files(root):
                if source.resolve() == writer.output:
                    continue
                if plain.get("exclude_git") and relative.parts[0] == ".git":
                    continue
                member = f"projects/{plain_id}/files/{PurePosixPath(relative.as_posix())}"
                writer.add_file(member, source)
                size = source.stat().st_size
                total_size += size
                plain["files"].append({
                    "path": relative.as_posix(), "member": member,
                    "mode": stat.S_IMODE(source.stat().st_mode),
                })
            plain["size"] = total_size
            plain_entries.append(plain)
    return {"git_repositories": retained_groups, "plain_directories": plain_entries}


def _find_transcript(session: dict[str, Any], home: Path) -> Path | None:
    explicit = Path(str(session.get("transcript_path") or "")).expanduser()
    if str(explicit) != "." and explicit.is_file():
        return explicit.resolve()
    sid = str(session["sid"])
    agent = str(session.get("agent") or "claude")
    if agent == "codex":
        matches = list((home / ".codex" / "sessions").glob(f"**/rollout-*-{sid}.jsonl"))
    else:
        matches = [path for path in (home / ".claude" / "projects").glob(f"*/{sid}.jsonl")
                   if "subagents" not in path.parts]
    return matches[0].resolve() if len(matches) == 1 else None


# Per-session transcript budget: the resume core is always kept even when it
# exceeds the cap; older history back-fills newest-first within the budget.
TRANSCRIPT_CAP_DEFAULT = 64 * 1024 * 1024


def _plan_codex_trim(source: Path, cap: int) -> dict[str, Any]:
    """Scan a codex rollout and decide which records the pack member keeps.

    Keeps, in original order: the first record (``session_meta``), the final
    ``compacted`` snapshot and every record after it (the resume core, kept
    even above the cap), then older records back-filled newest-first while
    the cap allows — never a superseded ``compacted`` snapshot.
    """
    budget = source.stat().st_size
    sizes: list[int] = []
    compacted: list[int] = []
    for index, line in enumerate(_iter_rollout_lines(source, budget)):
        sizes.append(len(line))
        if _COMPACTED_PREFIX.match(line):
            compacted.append(index)
    total = len(sizes)
    superseded = set(compacted[:-1])
    core_start = compacted[-1] if compacted else total
    keep: set[int] = set()
    spent = 0
    if total:
        keep.add(0)
        spent += sizes[0]
    for index in range(core_start, total):
        if index not in keep:
            keep.add(index)
            spent += sizes[index]
    for index in range(core_start - 1, 0, -1):
        if index in superseded or index in keep:
            continue
        if spent + sizes[index] > cap:
            break
        keep.add(index)
        spent += sizes[index]
    return {
        "budget": budget, "keep": keep, "kept_bytes": spent,
        "total_records": total,
        "dropped_records": total - len(keep),
        "dropped_compacted": len(superseded - keep),
    }


def _add_trimmed_codex_rollout(writer: PackWriter, member: str, source: Path,
                               cap: int) -> dict[str, int]:
    """Pack a codex rollout trimmed to the resume core plus recent history.

    Codex appends its full replacement history as one ``compacted`` record on
    every context compaction, so a long-lived session's rollout is dominated
    by dead intermediate snapshots (a real card reached 14GB at 95%
    ``compacted``).  Resume reconstruction uses only the final snapshot
    (self-contained ``payload.replacement_history``) plus the records after
    it; card summaries live in the cache artifacts.  See ``_plan_codex_trim``
    for the exact keep policy.  The source file on disk is never modified;
    only the pack member is trimmed.
    """
    plan = _plan_codex_trim(source, cap)
    if not plan["dropped_records"]:
        writer.add_file(member, source)
        return {}
    keep = plan["keep"]
    writer.add_stream(
        member,
        (line for index, line in enumerate(_iter_rollout_lines(source, plan["budget"]))
         if index in keep),
        mode=stat.S_IMODE(source.stat().st_mode),
    )
    return {
        "dropped_records": plan["dropped_records"],
        "dropped_compacted": plan["dropped_compacted"],
        "source_bytes": plan["budget"],
        "kept_bytes": plan["kept_bytes"],
    }


def _add_agents(writer: PackWriter, snapshot: dict[str, Any], home: Path,
                warnings: list[str], *,
                transcript_cap: int = TRANSCRIPT_CAP_DEFAULT) -> list[dict[str, Any]]:
    full_scope, _ = _card_scopes(snapshot)
    agents = []
    for session in snapshot["sessions"]:
        # Only full-scope Cards ship transcripts.  Archived Cards migrate
        # card history via the snapshot and cache artifacts; sessions bound
        # to deleted or unknown Cards (for example dashboard chat panels)
        # are machine-local and have no Card to resume against.
        if str(session.get("card_id") or "") not in full_scope:
            continue
        source = _find_transcript(session, home)
        if not source:
            warnings.append(f"Transcript not found: {session['agent']} / {session['sid']}")
            continue
        agent = _safe_slug(str(session.get("agent") or "claude"), "agent")
        sid = _safe_slug(str(session["sid"]), "session")
        member = f"agents/{agent}/{sid}.jsonl"
        entry = {
            "sid": session["sid"], "agent": session.get("agent") or "claude",
            "member": member,
            "storage_relative": (
                source.relative_to(home / ".codex" / "sessions").as_posix()
                if agent == "codex" and source.is_relative_to(home / ".codex" / "sessions")
                else None
            ),
            "resume_status": "unverified",
        }
        if agent == "codex":
            trimmed = _add_trimmed_codex_rollout(
                writer, member, source, transcript_cap)
            if trimmed:
                entry["trimmed"] = trimmed
        else:
            writer.add_file(member, source)
        agents.append(entry)
    return agents


def _add_cache_artifacts(writer: PackWriter, snapshot: dict[str, Any],
                         cache: Path) -> list[dict[str, Any]]:
    full_scope, history_scope = _card_scopes(snapshot)
    allowed = full_scope | history_scope
    artifacts = []
    for session in snapshot["sessions"]:
        # Archived Cards keep their cached summary/session artifacts — that
        # is exactly the card history that must migrate; deleted or unknown
        # Cards contribute nothing.
        if str(session.get("card_id") or "") not in allowed:
            continue
        sid = str(session["sid"])
        for kind, suffix in (("session", ".json"), ("summary", ".md")):
            source = cache / ("sessions" if kind == "session" else "summaries") / f"{sid}{suffix}"
            if not source.is_file():
                continue
            member = f"state/{kind}s/{_safe_slug(sid, 'session')}{suffix}"
            writer.add_file(member, source)
            artifacts.append({"sid": sid, "kind": kind, "member": member})
    return artifacts


def _add_skills(writer: PackWriter, home: Path) -> list[dict[str, Any]]:
    roots = []
    for provider in SKILL_ROOTS:
        root = home / f".{provider}" / "skills"
        if not root.is_dir():
            continue
        files = []
        for source, relative in _iter_files(root):
            if provider == "codex" and relative.parts and relative.parts[0] == ".system":
                continue
            member = f"skills/{provider}/{PurePosixPath(relative.as_posix())}"
            writer.add_file(member, source)
            files.append({"path": relative.as_posix(), "member": member,
                          "mode": stat.S_IMODE(source.stat().st_mode)})
        if files:
            roots.append({"provider": provider, "files": files})
    return roots


def _portable_config(cache: Path) -> dict[str, Any]:
    try:
        config = json.loads((cache / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(config, dict):
        return {}
    return {key: config[key] for key in CONFIG_ALLOWLIST if key in config}


def _tree_bytes(root: Path) -> int:
    total = 0
    for path, _relative in _iter_files(root):
        try:
            total += path.stat().st_size
        except OSError:
            continue
    return total


def export_plan(*, cache: Path, home: Path, repo_root: Path,
                transcript_cap: int = TRANSCRIPT_CAP_DEFAULT) -> dict[str, Any]:
    """Dry-run of ``export_pack``: report what would travel and how big it is.

    Read-only: no pack, no cache mutation, no bundle creation.  Sizes are
    uncompressed estimates; the final ``.straypack`` is smaller (deflate).
    """
    store = Store(cache / "control-plane.sqlite")
    snapshot = store.portable_snapshot()
    full_scope, history_scope = _card_scopes(snapshot)
    warnings: list[str] = []
    card_names = {str(card["id"]): str(card.get("name") or "")
                  for card in snapshot["cards"]}

    transcripts = []
    transcripts_bytes = 0
    for session in snapshot["sessions"]:
        card_id = str(session.get("card_id") or "")
        if card_id not in full_scope:
            continue
        source = _find_transcript(session, home)
        if not source:
            warnings.append(f"Transcript not found: {session['agent']} / {session['sid']}")
            continue
        agent = str(session.get("agent") or "claude")
        source_bytes = source.stat().st_size
        if agent == "codex":
            plan = _plan_codex_trim(source, transcript_cap)
            kept = plan["kept_bytes"]
            entry = {
                "sid": session["sid"], "agent": agent,
                "card": card_names.get(card_id, ""),
                "source_bytes": source_bytes, "kept_bytes": kept,
                "dropped_records": plan["dropped_records"],
            }
        else:
            kept = source_bytes
            entry = {
                "sid": session["sid"], "agent": agent,
                "card": card_names.get(card_id, ""),
                "source_bytes": source_bytes, "kept_bytes": kept,
            }
        transcripts_bytes += kept
        transcripts.append(entry)
    transcripts.sort(key=lambda item: -item["kept_bytes"])

    groups, plains = _discover_projects(snapshot)
    projects = []
    projects_bytes = 0
    for group in groups:
        first = Path(group["checkouts"][0]["source_root"])
        bundle_estimate = 0
        counts = _git_output(first, "count-objects", "-v") or ""
        for line in counts.splitlines():
            key, _, value = line.partition(":")
            if key.strip() in ("size", "size-pack"):
                try:
                    bundle_estimate += int(value.strip()) * 1024
                except ValueError:
                    pass
        files_bytes = 0
        for checkout in group["checkouts"]:
            root = Path(checkout["source_root"])
            changed, _deleted = _checkout_changes(root)
            for relative in changed:
                source = root / relative
                try:
                    if source.is_file() and not source.is_symlink():
                        files_bytes += source.stat().st_size
                except OSError:
                    continue
        cards = [card_names.get(str(card["card_id"]), "")
                 for checkout in group["checkouts"]
                 for card in checkout["cards"]]
        projects_bytes += bundle_estimate + files_bytes
        projects.append({
            "kind": "git",
            "roots": [checkout["source_root"] for checkout in group["checkouts"]],
            "cards": cards,
            "bundle_estimate_bytes": bundle_estimate,
            "files_bytes": files_bytes,
        })
    for plain in plains:
        root = Path(plain["source_root"])
        files_bytes = _tree_bytes(root)
        projects_bytes += files_bytes
        projects.append({
            "kind": "plain", "roots": [plain["source_root"]],
            "cards": [card_names.get(str(card["card_id"]), "")
                      for card in plain["cards"]],
            "bundle_estimate_bytes": 0, "files_bytes": files_bytes,
        })
    projects.sort(key=lambda item: -(item["bundle_estimate_bytes"] + item["files_bytes"]))

    artifacts_bytes = 0
    allowed = full_scope | history_scope
    for session in snapshot["sessions"]:
        if str(session.get("card_id") or "") not in allowed:
            continue
        sid = str(session["sid"])
        for kind in ("sessions", "summaries"):
            suffix = ".json" if kind == "sessions" else ".md"
            source = cache / kind / f"{sid}{suffix}"
            if source.is_file():
                artifacts_bytes += source.stat().st_size

    skills_bytes = 0
    for provider in SKILL_ROOTS:
        root = home / f".{provider}" / "skills"
        if root.is_dir():
            skills_bytes += _tree_bytes(root)

    return {
        "ok": True,
        "dry_run": True,
        "transcript_cap_bytes": transcript_cap,
        "cards": {
            "full": len(full_scope),
            "history_only_archived": len(history_scope),
            "deleted_tombstones": sum(
                1 for card in snapshot["cards"] if card.get("deleted_at")),
        },
        "projects": projects,
        "transcripts": transcripts,
        "estimated_bytes": {
            "projects": projects_bytes,
            "transcripts": transcripts_bytes,
            "cache_artifacts": artifacts_bytes,
            "skills": skills_bytes,
            "total_uncompressed": (projects_bytes + transcripts_bytes
                                   + artifacts_bytes + skills_bytes),
        },
        "warnings": warnings,
    }


def export_pack(output: Path, *, cache: Path, home: Path,
                repo_root: Path,
                transcript_cap: int = TRANSCRIPT_CAP_DEFAULT) -> dict[str, Any]:
    output = output.expanduser().resolve()
    if output.suffix != ".straypack":
        output = output.with_suffix(output.suffix + ".straypack")
    if output.exists():
        raise TransferError(f"output already exists: {output}")
    store = Store(cache / "control-plane.sqlite")
    snapshot = store.portable_snapshot()
    warnings: list[str] = []
    known_cards = {str(card["id"]) for card in snapshot["cards"]}
    orphan_sessions = [
        session for session in snapshot["sessions"]
        if str(session.get("card_id") or "") not in known_cards
    ]
    if orphan_sessions:
        # Legacy chat-panel rows reference no Card; they are machine-local
        # and would fail the import validation ("missing Card for Session").
        snapshot["sessions"] = [
            session for session in snapshot["sessions"]
            if str(session.get("card_id") or "") in known_cards
        ]
        warnings.append(
            f"Skipped {len(orphan_sessions)} session(s) without a Card "
            "(machine-local chat panels)")
    export_id = str(uuid.uuid4())
    manifest: dict[str, Any] = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "export_id": export_id,
        "exported_at": _now(),
        "source": {
            "hostname": socket.gethostname(),
            "stray_build": source_identity(repo_root).get("source_digest"),
            "control_plane_schema": snapshot["control_plane_schema"],
        },
        "sections": ["state", "agents", "skills", "projects"],
    }
    with PackWriter(output) as writer:
        writer.add_bytes("state/control-plane.json", _json_bytes(snapshot))
        config = _portable_config(cache)
        if config:
            writer.add_bytes("state/config.json", _json_bytes(config))
        manifest["cache_artifacts"] = _add_cache_artifacts(writer, snapshot, cache)
        manifest["agents"] = _add_agents(writer, snapshot, home, warnings,
                                         transcript_cap=transcript_cap)
        manifest["skills"] = _add_skills(writer, home)
        manifest["projects"] = _add_projects(writer, snapshot, warnings)
        manifest["warnings"] = warnings
        writer.finish(manifest)
    return {
        "ok": True, "path": str(output), "export_id": export_id,
        "cards": len(snapshot["cards"]), "sessions": len(snapshot["sessions"]),
        "projects": sum(len(group["checkouts"])
                        for group in manifest["projects"]["git_repositories"])
                    + len(manifest["projects"]["plain_directories"]),
        "skills": sum(len(root["files"]) for root in manifest["skills"]),
        "warnings": warnings,
    }


def _load_and_verify(pack: Path, staging: Path) -> dict[str, Any]:
    try:
        archive = zipfile.ZipFile(pack, "r")
    except (OSError, zipfile.BadZipFile) as error:
        raise TransferError(f"invalid straypack: {error}") from error
    with archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or "manifest.json" not in names:
            raise TransferError("invalid straypack member list")
        for name in names:
            _safe_member(name)
        expanded_size = sum(info.file_size for info in archive.infolist())
        if expanded_size > max(0, shutil.disk_usage(staging).free - 64 * 1024 * 1024):
            raise TransferError("not enough staging space to verify straypack")
        try:
            manifest = json.loads(archive.read("manifest.json"))
        except (KeyError, ValueError, UnicodeDecodeError, zipfile.BadZipFile, OSError) as error:
            raise TransferError("invalid manifest.json") from error
        if (manifest.get("format") != FORMAT
                or int(manifest.get("format_version") or 0) != FORMAT_VERSION):
            raise TransferError("unsupported straypack format")
        files = manifest.get("files")
        if not isinstance(files, dict) or set(files) != set(names) - {"manifest.json"}:
            raise TransferError("manifest file inventory does not match archive")
        for name, expected in files.items():
            digest = hashlib.sha256()
            size = 0
            target = staging.joinpath(*PurePosixPath(name).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with archive.open(name) as reader, target.open("wb") as out:
                    while True:
                        chunk = reader.read(_STREAM_CHUNK)
                        if not chunk:
                            break
                        digest.update(chunk)
                        size += len(chunk)
                        out.write(chunk)
            except (KeyError, zipfile.BadZipFile, OSError) as error:
                raise TransferError(f"cannot read archive member: {name}") from error
            if (not isinstance(expected, dict)
                    or int(expected.get("size", -1)) != size
                    or expected.get("sha256") != digest.hexdigest()):
                raise TransferError(f"archive hash mismatch: {name}")
            mode = (archive.getinfo(name).external_attr >> 16) & 0o777
            if mode:
                target.chmod(mode)
        _validate_manifest_paths(manifest)
    return manifest


def _nearest_existing(path: Path) -> Path:
    current = path
    while not current.exists() and current != current.parent:
        current = current.parent
    return current


def _ensure_target_space(manifest: dict[str, Any], *targets: Path) -> None:
    required = sum(int(value.get("size") or 0)
                   for value in (manifest.get("files") or {}).values())
    # Git clone and SQLite need some headroom beyond the packed portable files.
    required = int(required * 1.25) + 32 * 1024 * 1024
    volumes: dict[int, tuple[Path, int]] = {}
    for target in targets:
        existing = _nearest_existing(target)
        stat_result = existing.stat()
        volumes.setdefault(stat_result.st_dev, (existing, shutil.disk_usage(existing).free))
    for path, free in volumes.values():
        if free < required:
            raise TransferError(
                f"not enough target space near {path}: need about {required} bytes")


def inspect_pack(pack: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="stray-inspect-") as temporary:
        manifest = _load_and_verify(pack.expanduser().resolve(), Path(temporary))
    return {
        "ok": True,
        "format": manifest["format"],
        "format_version": manifest["format_version"],
        "export_id": manifest.get("export_id"),
        "exported_at": manifest.get("exported_at"),
        "source": manifest.get("source") or {},
        "sections": manifest.get("sections") or [],
        "files": len(manifest.get("files") or {}),
        "warnings": manifest.get("warnings") or [],
    }


def _target_transcript(agent: str, sid: str, cwd: str, home: Path,
                       entry: dict[str, Any]) -> Path:
    sid = _safe_sid(sid)
    if agent == "codex":
        relative = entry.get("storage_relative")
        if relative:
            return home / ".codex" / "sessions" / Path(*_safe_relative(relative).parts)
        now = datetime.now(timezone.utc)
        return (home / ".codex" / "sessions" / f"{now:%Y}" / f"{now:%m}" /
                f"{now:%d}" / f"rollout-imported-{sid}.jsonl")
    project_key = str(Path(cwd).resolve()).replace("/", "-")
    return home / ".claude" / "projects" / project_key / f"{sid}.jsonl"


def _copy_checked(source: Path, target: Path, *, mode: int | None = None) -> bool:
    # Stream-copy: a transcript member may be multiple gigabytes.
    if target.exists():
        if not target.is_file() or not _files_equal(source, target):
            raise PackConflictError(f"target file conflict: {target}")
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.stray-import-{os.getpid()}")
    shutil.copyfile(source, temporary)
    if mode is not None:
        temporary.chmod(mode)
    temporary.replace(target)
    return True


def _write_checked(data: bytes, target: Path, *, mode: int | None = None) -> bool:
    if target.exists():
        if not target.is_file() or target.read_bytes() != data:
            raise PackConflictError(f"target file conflict: {target}")
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.stray-import-{os.getpid()}")
    temporary.write_bytes(data)
    if mode is not None:
        temporary.chmod(mode)
    temporary.replace(target)
    return True


def _preflight_target_file(source: Path, target: Path) -> None:
    if target.exists() and (not target.is_file() or not _files_equal(source, target)):
        raise PackConflictError(f"target file conflict: {target}")


def _cache_artifact_bytes(item: dict[str, Any], staging: Path,
                          snapshot: dict[str, Any]) -> bytes:
    source = staging / item["member"]
    if item["kind"] != "session":
        return source.read_bytes()
    sid = str(item["sid"])
    try:
        cached = json.loads(source.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as error:
        raise TransferError(f"invalid cached Session JSON: {sid}") from error
    sessions = {str(value["sid"]): value for value in snapshot["sessions"]}
    cards = {str(value["id"]): value for value in snapshot["cards"]}
    session = sessions.get(sid)
    if session and isinstance(cached, dict):
        cached["source_file"] = session.get("transcript_path") or ""
        card = cards.get(str(session.get("card_id")))
        if card:
            cached["cwd"] = card.get("cwd") or ""
    return _json_bytes(cached)


def _target_project_paths(projects: dict[str, Any], projects_root: Path) -> dict[str, Path]:
    paths: dict[str, Path] = {}
    for group in projects.get("git_repositories") or []:
        for checkout in group.get("checkouts") or []:
            paths[f"git:{group['id']}:{checkout['id']}"] = projects_root / checkout["target_name"]
    for plain in projects.get("plain_directories") or []:
        paths[f"plain:{plain['id']}"] = projects_root / plain["target_name"]
    return paths


def _card_path_map(projects: dict[str, Any],
                   targets: dict[str, Path]) -> dict[str, dict[str, str | None]]:
    paths: dict[str, dict[str, str | None]] = {}

    def mapped(target: Path, card: dict[str, Any]) -> dict[str, str | None]:
        worktree_relative = card.get("worktree_relative")
        return {
            "cwd": str((target / card["cwd_relative"]).resolve()),
            "worktree": (str((target / worktree_relative).resolve())
                         if worktree_relative is not None else None),
        }

    for group in projects.get("git_repositories") or []:
        for checkout in group.get("checkouts") or []:
            target = targets[f"git:{group['id']}:{checkout['id']}"]
            for card in checkout.get("cards") or []:
                paths[str(card["card_id"])] = mapped(target, card)
    for plain in projects.get("plain_directories") or []:
        target = targets[f"plain:{plain['id']}"]
        for card in plain.get("cards") or []:
            paths[str(card["card_id"])] = mapped(target, card)
    return paths


def _rewrite_snapshot(snapshot: dict[str, Any], manifest: dict[str, Any],
                      projects_root: Path, home: Path) -> tuple[dict[str, Any], dict[str, Path]]:
    # Round-trip through JSON so callers never mutate the staged source object.
    snapshot = json.loads(json.dumps(snapshot))
    targets = _target_project_paths(manifest.get("projects") or {}, projects_root)
    card_paths = _card_path_map(manifest.get("projects") or {}, targets)
    for card in snapshot["cards"]:
        if card["id"] in card_paths:
            mapped = card_paths[card["id"]]
            card["cwd"] = mapped["cwd"]
            if card.get("worktree"):
                card["worktree"] = mapped["worktree"] or mapped["cwd"]
    agent_entries = {str(item["sid"]): item for item in manifest.get("agents") or []}
    transcript_targets: dict[str, Path] = {}
    card_by_id = {card["id"]: card for card in snapshot["cards"]}
    for session in snapshot["sessions"]:
        sid = str(session["sid"])
        if sid not in agent_entries:
            # No transcript member travelled (archived-card history, or the
            # source file was missing at export).  Keep the original path:
            # the current Conversation's canonical upstream identity is
            # derived from it and import validation requires a durable
            # Session alias.  On the target machine the stale path simply
            # does not exist, exactly like a missing project directory.
            continue
        card = card_by_id[session["card_id"]]
        target = _target_transcript(
            str(session.get("agent") or "claude"), sid,
            str(card.get("cwd") or ""), home, agent_entries[sid],
        )
        transcript_targets[sid] = target
        session["transcript_path"] = str(target)
    return snapshot, transcript_targets


def _preflight_files(manifest: dict[str, Any], staging: Path, cache: Path,
                     home: Path, projects_root: Path,
                     transcript_targets: dict[str, Path],
                     snapshot: dict[str, Any]) -> None:
    targets = _target_project_paths(manifest.get("projects") or {}, projects_root)
    for target in targets.values():
        if target.exists():
            raise PackConflictError(f"project target already exists: {target}")
    for root in manifest.get("skills") or []:
        skill_root = home / f".{root['provider']}" / "skills"
        for item in root.get("files") or []:
            _preflight_target_file(staging / item["member"], skill_root / item["path"])
    for item in manifest.get("agents") or []:
        sid = str(item["sid"])
        if sid in transcript_targets:
            _preflight_target_file(staging / item["member"], transcript_targets[sid])
    for item in manifest.get("cache_artifacts") or []:
        suffix = ".json" if item["kind"] == "session" else ".md"
        directory = "sessions" if item["kind"] == "session" else "summaries"
        target = cache / directory / f"{item['sid']}{suffix}"
        data = _cache_artifact_bytes(item, staging, snapshot)
        if target.exists() and (not target.is_file() or target.read_bytes() != data):
            raise PackConflictError(f"cache artifact conflict: {target}")
    config_path = staging / "state" / "config.json"
    if config_path.exists():
        incoming = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(incoming, dict) or any(key not in CONFIG_ALLOWLIST for key in incoming):
            raise TransferError("portable config contains non-allowlisted keys")
        try:
            current = json.loads((cache / "config.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            current = {}
        except ValueError as error:
            raise PackConflictError("target config.json is invalid") from error
        for key, value in incoming.items():
            if key in current and current[key] != value:
                raise PackConflictError(f"config conflict: {key}")


def _restore_projects(manifest: dict[str, Any], staging: Path,
                      projects_root: Path) -> int:
    projects = manifest.get("projects") or {}
    targets = _target_project_paths(projects, projects_root)
    restored = 0
    projects_root.mkdir(parents=True, exist_ok=True)
    for group in projects.get("git_repositories") or []:
        checkouts = list(group.get("checkouts") or [])
        if not checkouts:
            continue
        main = next((item for item in checkouts if item.get("is_main")), checkouts[0])
        main_target = targets[f"git:{group['id']}:{main['id']}"]
        _run(["git", "clone", str(staging / group["bundle"]), str(main_target)])
        if main.get("branch"):
            _run(["git", "-C", str(main_target), "checkout", str(main["branch"])])
        elif main.get("head"):
            _run(["git", "-C", str(main_target), "checkout", "--detach", str(main["head"])])
        ordered = [main] + [item for item in checkouts if item is not main]
        for checkout in ordered:
            target = targets[f"git:{group['id']}:{checkout['id']}"]
            if checkout is not main:
                if checkout.get("branch"):
                    branch = str(checkout["branch"])
                    if _git_output(main_target, "rev-parse", "--verify",
                                   f"refs/heads/{branch}") is None:
                        remote_ref = f"refs/remotes/origin/{branch}"
                        if _git_output(main_target, "rev-parse", "--verify",
                                       remote_ref) is None:
                            raise TransferError(
                                f"bundle is missing worktree branch: {branch}")
                        _run(["git", "-C", str(main_target), "branch", branch, remote_ref])
                    _run(["git", "-C", str(main_target), "worktree", "add",
                          str(target), branch])
                else:
                    _run(["git", "-C", str(main_target), "worktree", "add", "--detach",
                          str(target), str(checkout.get("head") or "HEAD")])
            for item in checkout.get("files") or []:
                source = staging / item["member"]
                destination = target / item["path"]
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, destination)
                destination.chmod(int(item.get("mode") or 0o644))
            for relative in checkout.get("deleted_tracked") or []:
                deleted = target / relative
                if deleted.is_file() or deleted.is_symlink():
                    deleted.unlink()
            for card in checkout.get("cards") or []:
                (target / card["cwd_relative"]).mkdir(parents=True, exist_ok=True)
            restored += 1
    for plain in projects.get("plain_directories") or []:
        target = targets[f"plain:{plain['id']}"]
        target.mkdir(parents=True, exist_ok=False)
        for item in plain.get("files") or []:
            source = staging / item["member"]
            destination = target / item["path"]
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
            destination.chmod(int(item.get("mode") or 0o644))
        for card in plain.get("cards") or []:
            (target / card["cwd_relative"]).mkdir(parents=True, exist_ok=True)
        restored += 1
    return restored


def _restore_files(manifest: dict[str, Any], staging: Path, cache: Path,
                   home: Path, transcript_targets: dict[str, Path],
                   snapshot: dict[str, Any]) -> dict[str, int]:
    counts = {"skills": 0, "transcripts": 0, "cache_artifacts": 0}
    for root in manifest.get("skills") or []:
        skill_root = home / f".{root['provider']}" / "skills"
        for item in root.get("files") or []:
            if _copy_checked(staging / item["member"], skill_root / item["path"],
                             mode=int(item.get("mode") or 0o644)):
                counts["skills"] += 1
    for item in manifest.get("agents") or []:
        sid = str(item["sid"])
        if sid in transcript_targets and _copy_checked(
                staging / item["member"], transcript_targets[sid]):
            counts["transcripts"] += 1
    for item in manifest.get("cache_artifacts") or []:
        sid = str(item["sid"])
        suffix = ".json" if item["kind"] == "session" else ".md"
        directory = "sessions" if item["kind"] == "session" else "summaries"
        target = cache / directory / f"{sid}{suffix}"
        data = _cache_artifact_bytes(item, staging, snapshot)
        if _write_checked(data, target):
            counts["cache_artifacts"] += 1
    config_path = staging / "state" / "config.json"
    if config_path.exists():
        incoming = json.loads(config_path.read_text(encoding="utf-8"))
        target = cache / "config.json"
        try:
            current = json.loads(target.read_text(encoding="utf-8"))
        except FileNotFoundError:
            current = {}
        current.update(incoming)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.stray-import-{os.getpid()}")
        temporary.write_bytes(_json_bytes(current))
        temporary.replace(target)
    return counts


def import_pack(pack: Path, *, cache: Path, home: Path,
                projects_root: Path) -> dict[str, Any]:
    pack = pack.expanduser().resolve()
    cache = cache.expanduser().resolve()
    home = home.expanduser().resolve()
    projects_root = projects_root.expanduser().resolve()
    lease = None
    try:
        lease = acquire_cache_owner(cache)
    except ServeOwnerBusy as error:
        raise TransferError(
            "target Stray is running; stop it before importing the pack"
        ) from error
    try:
        with tempfile.TemporaryDirectory(prefix="stray-import-") as temporary:
            staging = Path(temporary)
            manifest = _load_and_verify(pack, staging)
            export_id = str(manifest.get("export_id") or "")
            if not export_id:
                raise TransferError("manifest has no export_id")
            receipt = cache / "imports" / f"{_safe_slug(export_id, 'pack')}.json"
            if receipt.is_file():
                return {"ok": True, "already_imported": True,
                        "export_id": export_id}
            try:
                snapshot = json.loads(
                    (staging / "state" / "control-plane.json").read_text(encoding="utf-8")
                )
            except (OSError, ValueError, UnicodeDecodeError) as error:
                raise TransferError("invalid control-plane snapshot") from error
            snapshot, transcript_targets = _rewrite_snapshot(
                snapshot, manifest, projects_root, home,
            )
            _ensure_target_space(manifest, cache, home, projects_root)
            store = Store(cache / "control-plane.sqlite")
            # Dry-run the authoritative transaction before touching projects or
            # user files. The owner lease keeps serve from racing this preflight.
            store.import_portable(snapshot, import_id=export_id, dry_run=True)
            _preflight_files(
                manifest, staging, cache, home, projects_root, transcript_targets,
                snapshot,
            )
            project_count = _restore_projects(manifest, staging, projects_root)
            file_counts = _restore_files(
                manifest, staging, cache, home, transcript_targets, snapshot,
            )
            logical = store.import_portable(snapshot, import_id=export_id)
            audit = store.audit()
            if not audit.get("ok"):
                raise TransferError(f"control-plane audit failed: {audit.get('errors')}")
            receipt.parent.mkdir(parents=True, exist_ok=True)
            receipt.write_bytes(_json_bytes({
                "export_id": export_id, "imported_at": _now(),
                "pack": str(pack), "projects_root": str(projects_root),
            }))
            return {
                "ok": True, "export_id": export_id, "projects": project_count,
                **file_counts, "logical": logical,
                "resume_status": "transcripts restored; native resume not yet verified",
            }
    finally:
        if lease is not None:
            lease.close()


def _parser(repo_root: Path) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="stray")
    sub = parser.add_subparsers(dest="command", required=True)
    export = sub.add_parser("export", help="export this Stray into one .straypack")
    export.add_argument("output", nargs="?", default="stray-export.straypack")
    export.add_argument("--cache", default=os.environ.get("STRAY_CACHE_DIR") or repo_root / "cache")
    export.add_argument("--home", default=Path.home())
    export.add_argument(
        "--transcript-cap-mb", type=int,
        default=TRANSCRIPT_CAP_DEFAULT // (1024 * 1024),
        help="per-session codex transcript budget in MiB; the resume core is "
             "always kept even above the cap (0 = unlimited)")
    export.add_argument(
        "--dry-run", action="store_true",
        help="report which cards, projects and transcripts would travel and "
             "their estimated sizes without writing anything")
    inspect = sub.add_parser("inspect-pack", help="verify and describe a .straypack")
    inspect.add_argument("pack")
    restore = sub.add_parser("import", help="import a .straypack into an offline Stray")
    restore.add_argument("pack")
    restore.add_argument("--cache", default=os.environ.get("STRAY_CACHE_DIR") or repo_root / "cache")
    restore.add_argument("--home", default=Path.home())
    restore.add_argument("--projects-root", default=Path.home() / "Code" / "stray-import")
    return parser


def main(argv: list[str] | None = None) -> int:
    repo_root = Path(__file__).resolve().parent.parent
    args = _parser(repo_root).parse_args(argv)
    try:
        if args.command == "export":
            cap_mb = int(args.transcript_cap_mb)
            cap = cap_mb * 1024 * 1024 if cap_mb > 0 else 1 << 62
            if args.dry_run:
                result = export_plan(
                    cache=Path(args.cache).expanduser().resolve(),
                    home=Path(args.home).expanduser().resolve(),
                    repo_root=repo_root, transcript_cap=cap,
                )
            else:
                result = export_pack(
                    Path(args.output), cache=Path(args.cache).expanduser().resolve(),
                    home=Path(args.home).expanduser().resolve(), repo_root=repo_root,
                    transcript_cap=cap,
                )
        elif args.command == "inspect-pack":
            result = inspect_pack(Path(args.pack))
        else:
            result = import_pack(
                Path(args.pack), cache=Path(args.cache), home=Path(args.home),
                projects_root=Path(args.projects_root),
            )
    except (TransferError, ConflictError, ValueError, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False, indent=2))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
