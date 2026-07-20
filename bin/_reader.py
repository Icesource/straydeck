"""Card-scoped resource reader: local files, nested git changes, remote URLs.

All file reads are issued from a server-side registry populated by ``collect``.
The browser never supplies a filesystem path, which keeps the local reader from
becoming an arbitrary-file endpoint.
"""
from __future__ import annotations

import hashlib
import html
import json
import mimetypes
import os
import re
import subprocess
import threading
import time
from pathlib import Path

TEXT_EXT = {
    ".md", ".markdown", ".txt", ".log", ".json", ".jsonl", ".yaml", ".yml",
    ".xml", ".toml", ".ini", ".cfg", ".conf", ".properties", ".csv", ".tsv",
    ".py", ".js", ".jsx", ".ts", ".tsx", ".css", ".scss", ".less", ".java",
    ".kt", ".kts", ".go", ".rs", ".c", ".cc", ".cpp", ".h", ".hpp", ".sh",
    ".zsh", ".bash", ".sql", ".proto", ".gradle", ".m", ".mm",
}
HTML_EXT = {".html", ".htm"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".avif"}
PDF_EXT = {".pdf"}
VIEWABLE_EXT = TEXT_EXT | HTML_EXT | IMAGE_EXT | PDF_EXT
MAX_TEXT = 2 * 1024 * 1024
MAX_DIFF = 3 * 1024 * 1024
MAX_CURATED_FILES = 40
TITLE_READ_BYTES = 64 * 1024
REPO_CACHE_SECONDS = 600
COLLECT_CACHE_SECONDS = 30
_PRUNE = {"node_modules", "target", "build", "dist", ".idea", ".gradle", ".cache"}


def _under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _git_path(path: Path, flag: str) -> Path | None:
    """Resolve a Git path for the repository containing *path*.

    ``path`` may name a file.  Keeping this helper outside ``Registry`` makes
    the resource boundary independently testable and, importantly, compares
    linked worktrees by their shared common-dir rather than by pathname.
    """
    cwd = path if path.is_dir() else path.parent
    try:
        r = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", flag],
            capture_output=True, text=True, timeout=5,
        )
    except Exception:
        return None
    raw = r.stdout.strip() if r.returncode == 0 else ""
    if not raw:
        return None
    resolved = Path(raw)
    if not resolved.is_absolute():
        resolved = cwd / resolved
    try:
        return resolved.resolve()
    except OSError:
        return None


def _git_root(path: Path) -> Path | None:
    return _git_path(path, "--show-toplevel")


def _git_common_dir(path: Path) -> Path | None:
    return _git_path(path, "--git-common-dir")


