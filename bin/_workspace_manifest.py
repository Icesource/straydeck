"""Project-neutral workspace manifests. No Card state is written into the project."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from _vendor import yaml


class WorkspaceError(Exception):
    def __init__(self, message: str, code: str = "workspace_error", status: int = 409):
        super().__init__(message)
        self.code, self.status = code, status


class ManifestLoader(yaml.SafeLoader):
    """The manifest subset uses JSON scalars, not YAML 1.1 yes/on/timestamps."""
    yaml_implicit_resolvers = {}


ManifestLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$"), list("tf"))
ManifestLoader.add_implicit_resolver(
    "tag:yaml.org,2002:int", re.compile(r"^-?(?:0|[1-9][0-9]*)$"), list("-0123456789"))
ManifestLoader.add_implicit_resolver(
    "tag:yaml.org,2002:null", re.compile(r"^(?:null|~|)$"), ["n", "~", ""])


def _mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if not isinstance(key, str) or key in result or key == "<<":
            raise WorkspaceError(f"清单键重复或不是字符串：{key}", "invalid_manifest", 400)
        result[key] = loader.construct_object(value_node)
    return result


ManifestLoader.add_constructor("tag:yaml.org,2002:map", _mapping)


def relative_path(value):
    if (not isinstance(value, str) or not value or "\\" in value or "\0" in value
            or any(ord(c) < 32 for c in value) or value.startswith("/")
            or any(p in ("", ".", "..", ".git") for p in value.split("/"))):
        raise WorkspaceError(f"无效的相对目录：{value!r}", "invalid_manifest", 400)
    return value


def safe_path(root, relative):
    """Check lexical AND real containment, including symlinked parent directories."""
    relative_path(relative)
    root = Path(root).resolve()
    path = root / relative
    if not path.resolve().is_relative_to(root) or path.resolve() == root:
        raise WorkspaceError(f"目录越出工作区：{relative}", "path_conflict")
    # Even an in-tree alias can bind two repositories to the same index.
    if any(p.is_symlink() for p in [path, *list(path.parents)[:len(PurePosixPath(relative).parts)-1]]):
        raise WorkspaceError(f"仓库目录不能通过符号链接复用：{relative}", "path_conflict")
    return path


def remote_key(value):
    """Normalize transport syntax only; never guess that different hosts are aliases."""
    if not isinstance(value, str) or not value or value.startswith("-") or re.search(r"[\x00-\x20]", value):
        raise WorkspaceError("无效的仓库地址", "invalid_manifest", 400)
    if "://" in value:
        parsed = urlparse(value)
        if parsed.scheme not in ("ssh", "https", "http", "git", "file"):
            raise WorkspaceError("不支持该 Git 传输协议", "invalid_manifest", 400)
        if parsed.scheme == "file":
            return "file:" + str(Path(parsed.path).resolve())
        if not parsed.hostname or parsed.query or parsed.fragment:
            raise WorkspaceError("无效的仓库地址", "invalid_manifest", 400)
        return (parsed.hostname.lower() + (f":{parsed.port}" if parsed.port else "")
                + "/" + parsed.path.strip("/").removesuffix(".git"))
    match = re.fullmatch(r"(?:[^/@:]+@)?([^/:]+):(.+)", value)
    if match:
        return match[1].lower() + "/" + match[2].strip("/").removesuffix(".git")
    if value.startswith("/"):
        return "file:" + str(Path(value).resolve())
    raise WorkspaceError("仓库地址必须是明确的 Git URL", "invalid_manifest", 400)


def parse(text: str):
    if len(text.encode("utf-8")) > 256 * 1024:
        raise WorkspaceError("清单超过 256 KiB", "invalid_manifest", 400)
    try:
        for token in yaml.scan(text, Loader=ManifestLoader):
            if isinstance(token, (yaml.tokens.AnchorToken, yaml.tokens.AliasToken, yaml.tokens.TagToken)):
                raise WorkspaceError("清单不支持锚点、别名或显式标签", "invalid_manifest", 400)
        result = yaml.load(text, Loader=ManifestLoader)
    except yaml.YAMLError as error:
        raise WorkspaceError(f"清单 YAML 无效：{error}", "invalid_manifest", 400) from error
    if not isinstance(result, dict) or type(result.get("schema_version")) is not int or result["schema_version"] != 1:
        raise WorkspaceError("清单需要 schema_version: 1", "invalid_manifest", 400)
    if not isinstance(result.get("name"), str) or not result["name"].strip():
        raise WorkspaceError("清单缺少工作区名称", "invalid_manifest", 400)
    repos = result.get("repositories")
    if not isinstance(repos, dict) or not repos or len(repos) > 256:
        raise WorkspaceError("repositories 需要包含 1–256 个仓库", "invalid_manifest", 400)
    paths = set()
    for key, repo in repos.items():
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", key) or not isinstance(repo, dict):
            raise WorkspaceError("无效的仓库标识或描述", "invalid_manifest", 400)
        path = relative_path(repo.get("path"))
        if path in paths:
            raise WorkspaceError(f"仓库目录重复：{path}", "invalid_manifest", 400)
        paths.add(path)
        remote_key(repo.get("url"))
        if type(repo.get("archived", False)) is not bool:
            raise WorkspaceError(f"{key}.archived 必须是 true/false", "invalid_manifest", 400)
        components = repo.get("components", {})
        if not isinstance(components, dict):
            raise WorkspaceError(f"{key}.components 必须是映射", "invalid_manifest", 400)
        for component in components.values():
            if not isinstance(component, dict):
                raise WorkspaceError("组件需要 path", "invalid_manifest", 400)
            relative_path(component.get("path"))
    for key, repo in repos.items():
        parents = [(k, r) for k, r in repos.items() if repo["path"].startswith(r["path"] + "/")]
        expected = max(parents, key=lambda pair: len(pair[1]["path"]))[0] if parents else None
        if repo.get("parent") != expected:
            raise WorkspaceError(f"{key}.parent 必须是 {expected!r}", "invalid_manifest", 400)
        replacement = repo.get("replaced_by")
        if replacement is not None and (not isinstance(replacement, dict)
                or replacement.get("repository") not in repos
                or replacement.get("component") not in repos[replacement["repository"]].get("components", {})):
            raise WorkspaceError(f"{key}.replaced_by 无效", "invalid_manifest", 400)
    groups = result.get("groups", {})
    if not isinstance(groups, dict):
        raise WorkspaceError("groups 必须是映射", "invalid_manifest", 400)
    for key, group in groups.items():
        if (not isinstance(group, dict) or group.get("selection") != "explicit"
                or not isinstance(group.get("repositories"), list) or not group["repositories"]
                or any(not isinstance(r, str) or r not in repos for r in group["repositories"])):
            raise WorkspaceError(f"显式仓库组 {key} 无效", "invalid_manifest", 400)
    return result


def load(path):
    if not isinstance(path, (str, Path)):
        raise WorkspaceError("清单路径必须是字符串", "invalid_request", 400)
    path = Path(path)
    try:
        with path.open(encoding="utf-8") as stream:
            text = stream.read(256 * 1024 + 1)
    except (OSError, UnicodeError) as error:
        raise WorkspaceError(f"无法读取清单：{path}", "manifest_unavailable", 400) from error
    return parse(text)


def digest(manifest):
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
