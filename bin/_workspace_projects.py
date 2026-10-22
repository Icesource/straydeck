"""Card-local IDE entry points, independent of manifest adoption.

The directory opened by IDEA may be a module; its Git history belongs to the
enclosing repository. Discovery is read-only and runs only on an explicit view.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree

import _workspace_extras as E
import _workspace_git as G
from _workspace_manifest import WorkspaceError, safe_path


def idea_command():
    launcher = shutil.which("idea")
    if not launcher:
        for candidate in (Path.home() / ".local/bin/idea",
                          Path.home() / "Library/Application Support/JetBrains/Toolbox/scripts/idea"):
            if candidate.is_file() and os.access(candidate, os.X_OK):
                launcher = str(candidate)
                break
    if launcher:
        return [launcher]
    if sys.platform == "darwin":
        for directory in (Path.home() / "Applications", Path("/Applications")):
            for name in ("IntelliJ IDEA.app", "IntelliJ IDEA CE.app"):
                app = directory / name
                if app.is_dir():
                    return ["/usr/bin/open", "-a", str(app)]
    raise WorkspaceError("未找到 IDEA，请安装 IDEA 或启用 Toolbox 的 idea 命令", "idea_not_found", 503)


class Projects:
    def __init__(self, workspaces):
        self.workspaces = workspaces
        self.store = workspaces.store

    def location(self, identity):
        card = self.workspaces.card(identity)
        binding = self.workspaces.binding(card["id"])
        location = binding["root"] if binding else card["worktree"] or card["cwd"]
        if not location or not Path(location).is_dir():
            raise WorkspaceError("这张卡的工作目录不存在", "workspace_missing", 404)
        return card, Path(location).resolve(), binding

    @staticmethod
    def directory(root, relative):
        if not isinstance(relative, str) or not relative:
            raise WorkspaceError("请选择本卡内的项目目录", "invalid_request", 400)
        path = root if relative == "." else safe_path(root, relative)
        if not path.is_dir():
            raise WorkspaceError("项目目录已不存在，请重新选择", "project_missing", 404)
        return path

    def selected(self, card_id):
        # The last successful user command already records this preference.
        with self.store.connection() as con:
            row = con.execute("SELECT payload_json FROM events WHERE card_id=? AND type=? "
                              "ORDER BY seq DESC LIMIT 1", (card_id, "ProjectOpenedInIDEA")).fetchone()
        return json.loads(row[0]).get("path") if row else None

    def view(self, identity):
        card, root, binding = self.location(identity)
        paths = {".": {"path": ".", "name": root.name, "kind": "directory"}}
        errors = []

        def add(relative, kind, description=""):
            try:
                path = self.directory(root, relative)
            except WorkspaceError:
                return
            paths[relative] = {"path": relative, "name": path.name,
                               "kind": kind, "description": description}

        definitions = self.workspaces.definitions(binding) if binding else {}
        for key, repo in definitions.items():
            path = self.workspaces.repository_path(binding, key, repo)
            relative = path.relative_to(root).as_posix()
            add(relative, "repository", repo.get("description", ""))
            for component in repo.get("components", {}).values():
                add(relative + "/" + component["path"], "module", component.get("description", ""))
        discovered, errors = E.discover(root, [])
        for repo in discovered:
            add(repo["path"], "repository")

        # Maven declares its module graph. Read those descriptors instead of
        # recursively walking build outputs or executing a build tool.
        pending, visited = list(paths), set()
        while pending and len(visited) < 500:
            relative = pending.pop(0)
            if relative in visited:
                continue
            visited.add(relative)
            pom = self.directory(root, relative) / "pom.xml"
            try:
                if not pom.is_file() or pom.is_symlink():
                    continue
                with pom.open("rb") as stream:
                    data = stream.read(1024 * 1024 + 1)
                if len(data) > 1024 * 1024:
                    errors.append(f"未展开过大的 Maven 描述文件：{relative}/pom.xml")
                    continue
                document = ElementTree.fromstring(data)
                # Maven namespaces are optional in small/legacy projects.
                for element in document.iter():
                    if element.tag.rsplit("}", 1)[-1] != "modules":
                        continue
                    for module in element:
                        if module.tag.rsplit("}", 1)[-1] != "module":
                            continue
                        name = (module.text or "").strip()
                        candidate = (pom.parent / name).resolve()
                        if not name or not candidate.is_relative_to(root):
                            continue
                        child = candidate.relative_to(root).as_posix()
                        add(child, "module")
                        if child in paths and child not in visited:
                            pending.append(child)
            except (OSError, ElementTree.ParseError, WorkspaceError) as error:
                errors.append(f"未展开 {relative}/pom.xml：{error}")
        if pending:
            errors.append("模块较多，可直接填写本卡内的项目目录")
        selected = self.selected(card["id"])
        if selected and selected not in paths:
            add(selected, "directory")
        return {"card_id": card["id"], "root": str(root), "selected": selected,
                "projects": sorted(paths.values(), key=lambda p: (p["path"] == ".", p["path"])),
                "warnings": errors}

    def detail(self, identity, relative):
        card, root, _ = self.location(identity)
        path = self.directory(root, relative)
        result = {"card_id": card["id"], "path": relative, "absolute_path": str(path),
                  "repository": None, "branch": None, "commit": None}
        top = G.git(path, "rev-parse", "--show-toplevel", optional=True)
        if not top:
            return result
        repository = Path(top.strip()).resolve()
        branch = G.git(repository, "symbolic-ref", "--short", "-q", "HEAD", optional=True)
        result.update(repository=str(repository), branch=branch.strip() if branch else None)
        if G.git(repository, "rev-parse", "--verify", "HEAD", optional=True) is None:
            return result
        scope = path.relative_to(repository).as_posix()
        latest = G.git(repository, "log", "-1", "--format=%H%x00%s", "--", ":(literal)" + scope).strip()
        if latest:
            sha, subject = latest.split("\0", 1)
            result["commit"] = {"sha": sha, "subject": subject}
        return result

    def open(self, identity, relative):
        card, root, _ = self.location(identity)
        path = self.directory(root, relative)
        command = idea_command()
        try:
            done = subprocess.run([*command, str(path)], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=10, start_new_session=True)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise WorkspaceError(f"IDEA 启动请求未完成：{error}", "idea_launch_failed", 503) from error
        if done.returncode:
            raise WorkspaceError("IDEA 启动失败：" + done.stderr.decode("utf-8", "replace")[-1000:],
                                 "idea_launch_failed", 503)
        with self.store.transaction() as con:
            self.store._event(con, "ProjectOpenedInIDEA", card_id=card["id"],
                              payload={"path": relative, "absolute_path": str(path)})
        return {"card_id": card["id"], "path": relative, "absolute_path": str(path), "opened": True}