def _kind(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in HTML_EXT:
        return "html"
    if ext in IMAGE_EXT:
        return "image"
    if ext in PDF_EXT:
        return "pdf"
    if ext in TEXT_EXT or path.name in {"Dockerfile", "Makefile", "Jenkinsfile", "LICENSE"}:
        return "markdown" if ext in {".md", ".markdown"} else "text"
    return "binary"


def _is_material_path(path: Path) -> bool:
    """Whether an edited path deserves its own local-material row.

    Source and test changes remain available through the per-repository diff;
    the rail is reserved for documents, reports and intentional prototypes.
    """
    ext = path.suffix.lower()
    if ext in {".md", ".markdown"} | IMAGE_EXT | PDF_EXT:
        return True
    parts = {part.lower() for part in path.parts[:-1]}
    stem = path.stem.lower()
    material_dirs = {"docs", "doc", "design", "prototype", "prototypes", "demo", "demos", "mock", "mocks"}
    material_name = any(word in stem for word in ("prototype", "mockup", "demo"))
    if ext in HTML_EXT:
        return bool(parts & material_dirs) or material_name or len(path.parts) == 1
    if ext in {".txt", ".log", ".csv", ".tsv"}:
        return bool(parts & material_dirs) or path.name.lower().startswith(("readme", "notes"))
    return False


def _document_title(path: Path, kind: str) -> str:
    """Best-effort semantic title available before the AI worker returns."""
    if kind not in {"markdown", "html"}:
        return path.name
    try:
        text = path.read_bytes()[:TITLE_READ_BYTES].decode("utf-8", errors="replace")
    except OSError:
        return path.name
    if kind == "markdown":
        for line in text.splitlines():
            match = re.match(r"^\s*#\s+(.+?)\s*#*\s*$", line)
            if match:
                title = re.sub(r"\s+", " ", match.group(1)).strip()
                return title[:120] or path.name
        return path.name
    for pattern in (r"<title\b[^>]*>(.*?)</title\s*>", r"<h1\b[^>]*>(.*?)</h1\s*>"):
        match = re.search(pattern, text, re.I | re.S)
        if match:
            title = re.sub(r"<[^>]+>", " ", match.group(1))
            title = re.sub(r"\s+", " ", html.unescape(title)).strip()
            if title:
                return title[:120]
    return path.name


def _file_fingerprint(path: Path, stat: os.stat_result | None = None) -> str:
    """Cheap content-aware fingerprint for frequent resource polling."""
    st = stat or path.stat()
    digest = hashlib.sha256(f"{st.st_size}:{st.st_mtime_ns}:".encode())
    try:
        with path.open("rb") as stream:
            digest.update(stream.read(TITLE_READ_BYTES))
    except OSError:
        pass
    return digest.hexdigest()[:24]


def discover_git_repos(root: str) -> list[Path]:
    """Find the workspace repo and normal nested repos, excluding spare worktrees."""
    base = Path(root).expanduser().resolve()
    if not base.is_dir():
        return []
    out: list[Path] = []
    for cur, dirs, files in os.walk(base):
        p = Path(cur)
        rel = p.relative_to(base)
        parts = rel.parts
        if (len(parts) >= 2 and parts[:2] == (".claude", "worktrees")) or (
                parts and parts[0] == "git-worktree"):
            dirs[:] = []
            continue
        if ".git" in dirs or ".git" in files:
            out.append(p)
            dirs[:] = [d for d in dirs if d != ".git"]
        dirs[:] = [d for d in dirs if d not in _PRUNE and d != ".git"]
    return sorted(set(out), key=lambda p: (len(p.parts), str(p)))


def _git(repo: Path, *args: str, timeout: int = 5) -> str:
    try:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                           text=True, timeout=timeout)
        return r.stdout if r.returncode == 0 else ""
    except Exception:
        return ""


def dirty_files(repo: Path) -> list[dict]:
    out = []
    for line in _git(repo, "status", "--porcelain=v1", "--untracked-files=all").splitlines():
        if len(line) < 4:
            continue
        status, rel = line[:2], line[3:]
        if " -> " in rel:
            rel = rel.split(" -> ", 1)[1]
        p = (repo / rel).resolve()
        out.append({"status": status, "path": p, "relative": rel})
    return out


def repo_change_stats(repo: Path, changed: list[dict] | None = None) -> dict:
    """Per-file and aggregate stats for the current index/worktree vs HEAD."""
    changed = changed if changed is not None else dirty_files(repo)
    numstat: dict[str, tuple[int, int]] = {}
    for line in _git(repo, "diff", "HEAD", "--numstat", "--").splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        add = int(parts[0]) if parts[0].isdigit() else 0
        delete = int(parts[1]) if parts[1].isdigit() else 0
        numstat[parts[2]] = (add, delete)
    files = []
    for entry in changed:
        rel = entry["relative"]
        add, delete = numstat.get(rel, (0, 0))
        if entry["status"] == "??":
            try:
                if entry["path"].stat().st_size <= MAX_TEXT and _kind(entry["path"]) in {"text", "markdown", "html"}:
                    add = len(entry["path"].read_text(errors="replace").splitlines())
            except OSError:
                pass
        files.append({"status": entry["status"].strip() or "M", "path": rel,
                      "additions": add, "deletions": delete})
    return {"file_count": len(files), "additions": sum(x["additions"] for x in files),
            "deletions": sum(x["deletions"] for x in files), "files": files}


