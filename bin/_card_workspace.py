"""DD-062 workspace authority and commands. Called only by the owning serve process."""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

import _workspace_git as G
import _workspace_extras as E
from _workspace_manifest import WorkspaceError, digest, load, remote_key, safe_path


def migrate(con):
    con.executescript("""
        CREATE TABLE IF NOT EXISTS workspace_snapshots (
          id TEXT PRIMARY KEY, manifest_json TEXT NOT NULL, source_path TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS card_workspaces (
          card_id TEXT PRIMARY KEY REFERENCES cards(id),
          snapshot_id TEXT NOT NULL REFERENCES workspace_snapshots(id),
          root TEXT NOT NULL, source_card_id TEXT REFERENCES cards(id),
          seeds_json TEXT NOT NULL DEFAULT '{}', revision INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS workspace_repositories (
          card_id TEXT NOT NULL REFERENCES card_workspaces(card_id),
          repo_id TEXT NOT NULL, path TEXT NOT NULL,
          state TEXT NOT NULL CHECK(state IN ('preparing','ready','error')),
          details_json TEXT NOT NULL, PRIMARY KEY(card_id, repo_id)
        );
        CREATE INDEX IF NOT EXISTS workspace_repository_path ON workspace_repositories(path);
    """)
    E.migrate(con)


