"""HTTP adapter and launch integration for manifest workspaces."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse
from pathlib import Path

from _card_workspace import Workspaces
from _workspace_manifest import WorkspaceError
from _workspace_projects import Projects

_services = {}

def service(store):
    if store is None:
        raise WorkspaceError("工作区存储暂不可用", "control_plane_unavailable", 503)
    key = str(store.path)
    if key not in _services:
        _services[key] = Workspaces(store)
    return _services[key]


def launch(store, card_id, *, cwd=None, source=None):
    return service(store).attach_new(card_id, cwd=cwd, source=source)


def prompt(store, card_id):
    binding = service(store).binding(card_id)
    if not binding:
        return ""
    return (
        "\n[Stray 工作区] 本卡已接入 .workspace.yaml 的固定清单。"
        f"本卡根目录：{binding['root']}。需要源码仓时，先执行 "
        f"`stray repo ensure <仓库标识> --card {card_id}`；没有来源时用 "
        "`--base <明确的远端分支>`。`stray workspace show` 查看目录和已启用仓。"
        "清单外仓库用 `stray repo add <Git URL> --base <明确的远端分支>`，"
        "统一准备到本卡 external/ 下并登记；已有来源可省略 --base。"
        "已有清单外仓库用 `stray repo add <Git URL> --adopt <卡内相对目录>` 原地接入。"
        "只在返回的本卡仓库目录内开发；继承起点仅含已提交代码。"
        "准备仓库不授予推送权限，交付目标仍按用户指令确定。"
    )


class WorkspaceAPI:
    def _workspace_result(self, action):
        try:
            return self._reply(200, action())
        except WorkspaceError as error:
            return self._reply(error.status, {"error": error.code, "hint": str(error)})
        except (OSError, ValueError) as error:
            return self._reply(400, {"error": "workspace_request_failed", "hint": str(error)})

    def _handle_workspace(self):
        query = parse_qs(urlparse(self.path).query)
        return self._workspace_result(lambda: self._workspace_service().view(
            query.get("card", [""])[0], refresh=query.get("refresh") == ["1"]))

    def _handle_workspace_diff(self):
        query = parse_qs(urlparse(self.path).query)
        return self._workspace_result(lambda: self._workspace_service().file_diff(
            query.get("card", [""])[0], query.get("repo", [""])[0],
            query.get("path", [""])[0], query.get("staged") == ["1"]))

    def _handle_workspace_projects(self):
        query = parse_qs(urlparse(self.path).query)
        return self._workspace_result(lambda: Projects(self._workspace_service()).view(
            query.get("card", [""])[0]))

    def _handle_workspace_project(self):
        query = parse_qs(urlparse(self.path).query)
        return self._workspace_result(lambda: Projects(self._workspace_service()).detail(
            query.get("card", [""])[0], query.get("path", [""])[0]))

    def _handle_workspace_open_idea(self, body):
        if not isinstance(body, dict):
            return self._reply(400, {"error": "invalid_request", "hint": "需要卡片和项目目录"})
        return self._workspace_result(lambda: Projects(self._workspace_service()).open(
            body.get("card"), body.get("path")))

    def _handle_workspace_attach(self, body):
        return self._workspace_result(lambda: self._workspace_service().attach(body.get("card"), body.get("manifest")))

    def _handle_workspace_ensure(self, body):
        if not isinstance(body.get("bases", {}), dict):
            return self._reply(400, {"error": "invalid_request", "hint": "bases 必须是仓库到分支的映射"})
        return self._workspace_result(lambda: self._workspace_service().ensure(
            body.get("card"), body.get("repo"), group=body.get("group"),
            bases=body.get("bases"), allow_archived=body.get("allow_archived") is True))

    def _handle_workspace_add(self, body):
        return self._workspace_result(lambda: self._workspace_service().add(
            body.get("card"), body.get("url"), base=body.get("base"), adopt=body.get("adopt")))

    def _handle_subcard_close(self, body):
        try:
            identity = self._subcard_identity(body.get("id") or body.get("sid"))
            if not identity.get("card_id"):
                return super()._handle_subcard_close(body)
            svc = self._workspace_service()
            card_id = identity["card_id"]
            binding = svc.binding(card_id)
            if not binding:
                return super()._handle_subcard_close(body)
            # This lock spans the existing close command, including tombstoning
            # and filesystem cleanup, so ensure cannot race the deletion guard.
            with svc.lock(card_id):
                # Force is the user's acceptance of losing the whole worktree,
                # including unregistered repositories or unverifiable Git data.
                # Keep the lock and the close command's exact terminal ownership.
                if not body.get("force") and Path(binding["root"]).is_dir():
                    guard = svc.cleanup_guard(card_id, binding["root"], locked=True)
                    if guard and guard["reasons"]:
                        return self._reply(409, {"error": "workspace_cleanup_blocked",
                            "needs_confirm": True, "hint": "；".join(guard["reasons"]),
                            **guard})
                return super()._handle_subcard_close(body)
        except WorkspaceError as error:
            return self._reply(error.status, {"error": error.code, "hint": str(error)})

    def _handle_subcard_merge(self, body):
        return self._workspace_merge_guard(body, super()._handle_subcard_merge)

    def _handle_subcard_land(self, body):
        return self._workspace_merge_guard(body, super()._handle_subcard_land)

    def _workspace_merge_guard(self, body, callback):
        try:
            svc = self._workspace_service()
            target = body.get("id") or body.get("sid") or body.get("sub_sid") or body.get("merge_sid")
            if not target:
                return callback(body)
            card = svc.card(target)
            if svc.binding(card["id"]):
                return self._reply(409, {"error": "workspace_delivery_not_supported",
                    "hint": "该卡包含多个仓库，请在工作区面板查看各仓改动，并按明确目标逐仓交付。"})
        except WorkspaceError as error:
            if error.code != "card_not_found":
                return self._reply(error.status, {"error": error.code, "hint": str(error)})
        return callback(body)