def branch_commits(repo: Path, limit: int = 50) -> dict | None:
    """Commits made on a non-main card branch relative to its likely base."""
    branch = _git(repo, "branch", "--show-current").strip()
    if not branch or branch in {"main", "master"}:
        return None
    upstream = _git(repo, "rev-parse", "--abbrev-ref", "@{upstream}").strip()
    candidates = [upstream, "main", "master", "origin/main", "origin/master"]
    base = ""
    for candidate in candidates:
        if not candidate or candidate == branch:
            continue
        if _git(repo, "rev-parse", "--verify", candidate).strip():
            base = candidate
            break
    if not base:
        return None
    count_raw = _git(repo, "rev-list", "--count", f"{base}..HEAD").strip()
    try:
        count = int(count_raw)
    except ValueError:
        return None
    if count <= 0:
        return None
    records = []
    fmt = "%H%x1f%h%x1f%an%x1f%aI%x1f%s"
    for line in _git(repo, "log", f"--max-count={limit}", f"--format={fmt}", f"{base}..HEAD").splitlines():
        parts = line.split("\x1f", 4)
        if len(parts) == 5:
            records.append(dict(zip(("hash", "short", "author", "date", "subject"), parts)))
    head = _git(repo, "rev-parse", "HEAD").strip()
    return {"branch": branch, "base": base, "count": count, "head": head,
            "commits": records}


def _artifact_subtitle(artifact: dict) -> str:
    """Return the useful locator below a remote resource title.

    URLs are still retained as the click target, but a long URL is poor rail
    copy.  Prefer the canonical repository/application context and the review
    number, which is both shorter and more useful while triaging.
    """
    ctx = artifact.get("res_ctx") if isinstance(artifact.get("res_ctx"), dict) else {}
    ref = str(artifact.get("ref_id") or "").strip()
    typ = str(artifact.get("type") or "").lower()
    repo = str(ctx.get("repo") or "").strip()
    if repo and ref:
        return f"{repo} · {'!' if typ in {'mr', 'pr'} and not ref.startswith(('!', '#')) else ''}{ref}"
    if repo:
        return repo
    if ref:
        return f"{'!' if typ in {'mr', 'pr'} and not ref.startswith(('!', '#')) else ''}{ref}"
    return str(artifact.get("url") or "")