class Workspaces:
    def __init__(self, store):
        self.store = store
        self._cache = {}
        self._cache_lock = threading.Lock()

    def card(self, identity, active=False):
        if not isinstance(identity, str) or not identity:
            raise WorkspaceError("需要明确的卡片标识", "invalid_request", 400)
        with self.store.connection() as con:
            row = con.execute(
                "SELECT * FROM cards WHERE id=? OR legacy_token=? OR id IN "
                "(SELECT card_id FROM sessions WHERE sid=?)",
                (identity, identity, identity)).fetchone()
            if not row:
                # Auxiliary forks share this Card, including their CLI context.
                row = con.execute(
                    "SELECT c.* FROM cards c JOIN fork_sessions f ON f.card_id=c.id "
                    "WHERE f.id=? OR f.session_id=?", (identity, identity)).fetchone()
        if not row or row["deleted_at"]:
            raise WorkspaceError("卡片不存在", "card_not_found", 404)
        if active and row["work_state"] != "active":
            raise WorkspaceError("请先继续这张卡，再准备仓库", "card_hibernated")
        return dict(row)

    def binding(self, card_id):
        with self.store.connection() as con:
            row = con.execute("SELECT w.*,s.manifest_json,s.source_path FROM card_workspaces w "
                              "JOIN workspace_snapshots s ON s.id=w.snapshot_id WHERE card_id=?",
                              (card_id,)).fetchone()
        if not row:
            return None
        value = dict(row)
        value["manifest"] = json.loads(value.pop("manifest_json"))
        value["seeds"] = json.loads(value.pop("seeds_json"))
        return value

    def records(self, card_id):
        with self.store.connection() as con:
            rows = con.execute("SELECT * FROM workspace_repositories WHERE card_id=?", (card_id,)).fetchall()
        return {r["repo_id"]: {**dict(r), **json.loads(r["details_json"])} for r in rows}

    def definitions(self, binding):
        card = self.card(binding["card_id"])
        with self.store.connection() as con:
            rows = con.execute("SELECT repo_id,definition_json FROM workspace_extras WHERE family_id=? "
                               "ORDER BY repo_id", (card["parent_id"] or card["id"],)).fetchall()
        return {**binding["manifest"]["repositories"],
                **{r["repo_id"]: json.loads(r["definition_json"]) for r in rows}}

    def repository_path(self, binding, key, repo, records=None):
        """Only an explicit adoption may override a supplemental repo's default path."""
        record = (self.records(binding["card_id"]) if records is None else records).get(key)
        relative = repo["path"]
        if repo.get("supplemental") and record:
            try:
                relative = Path(record["path"]).relative_to(binding["root"]).as_posix()
            except ValueError as error:
                raise WorkspaceError("仓库目录越出所属卡片", "path_conflict") from error
        return safe_path(binding["root"], relative)

    def _check_extra_path(self, binding, key, path):
        records = self.records(binding["card_id"])
        for other, repo in self.definitions(binding).items():
            if other == key:
                continue
            existing = self.repository_path(binding, other, repo, records)
            if E.overlaps(str(path), str(existing)):
                raise WorkspaceError(f"目录与已登记仓库重叠：{repo['path']}", "path_conflict")
        # An arbitrary clone inside another independent repo must not be
        # silently treated as an outer-workspace child.
        root = Path(binding["root"])
        for parent in path.parents:
            if parent == root:
                break
            if (parent / ".git").exists():
                raise WorkspaceError("补充仓库不能嵌入另一个 Git 仓库", "path_conflict")

    @staticmethod
    def _check_ignored(enclosing, path):
        relative = str(path.relative_to(enclosing))
        if G.git(enclosing, "ls-files", "--", relative).strip():
            raise WorkspaceError("目标路径包含父仓库已跟踪的文件，不能准备另一个仓库", "path_conflict")
        if G.git(enclosing, "check-ignore", "-q", "--no-index", "--", relative + "/", optional=True) is None:
            raise WorkspaceError(f"父仓库尚未忽略子目录：{relative}；请配置项目或全局 Git ignore", "directory_not_ignored")

    def add(self, identity, url, *, base=None, adopt=None):
        if (base is not None and (not isinstance(base, str) or not base)
                or adopt is not None and (not isinstance(adopt, str) or not adopt)):
            raise WorkspaceError("起始分支和接入目录必须是非空字符串", "invalid_request", 400)
        key, canonical, proposed = E.definition(url)
        card = self.card(identity, active=True)
        binding = self.binding(card["id"])
        if not binding:
            self.attach(card["id"])
            binding = self.binding(card["id"])
        with self.lock(card["id"]):
            definitions = self.definitions(binding)
            declared = [k for k, r in binding["manifest"]["repositories"].items()
                        if remote_key(r["url"]) == canonical]
            if declared:
                raise WorkspaceError("仓库已在清单中，请用 stray repo ensure：" + ", ".join(declared),
                                     "repository_declared", 400)
            repo = definitions.get(key, proposed)
            current = self.records(card["id"]).get(key)
            path = safe_path(binding["root"], adopt) if adopt else self.repository_path(binding, key, repo)
            if current and current["path"] != str(path):
                raise WorkspaceError("这张卡已登记该仓库的其他目录，不会改绑或移动", "path_conflict")
            self._check_extra_path(binding, key, path)
            self._exclusive(card["id"], path)
            self._check_ignored(Path(binding["root"]), path)
            if adopt:
                # No registration side effects when the requested directory is
                # not the exact matching repository (including missing paths).
                G.identity(path, repo["url"])
                G.head(path)
            elif not path.exists() and not self._source(binding, key, repo) and not base:
                raise WorkspaceError("补充仓库没有来源，请明确远端分支", "base_required", 400)
            family_id = card["parent_id"] or card["id"]
            with self.store.transaction() as con:
                active = con.execute("SELECT work_state,deleted_at FROM cards WHERE id=?", (card["id"],)).fetchone()
                if not active or active["deleted_at"] or active["work_state"] != "active":
                    raise WorkspaceError("卡片状态已改变", "card_changed")
                # Cross-Card additions share this transaction, not just a
                # per-Card filesystem lock. Compare canonical default paths too.
                rows = con.execute("SELECT repo_id,definition_json FROM workspace_extras WHERE family_id=?",
                                   (family_id,)).fetchall()
                for row in rows:
                    if row["repo_id"] != key and E.overlaps(json.loads(row["definition_json"])["path"], repo["path"]):
                        raise WorkspaceError("补充仓库目录冲突", "path_conflict")
                for declared_repo in binding["manifest"]["repositories"].values():
                    if E.overlaps(declared_repo["path"], repo["path"]):
                        raise WorkspaceError("补充仓库默认目录与清单重叠", "path_conflict")
                inserted = con.execute("INSERT OR IGNORE INTO workspace_extras VALUES(?,?,?,?)",
                    (family_id, key, canonical, json.dumps(repo, ensure_ascii=False))).rowcount
                if inserted:
                    con.execute("UPDATE card_workspaces SET revision=revision+1 WHERE card_id IN "
                                "(SELECT id FROM cards WHERE id=? OR parent_id=?)", (family_id, family_id))
                    self.store._event(con, "WorkspaceRepositoryAdded", card_id=card["id"],
                                      payload={"repo_id": key, "family_id": family_id})
            if adopt and not current:
                self._adopt(card["id"], key, repo, path)
            else:
                self._ensure_one(card, binding, key, repo, base, False)
        return {**self.view(card["id"], refresh=True), "added_repo": key}

    @contextlib.contextmanager
    def lock(self, card_id):
        directory = self.store.path.parent / ".locks"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / ("workspace-" + hashlib.sha256(card_id.encode()).hexdigest() + ".lock")
        with path.open("a") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise WorkspaceError("这张卡正在准备仓库，请稍后刷新", "workspace_busy") from error
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)

    def _write(self, card_id, repo_id, path, state, **details):
        with self.store.transaction() as con:
            row = con.execute("SELECT deleted_at,work_state FROM cards WHERE id=?", (card_id,)).fetchone()
            if not row or row["deleted_at"] or row["work_state"] != "active":
                raise WorkspaceError("卡片状态已改变，未更新工作区", "card_changed")
            # Reserve the exact directory in the same transaction as the write.
            # A per-Card lock alone cannot serialize two old Cards sharing a cwd.
            if state != "error":
                other = con.execute(
                    "SELECT r.card_id FROM workspace_repositories r JOIN cards c ON c.id=r.card_id "
                    "WHERE r.path=? AND r.card_id<>? AND r.state<>'error' AND c.deleted_at IS NULL",
                    (str(path), card_id)).fetchone()
                if other:
                    raise WorkspaceError("该目录已由另一张卡使用，不能作为独立副本接入", "shared_repository")
            con.execute("INSERT INTO workspace_repositories VALUES(?,?,?,?,?) "
                        "ON CONFLICT(card_id,repo_id) DO UPDATE SET path=excluded.path,"
                        "state=excluded.state,details_json=excluded.details_json",
                        (card_id, repo_id, str(path), state, json.dumps(details, ensure_ascii=False)))
            con.execute("UPDATE card_workspaces SET revision=revision+1 WHERE card_id=?", (card_id,))
        with self._cache_lock:
            self._cache.pop((card_id, repo_id), None)

    def family(self, card):
        root = card["parent_id"] or card["id"]
        with self.store.connection() as con:
            return [dict(r) for r in con.execute(
                "SELECT id,name,parent_id,work_state,worktree,cwd FROM cards "
                "WHERE (id=? OR parent_id=?) AND deleted_at IS NULL ORDER BY created_at",
                (root, root))]

    @staticmethod
    def discover(cwd):
        """Discovery stops at the current Git root; it never crosses a nested repo."""
        root = G.git(cwd, "rev-parse", "--show-toplevel", optional=True) if cwd and Path(cwd).is_dir() else None
        path = Path(root.strip() if root else cwd or ".") / ".workspace.yaml"
        return (load(path), str(path)) if path.is_file() else None

    def manifest_candidate(self, card):
        """Find metadata for old worktrees without changing their directories."""
        for member in [card, *self.family(card)]:
            cwd = member["worktree"] or member["cwd"]
            found = self.discover(cwd)
            if found:
                return found[1]
            if cwd and Path(cwd).is_dir():
                common = G.git(cwd, "rev-parse", "--git-common-dir", optional=True)
                if common:
                    git_dir = (Path(cwd) / common.strip()).resolve()
                    candidate = git_dir.parent / ".workspace.yaml"
                    if git_dir.name == ".git" and candidate.is_file():
                        return str(candidate)
        return None

    @staticmethod
    def root(card):
        location = card["worktree"] or card["cwd"]
        git_root = (G.git(location, "rev-parse", "--show-toplevel", optional=True)
                    if not card["worktree"] and Path(location).is_dir() else None)
        return str(Path(git_root.strip() if git_root else location).resolve())

    def resolve(self, card):
        """Use a saved snapshot or discovered metadata; reads never enroll a Card."""
        binding = self.binding(card["id"])
        if binding:
            return binding
        parent = self.binding(card["parent_id"]) if card["parent_id"] else None
        path = parent["source_path"] if parent else self.manifest_candidate(card)
        if not path:
            return None
        return {"card_id": card["id"], "root": self.root(card), "source_path": path,
                "manifest": parent["manifest"] if parent else load(path),
                "snapshot_id": None, "revision": 0, "seeds": {},
                "source_card_id": card["parent_id"]}

    def _bind(self, card, manifest, manifest_path, source=None, seeds=None):
        snapshot = digest(manifest)
        root = self.root(card)
        for repo in manifest["repositories"].values():
            safe_path(root, repo["path"])
        with self.store.transaction() as con:
            existing = con.execute("SELECT snapshot_id FROM card_workspaces WHERE card_id=?",
                                   (card["id"],)).fetchone()
            if existing:
                if existing[0] != snapshot:
                    raise WorkspaceError("该卡已绑定另一份清单快照，本轮不自动迁移", "snapshot_conflict")
                return
            con.execute("INSERT OR IGNORE INTO workspace_snapshots VALUES(?,?,?)",
                        (snapshot, json.dumps(manifest, ensure_ascii=False), str(manifest_path)))
            con.execute("INSERT INTO card_workspaces(card_id,snapshot_id,root,source_card_id,seeds_json) "
                        "VALUES(?,?,?,?,?)", (card["id"], snapshot, root, source,
                                             json.dumps(seeds or {}, ensure_ascii=False)))
            self.store._event(con, "WorkspaceAttached", card_id=card["id"],
                              payload={"snapshot_id": snapshot, "source_card_id": source})

    def attach_new(self, card_id, *, cwd=None, source=None):
        card = self.card(card_id, active=True)
        if source:
            source_card = self.card(source)
            binding = self.resolve(source_card)
            if not binding:
                return False
            if not binding["snapshot_id"]:
                self.attach_new(source_card["id"])
                binding = self.binding(source_card["id"])
            manifest, manifest_path = binding["manifest"], binding["source_path"]
            seeds = {}
            definitions = self.definitions(binding)
            for repo_id, record in self.records(source_card["id"]).items():
                if record["state"] == "ready":
                    self._verify(record, definitions[repo_id])
                    tip = G.head(record["path"])
                    seeds[repo_id] = {**tip, "path": record["path"],
                                     "card_id": source_card["id"],
                                     "upstream": G.upstream(record["path"], definitions[repo_id]["url"], tip["branch"])
                                     if tip["branch"] else None,
                                     "dirty": G.status(record["path"])["dirty"]}
            self._bind(card, manifest, manifest_path, source_card["id"], seeds)
        else:
            found = self.discover(cwd) if cwd else None
            if not found:
                binding = self.resolve(card)
                found = (binding["manifest"], binding["source_path"]) if binding else None
            if not found:
                return False
            self._bind(card, *found)
            binding = self.binding(card["id"])
            for key, repo in binding["manifest"]["repositories"].items():
                path = safe_path(binding["root"], repo["path"])
                if path.exists():
                    try:
                        self._adopt(card["id"], key, repo, path)
                    except WorkspaceError as error:
                        self._write(card["id"], key, path, "error", error=str(error), code=error.code)
        return True

    def attach(self, identity, manifest_path=None):
        if manifest_path is not None and not isinstance(manifest_path, str):
            raise WorkspaceError("清单路径必须是字符串", "invalid_request", 400)
        card = self.card(identity, active=True)
        family = self.family(card)
        root_card = self.card(next((r["id"] for r in family if not r["parent_id"]), card["id"]))
        existing = self.binding(root_card["id"])
        if manifest_path:
            manifest, manifest_path = load(manifest_path), str(Path(manifest_path).resolve())
        elif existing:
            manifest, manifest_path = existing["manifest"], existing["source_path"]
        else:
            manifest_path = self.manifest_candidate(card)
            if not manifest_path:
                raise WorkspaceError("工作区根目录没有 .workspace.yaml，请指定清单路径", "manifest_required", 400)
            manifest = load(manifest_path)
        # Validate all snapshot conflicts before attaching any member.
        for member in family:
            binding = self.binding(member["id"])
            if binding and binding["snapshot_id"] != digest(manifest):
                raise WorkspaceError("同组卡已绑定不同清单，需要先处理快照冲突", "snapshot_conflict")
        for member in family:
            if member["work_state"] != "active":
                continue
            with self.lock(member["id"]):
                self._bind(member, manifest, manifest_path,
                           root_card["id"] if member["id"] != root_card["id"] else None)
                binding = self.binding(member["id"])
                known = self.records(member["id"])
                for repo_id, repo in manifest["repositories"].items():
                    path = safe_path(binding["root"], repo["path"])
                    if repo_id in known or not path.exists():
                        continue
                    try:
                        self._adopt(member["id"], repo_id, repo, path)
                    except WorkspaceError as error:
                        self._write(member["id"], repo_id, path, "error", error=str(error), code=error.code)
        return self.view(card["id"])

    def _exclusive(self, card_id, path):
        with self.store.connection() as con:
            row = con.execute("SELECT r.card_id FROM workspace_repositories r JOIN cards c ON c.id=r.card_id "
                              "WHERE r.path=? AND r.card_id<>? AND r.state<>'error' AND c.deleted_at IS NULL",
                              (str(Path(path).resolve()), card_id)).fetchone()
        if row:
            raise WorkspaceError("该目录已由另一张卡使用，不能作为独立副本接入", "shared_repository")

    def _adopt(self, card_id, repo_id, repo, path):
        self._exclusive(card_id, path)
        proof = G.identity(path, repo["url"])
        info = G.head(path)
        self._write(card_id, repo_id, path, "ready", identity=proof, base_sha=info["sha"],
                    base_branch=info["branch"], kind="adopted", source_path=None)

    @staticmethod
    def _verify(record, repo):
        proof = G.identity(record["path"], repo["url"])
        if record.get("identity") != proof:
            raise WorkspaceError("仓库目录身份已变化，请核对后重新接入", "repository_changed")

    def _source(self, binding, repo_id, repo):
        seed = binding["seeds"].get(repo_id)
        if seed:
            # A recorded SHA is immutable, including after the source advances.
            G.identity(seed["path"], repo["url"])
            G.git(seed["path"], "cat-file", "-e", seed["sha"] + "^{commit}")
            # Older snapshots did not record tracking. Resolve the recorded
            # source branch, even if that checkout has since switched branches.
            return seed if "upstream" in seed else {
                **seed, "upstream": G.upstream(seed["path"], repo["url"], seed["branch"])
                if seed.get("branch") else None}
        if binding["source_card_id"]:
            try:
                source_card = self.card(binding["source_card_id"])
            except WorkspaceError as error:
                if error.code == "card_not_found":
                    return None
                raise
            source_binding = self.binding(source_card["id"])
            if source_binding:
                path = self.repository_path(source_binding, repo_id, repo)
            else:
                path = safe_path(source_card["worktree"] or source_card["cwd"], repo["path"])
            if repo.get("supplemental"):
                record = self.records(source_card["id"]).get(repo_id)
                if not record:
                    return None
                if record["state"] != "ready":
                    raise WorkspaceError("来源仓库尚未准备成功，请先重试", "repository_not_ready")
                self._verify(record, repo)
            if path.exists():
                G.identity(path, repo["url"])
                tip = G.head(path)
                return {**tip, "path": str(path), "card_id": source_card["id"],
                        "upstream": G.upstream(path, repo["url"], tip["branch"]) if tip["branch"] else None,
                        "dirty": G.status(path)["dirty"]}
        return None

    def ensure(self, identity, repo_id=None, *, group=None, bases=None, allow_archived=False):
        if (repo_id is not None and not isinstance(repo_id, str)
                or group is not None and not isinstance(group, str)
                or bases is not None and (not isinstance(bases, dict)
                    or any(not isinstance(k, str) or not isinstance(v, str) or not v
                           for k, v in bases.items()))):
            raise WorkspaceError("仓库、组和起始分支必须是字符串", "invalid_request", 400)
        card = self.card(identity, active=True)
        binding = self.resolve(card)
        if not binding:
            raise WorkspaceError("未找到 .workspace.yaml", "manifest_required", 400)
        repos = self.definitions(binding)
        if bool(repo_id) == bool(group):
            raise WorkspaceError("请选择一个仓库或显式仓库组", "invalid_request", 400)
        if group:
            spec = binding["manifest"].get("groups", {}).get(group)
            if not spec:
                raise WorkspaceError("仓库组不存在", "unknown_group", 400)
            selected = spec["repositories"]
        else:
            selected = [repo_id]
        order = []
        def include(key):
            if key not in repos:
                raise WorkspaceError("仓库未登记；清单外仓库请用 stray repo add", "unknown_repository", 400)
            if repos[key].get("parent"):
                include(repos[key]["parent"])
            if key not in order:
                order.append(key)
        for key in selected:
            include(key)
        if not binding["snapshot_id"]:
            self.attach(card["id"])
            binding = self.binding(card["id"])
        with self.lock(card["id"]):
            for key in order:
                self._ensure_one(card, binding, key, repos[key], (bases or {}).get(key), allow_archived)
        return self.view(card["id"], refresh=True)

    def _ensure_one(self, card, binding, key, repo, base, allow_archived):
        self.card(card["id"], active=True)
        path = self.repository_path(binding, key, repo)
        record = self.records(card["id"]).get(key)
        self._exclusive(card["id"], path)
        if repo.get("supplemental"):
            self._check_extra_path(binding, key, path)
            self._check_ignored(Path(binding["root"]), path)
        if record and record["state"] == "ready":
            self._verify(record, repo)
            self._ensure_upstream(record, repo)
            return
        if record and record.get("staging"):
            recovered = self._recover_prepare(card["id"], key, repo, path, record)
            if recovered:
                self._ensure_upstream(record, repo)
                return
        if path.exists():
            self._adopt(card["id"], key, repo, path)
            return
        if repo.get("archived") and not allow_archived:
            raise WorkspaceError("历史仓库仅供查阅；请显式选择启用历史仓库", "archived_repository")
        source = self._source(binding, key, repo)
        if not source and not base:
            raise WorkspaceError(f"{key} 没有来源，请明确远端分支", "base_required", 400)
        parent = repo.get("parent")
        enclosing = safe_path(binding["root"], binding["manifest"]["repositories"][parent]["path"]) if parent else Path(binding["root"])
        self._check_ignored(enclosing, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix="." + path.name + ".prepare-", dir=path.parent))
        details = {"kind": "created", "base_sha": source["sha"] if source else None,
                   "base_branch": source.get("branch") if source else base,
                   "source_path": source["path"] if source else None,
                   "source_card_id": source.get("card_id") if source else None,
                   "upstream": source.get("upstream") if source else {"branch": base},
                   "source_dirty": source.get("dirty", False) if source else False}
        details["staging"] = {"path": str(staging), **self._directory_identity(staging)}
        try:
            self._write(card["id"], key, path, "preparing", **details)
            tip = G.prepare(staging, repo["url"], "worktree-" + hashlib.sha256(card["id"].encode()).hexdigest()[:12],
                            source=details["source_path"], sha=details["base_sha"], base=base,
                            tracking=details["upstream"])
            details["base_sha"] = tip["sha"]
            details["staging_git"] = G.identity(staging, repo["url"])
            # This receipt makes the rename/SQLite boundary recoverable without
            # adopting an unrelated directory or losing the original source SHA.
            self._write(card["id"], key, path, "preparing", **details)
            self.card(card["id"], active=True)
            if path.exists() or self.repository_path(binding, key, repo) != path:
                raise WorkspaceError("准备期间目标目录发生变化", "path_conflict")
            os.rename(staging, path)
            self._write(card["id"], key, path, "ready", identity=G.identity(path, repo["url"]), **details)
        except Exception as error:
            self._write(card["id"], key, path, "error", error=str(error), **details)
            raise
        finally:
            if staging.is_dir() and self._directory_identity(staging) == {
                    k: details["staging"][k] for k in ("device", "inode")}:
                shutil.rmtree(staging)

    def _ensure_upstream(self, record, repo):
        # Only repair Stray-created branches. Adoption or a user's later branch
        # switch is not permission to change that branch's tracking policy.
        path = record["path"]
        branch = "worktree-" + hashlib.sha256(record["card_id"].encode()).hexdigest()[:12]
        if (record.get("kind") != "created" or G.head(path)["branch"] != branch
                or G.has_upstream(path, branch)):
            return
        tracking = record.get("upstream")
        source = record.get("source_path")
        if "upstream" not in record:
            if source:
                if not Path(source).is_dir() or not record.get("base_branch"):
                    return
                G.identity(source, repo["url"])
                tracking = G.upstream(source, repo["url"], record["base_branch"])
            elif record.get("base_branch"):
                tracking = {"branch": record["base_branch"]}
        G.ensure_upstream(path, repo["url"], branch, tracking, source=source)

    @staticmethod
    def _directory_identity(path):
        stat = path.lstat()
        if path.is_symlink() or not path.is_dir():
            raise WorkspaceError("准备目录身份已变化，未执行清理", "staging_changed")
        return {"device": stat.st_dev, "inode": stat.st_ino}

    def _recover_prepare(self, card_id, key, repo, path, record):
        receipt = record["staging"]
        staging = Path(receipt["path"])
        proof = {k: receipt[k] for k in ("device", "inode")}
        if staging.parent != path.parent or not staging.name.startswith("." + path.name + ".prepare-"):
            raise WorkspaceError("准备目录记录不匹配，未执行清理", "staging_changed")
        if staging.exists() or staging.is_symlink():
            if self._directory_identity(staging) != proof:
                raise WorkspaceError("准备目录身份已变化，未执行清理", "staging_changed")
            shutil.rmtree(staging)
        if path.exists() and self._directory_identity(path) == proof:
            identity = G.identity(path, repo["url"])
            saved = record.get("staging_git", {})
            if any(identity.get(k) != saved.get(k) for k in ("device", "inode")):
                raise WorkspaceError("已准备仓库身份已变化", "repository_changed")
            details = json.loads(record["details_json"])
            details.pop("error", None)
            self._write(card_id, key, path, "ready", **{**details, "identity": identity})
            return True
        return False

    def git_status(self, card_id, repo_id, path, repo, record=None, refresh=False):
        cache_key = (card_id, repo_id)
        with self._cache_lock:
            cached = self._cache.get(cache_key)
        if cached and not refresh and time.monotonic() - cached[0] < 15:
            return cached[1]
        try:
            if record:
                self._verify(record, repo)
            elif repo:
                G.identity(path, repo["url"])
            value = G.status(path, (record or {}).get("base_sha"))
        except (WorkspaceError, OSError) as error:
            value = {"state": "unknown", "error": str(error)}
        value["observed_at"] = time.time()
        with self._cache_lock:
            self._cache[cache_key] = (time.monotonic(), value)
        return value

    def view(self, identity, refresh=False):
        card = self.card(identity)
        binding = self.resolve(card)
        result = {"card_id": card["id"], "card_name": card["name"], "enabled": bool(binding),
                  "family": self.family(card), "active": card["work_state"] == "active"}
        if not binding:
            return result
        records = self.records(card["id"])
        source_card = None
        if binding["source_card_id"]:
            try:
                source_card = self.card(binding["source_card_id"])
            except WorkspaceError as error:
                if error.code != "card_not_found":
                    raise
        source_binding = self.binding(source_card["id"]) if source_card else None
        source_records = self.records(source_card["id"]) if source_card else {}
        source_root = (source_binding["root"] if source_binding else
                       source_card["worktree"] or source_card["cwd"]) if source_card else None
        rows = []
        for key, repo in self.definitions(binding).items():
            record = records.get(key)
            path = self.repository_path(binding, key, repo, records)
            row = {"id": key, **repo, "path": path.relative_to(binding["root"]).as_posix(),
                   "state": record["state"] if record else "inactive"}
            seed = binding["seeds"].get(key)
            source_path = (self.repository_path(source_binding, key, repo, source_records) if source_binding
                           else safe_path(source_root, repo["path"]) if source_root else None)
            source_exists = bool(source_path and source_path.is_dir())
            if repo.get("supplemental"):
                source_record = source_records.get(key)
                source_exists = bool(source_exists and source_record and source_record["state"] == "ready")
            row["start"] = {"requires_base": not (seed or source_exists or path.exists()),
                            "sha": seed.get("sha") if seed else None,
                            "source_card_name": source_card["name"] if source_card else None,
                            "dirty": seed.get("dirty", False) if seed else False}
            if record:
                row.update({k: v for k, v in record.items() if k not in ("details_json", "path", "repo_id")})
                row["absolute_path"] = record["path"]
                if record["state"] == "ready":
                    row["git"] = self.git_status(card["id"], key, record["path"], repo, record, refresh)
            elif path.exists():
                row["absolute_path"] = str(path)
                row["git"] = self.git_status(card["id"], key, str(path), repo, refresh=refresh)
                row["state"] = "ready" if row["git"]["state"] == "ready" else "error"
            rows.append(row)
        discovery_key = (card["id"], "$discovery")
        with self._cache_lock:
            cached = self._cache.get(discovery_key)
        if not cached or refresh or time.monotonic() - cached[0] >= 15:
            discovered = E.discover(binding["root"], [str(Path(binding["root"]) / r["path"]) for r in rows])
            with self._cache_lock:
                self._cache[discovery_key] = (time.monotonic(), discovered)
        else:
            discovered = cached[1]
        return {**result, "name": binding["manifest"]["name"], "root": binding["root"],
                "snapshot_id": binding["snapshot_id"], "revision": binding["revision"],
                "repositories": rows, "groups": binding["manifest"].get("groups", {}),
                "unregistered": discovered[0], "discovery_errors": discovered[1],
                "context_git": self.git_status(card["id"], "$context", binding["root"], {}, refresh=refresh)}

    def file_diff(self, identity, repo_id, path, staged=False):
        card = self.card(identity)
        binding = self.resolve(card)
        if not binding:
            raise WorkspaceError("未找到 .workspace.yaml", "manifest_required", 400)
        if repo_id == "$context":
            root = binding["root"]
        else:
            record = self.records(card["id"]).get(repo_id)
            repo = self.definitions(binding).get(repo_id)
            if not repo or record and record["state"] != "ready":
                raise WorkspaceError("仓库尚未准备", "repository_not_ready")
            root = self.repository_path(binding, repo_id, repo)
            if record:
                self._verify(record, repo)
            else:
                G.identity(root, repo["url"])
        return {"card_id": card["id"], "repo_id": repo_id, "path": path, "diff": G.diff(root, path, staged)}

    def summaries(self):
        """No Git or filesystem work on the dashboard hot read."""
        with self.store.connection() as con:
            rows = con.execute("SELECT w.card_id,s.manifest_json,COUNT(r.repo_id) AS count "
                               "FROM card_workspaces w JOIN workspace_snapshots s ON s.id=w.snapshot_id "
                               "LEFT JOIN workspace_repositories r ON r.card_id=w.card_id AND r.state='ready' "
                               "GROUP BY w.card_id").fetchall()
        return {r["card_id"]: {"enabled": True, "name": json.loads(r["manifest_json"])["name"],
                               "active_repositories": r["count"]} for r in rows}

    def cleanup_guard(self, identity, deleting_root, *, locked=False):
        card = self.card(identity)
        binding = self.binding(card["id"])
        if not binding or not deleting_root:
            return None
        with contextlib.nullcontext() if locked else self.lock(card["id"]):
            reasons, unknown = [], []
            known = self.records(card["id"])
            definitions = self.definitions(binding)
            paths = set()
            for key, record in known.items():
                try:
                    repo = definitions.get(key)
                    if not repo:
                        raise WorkspaceError("仓库定义缺失，请先核验")
                    path = self.repository_path(binding, key, repo, known)
                    if str(path) != record["path"]:
                        raise WorkspaceError("仓库目录已改变")
                    if record["state"] != "ready":
                        staging = record.get("staging", {}).get("path")
                        if (not path.exists() and not path.is_symlink()
                                and not (staging and os.path.lexists(staging))):
                            continue  # Failed preparation left no data to delete.
                        raise WorkspaceError("仓库准备尚未成功，请先重试并核验目录")
                    self._exclusive(card["id"], path)
                    self._verify(record, repo)
                    paths.add(str(path))
                    reasons.extend(f"{key}：{r}" for r in G.cleanup_reasons(
                        path, record.get("source_path"), deleting_root))
                except (WorkspaceError, OSError) as error:
                    unknown.append(f"{key}：{error}")
            # Ignored repos do not appear in the outer `git status`. Never delete
            # an unregistered one just because that status happened to be clean.
            visited = 0
            def unreadable(error):
                unknown.append(f"无法检查目录：{error.filename}")
            for directory, dirs, files in os.walk(deleting_root, followlinks=False, onerror=unreadable):
                visited += 1
                if visited > 20000:
                    unknown.append("目录太大，未完成清理检查")
                    break
                bare = "HEAD" in files and "objects" in dirs and "refs" in dirs
                if ".git" in dirs or ".git" in files or bare:
                    if str(Path(directory).resolve()) != str(Path(deleting_root).resolve()) and str(Path(directory).resolve()) not in paths:
                        unknown.append(f"尚未登记的 Git 仓库：{directory}")
                    if ".git" in dirs:
                        dirs.remove(".git")
                    if bare:
                        dirs[:] = []
            return {"reasons": reasons + unknown, "unknown": bool(unknown), "dirty": bool(reasons)}