class Registry:
    def __init__(self, cache_dir: str | Path):
        self.cache_dir = Path(cache_dir)
        self.state_file = self.cache_dir / "reader_state.json"
        self._items: dict[str, dict] = {}
        self._lock = threading.Lock()
        # Resource polling is frequent so the reader feels live.  Walking a
        # product workspace and asking every nested repository for status on
        # every request is needlessly expensive, though.  Keep discovery for a
        # minute and a complete snapshot for a few seconds; the UI still
        # refreshes automatically while large workspaces stay cheap to watch.
        self._repo_cache: dict[str, tuple[float, list[Path]]] = {}
        self._collect_cache: dict[str, tuple[float, str, dict]] = {}
        # A browser poll can overlap an initial scan of a large product
        # workspace. Serialize the same card/root so one slow scan cannot
        # multiply into a permanent CPU storm.
        self._collect_locks: dict[str, threading.Lock] = {}

    def _repos(self, root: Path) -> list[Path]:
        key = str(root)
        now = time.monotonic()
        with self._lock:
            cached = self._repo_cache.get(key)
        if cached and now - cached[0] < REPO_CACHE_SECONDS:
            return cached[1]
        repos = discover_git_repos(key)
        with self._lock:
            self._repo_cache[key] = (now, repos)
        return repos

    @staticmethod
    def _rid(card_id: str, identity: str) -> str:
        return hashlib.sha256(f"{card_id}\0{identity}".encode()).hexdigest()[:24]

    def _put(self, card_id: str, identity: str, spec: dict) -> dict:
        rid = self._rid(card_id, identity)
        stored = {**spec, "id": rid, "card_id": card_id, "identity": identity}
        with self._lock:
            self._items[rid] = stored
        return {k: v for k, v in stored.items()
                if k not in {"path", "repo", "root", "identity"}}

    def collect(self, card: dict, root: str, session_meta: list[dict] | None = None) -> dict:
        base = Path(root).expanduser().resolve()
        cache_key = f"{card.get('id') or ''}\0{base}"
        with self._lock:
            key_lock = self._collect_locks.setdefault(cache_key, threading.Lock())
        with key_lock:
            snapshot = self._collect(card, str(base), session_meta)
        hidden = set(self.load_state(card.get("id") or "").get("hidden") or [])
        if not hidden:
            return snapshot
        return {**snapshot, "resources": [
            item for item in snapshot.get("resources") or [] if item.get("id") not in hidden
        ]}

    def _collect(self, card: dict, root: str, session_meta: list[dict] | None = None) -> dict:
        card_id = card.get("id") or ""
        base = Path(root).expanduser().resolve()
        cache_key = f"{card_id}\0{base}"
        now = time.monotonic()
        with self._lock:
            cached = self._collect_cache.get(cache_key)
        if cached and now - cached[0] < COLLECT_CACHE_SECONDS:
            return cached[2]
        items: list[dict] = []
        seen: set[str] = set()
        repos = self._repos(base)
        allowed_git_common_dirs = {
            common for repo in repos if (common := _git_common_dir(repo)) is not None
        }

        def add_file(path: Path, source: str, status: str = ""):
            try:
                p = path.expanduser().resolve()
            except OSError:
                return False
            if not p.is_file():
                return False
            resource_root = base
            if _under(p, base):
                subtitle = str(p.relative_to(base))
            else:
                # A session may intentionally work in a sibling linked
                # worktree.  It is still the same repository and therefore a
                # resource of this card.  Do not scan sibling worktrees: only
                # accept files explicitly recorded by this session, and keep
                # unrelated outside repositories outside the registry.
                common = _git_common_dir(p)
                worktree_root = _git_root(p)
                if (source != "session" or common is None or
                        common not in allowed_git_common_dirs or worktree_root is None or
                        not _under(p, worktree_root)):
                    return False
                resource_root = worktree_root
                subtitle = f"{worktree_root.name} · {p.relative_to(worktree_root)}"
            identity = "file:" + str(p)
            if identity in seen:
                return False
            seen.add(identity)
            st = p.stat()
            raw_title = p.name
            items.append(self._put(card_id, identity, {
                "type": "file", "kind": _kind(p),
                "raw_title": raw_title, "title": _document_title(p, _kind(p)),
                "subtitle": subtitle, "locator": subtitle, "path": str(p),
                "source": source, "status": status, "mtime": st.st_mtime,
                "root": str(resource_root),
                "size": st.st_size, "fingerprint": _file_fingerprint(p, st),
            }))
            return True

        # A local-document rail is a curated memory of this conversation, not a
        # second `git status`.  Only include paths the session explicitly edited,
        # opened/read or mentioned.  Every repository still gets one complete
        # diff entry below, so no change is hidden and large dirty worktrees do
        # not turn into an indiscriminate wall of files.
        curated_count = 0
        for meta in session_meta or []:
            cwd = Path(meta.get("cwd") or base).expanduser()
            explicit = []
            for key in ("opened_files", "read_files", "mentioned_files"):
                explicit.extend((raw, True) for raw in (meta.get(key) or []))
            # Extractors retain edits in chronological order; newest first is
            # the more useful fallback after explicitly opened/read paths.
            explicit.extend((raw, False) for raw in reversed(meta.get("edited_files") or []))
            for raw, intentional in explicit:
                if curated_count >= MAX_CURATED_FILES:
                    break
                if not isinstance(raw, str) or not raw.strip():
                    continue
                p = Path(raw).expanduser()
                if not intentional and not _is_material_path(p):
                    continue
                if add_file(p if p.is_absolute() else cwd / p, "session", "会话相关"):
                    curated_count += 1

        for repo in repos:
            changed = dirty_files(repo)
            relrepo = "." if repo == base else str(repo.relative_to(base))
            if changed:
                stats = repo_change_stats(repo, changed)
                diff_id = "diff:" + str(repo)
                diff_fingerprint = hashlib.sha1(json.dumps([
                    (e["status"], e["relative"],
                     e["path"].stat().st_mtime_ns if e["path"].exists() else 0)
                    for e in changed
                ], ensure_ascii=False).encode()).hexdigest()[:16]
                locator = (f"{relrepo} · {stats['file_count']} files · "
                           f"+{stats['additions']} −{stats['deletions']}")
                items.append(self._put(card_id, diff_id, {
                    "type": "diff", "kind": "diff", "title": f"{repo.name} 工作区变更",
                    "raw_title": f"{repo.name} 工作区变更",
                    "subtitle": locator, "locator": locator, "repo": str(repo),
                    "source": "git", "status": "未提交", **stats,
                    # Include status/path plus nanosecond mtimes so deletions,
                    # renames and repeated edits all invalidate the open diff.
                    "mtime": diff_fingerprint, "fingerprint": diff_fingerprint,
                }))
            history = branch_commits(repo)
            if history:
                identity = "commits:" + str(repo)
                locator = (f"{history['branch']} · {history['count']} commits ahead "
                           f"{history['base']}")
                fingerprint = hashlib.sha1(
                    f"{history['base']}:{history['head']}:{history['count']}".encode()).hexdigest()[:16]
                items.append(self._put(card_id, identity, {
                    "type": "commits", "kind": "commits", "title": f"{repo.name} 分支提交",
                    "raw_title": f"{repo.name} 分支提交", "subtitle": locator,
                    "locator": locator, "repo": str(repo), "source": "git",
                    "status": f"{history['count']} 个", **history,
                    "mtime": fingerprint, "fingerprint": fingerprint,
                }))
        for art in card.get("artifacts") or []:
            url = art.get("url") or ""
            if not url.startswith(("http://", "https://")):
                continue
            identity = art.get("identity") or "url:" + url
            if identity in seen:
                continue
            seen.add(identity)
            fingerprint = hashlib.sha256(json.dumps({
                "identity": identity, "url": url, "title": art.get("title") or "",
                "status": art.get("status") or "", "ref_id": art.get("ref_id") or "",
            }, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]
            items.append(self._put(card_id, identity, {
                "type": "url", "kind": "url", "title": art.get("title") or url,
                "raw_title": art.get("title") or url,
                "subtitle": _artifact_subtitle(art), "locator": _artifact_subtitle(art),
                "url": url, "source": "artifact", "fingerprint": fingerprint,
                "status": art.get("status") or "", "mtime": 0,
                "resource_type": art.get("type") or "url",
                "ref_id": art.get("ref_id") or "",
                "status_source": art.get("status_source") or "",
                "status_fetched_at": art.get("status_fetched_at") or "",
                "status_error": art.get("status_error") or "",
                "last_mentioned_at": art.get("last_mentioned_at") or "",
            }))
        # The client gets relative subtitles and opaque ids, never the absolute
        # workspace root.  Absolute paths stay server-side in ``_items``.
        result = {"card_id": card_id, "resources": items}
        with self._lock:
            # TTL starts when the expensive scan finishes.  Starting it before
            # a large workspace scan means a scan slower than the TTL is stale
            # the instant it completes, causing the next poll to loop forever.
            self._collect_cache[cache_key] = (time.monotonic(), str(base), result)
        return result

    def get(self, rid: str, card_id: str = "") -> dict | None:
        with self._lock:
            item = self._items.get(rid)
        if not item or (card_id and item.get("card_id") != card_id):
            return None
        return item

    def content(self, rid: str, card_id: str = "") -> dict | None:
        item = self.get(rid, card_id)
        if not item:
            return None
        if item["type"] == "diff":
            repo = Path(item["repo"])
            unstaged = _git(repo, "diff", "--no-ext-diff", "--")
            staged = _git(repo, "diff", "--cached", "--no-ext-diff", "--")
            untracked = [e for e in dirty_files(repo) if e["status"] == "??"]
            chunks = [x for x in (staged, unstaged) if x]
            for ent in untracked:
                p = ent["path"]
                try:
                    if p.stat().st_size <= MAX_TEXT and _kind(p) in {"text", "markdown", "html"}:
                        txt = p.read_text(errors="replace")
                        chunks.append(f"diff --git a/{ent['relative']} b/{ent['relative']}\n"
                                      f"new file mode 100644\n--- /dev/null\n+++ b/{ent['relative']}\n" +
                                      "".join(f"+{line}" for line in txt.splitlines(True)))
                except OSError:
                    pass
            text = "\n".join(chunks)
            stats = repo_change_stats(repo)
            return {"id": rid, "kind": "diff", "text": text[:MAX_DIFF], **stats,
                    "truncated": len(text) > MAX_DIFF, "mtime": item.get("mtime", 0)}
        if item["type"] == "commits":
            repo = Path(item["repo"])
            history = branch_commits(repo) or item
            text = _git(repo, "log", "--date=iso-local", "--stat",
                        "--pretty=format:commit %H%nAuthor: %an%nDate:   %ad%n%n    %s%n",
                        f"{history['base']}..HEAD", timeout=10)
            return {"id": rid, "kind": "commits", "text": text[:MAX_DIFF],
                    "commits": history.get("commits") or [], "branch": history.get("branch"),
                    "base": history.get("base"), "count": history.get("count", 0),
                    "truncated": len(text) > MAX_DIFF, "mtime": item.get("mtime", 0)}
        if item["type"] != "file":
            return item
        p = Path(item["path"])
        if not p.is_file():
            return {"id": rid, "kind": item["kind"], "deleted": True}
        st = p.stat()
        out = {"id": rid, "kind": item["kind"], "title": p.name,
               "mtime": st.st_mtime, "size": st.st_size}
        if item["kind"] in {"text", "markdown", "html"}:
            data = p.read_bytes()[:MAX_TEXT + 1]
            out["text"] = data[:MAX_TEXT].decode("utf-8", errors="replace")
            out["truncated"] = len(data) > MAX_TEXT
        return out

    def load_state(self, card_id: str) -> dict:
        try:
            doc = json.loads(self.state_file.read_text())
            return doc.get(card_id) or {}
        except Exception:
            return {}

    def save_state(self, card_id: str, state: dict) -> dict:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            try:
                doc = json.loads(self.state_file.read_text())
            except Exception:
                doc = {}
            previous = doc.get(card_id) if isinstance(doc.get(card_id), dict) else {}
            clean = {k: state.get(k) for k in ("open", "active", "mode", "ratio") if k in state}
            hidden = state.get("hidden", previous.get("hidden", []))
            clean["hidden"] = list(dict.fromkeys(
                str(value) for value in (hidden or []) if str(value).strip()
            ))
            clean["updated_at"] = time.time()
            doc[card_id] = clean
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2))
            os.replace(tmp, self.state_file)
        return clean

    def hide_resource(self, card_id: str, rid: str) -> dict:
        """Hide one issued resource from one card without deleting history."""
        item = self.get(rid, card_id)
        if not item:
            return {"ok": False, "error": "resource not found"}
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            try:
                doc = json.loads(self.state_file.read_text())
            except Exception:
                doc = {}
            state = doc.get(card_id) if isinstance(doc.get(card_id), dict) else {}
            state = {**state, "hidden": list(dict.fromkeys([
                *(state.get("hidden") or []), rid,
            ])), "updated_at": time.time()}
            doc[card_id] = state
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2))
            os.replace(tmp, self.state_file)
        return {"ok": True, "card_id": card_id, "rid": rid, "state": state}

    def file_response(self, rid: str, card_id: str = "") -> tuple[Path, str] | None:
        item = self.get(rid, card_id)
        if not item or item.get("type") != "file":
            return None
        p = Path(item["path"])
        if not p.is_file():
            return None
        return p, mimetypes.guess_type(str(p))[0] or "application/octet-stream"

    def preview_file(self, rid: str, relative: str) -> tuple[Path, str] | None:
        item = self.get(rid)
        if not item or item.get("type") != "file":
            return None
        source = Path(item["path"])
        root = Path(item["root"])
        rel = relative.lstrip("/")
        candidate = source if not rel or rel == source.name else source.parent / rel
        try:
            candidate = candidate.resolve()
        except OSError:
            return None
        if not _under(candidate, root) or not candidate.is_file():
            return None
        return candidate, mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
