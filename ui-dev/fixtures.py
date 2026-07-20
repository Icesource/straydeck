"""UI 沙盒的假数据(纯 mock,不接后端)。

设计意图(用户 2026-07-14「UI/前端先行」):做任何大功能前,先在这里把 UI 设计敲定。
新功能要新的 UI 状态 → 往这里加/改一张卡,`mock-serve.py` 刷新即见,不碰 serve/真数据。

【全是假数据,脱敏、可入仓】—— 工作区名/卡名/MR 号都是编的,别放真实内网信息。
band 由 build_live() 里每张卡的 live 状态 + 卡自身 status/parked/sealed 决定(见
cockpit.html `bandFor`)。时间戳都相对「现在」算,所以卡永远稳定落在设计的分带里。
"""
from datetime import datetime, timezone, timedelta


def _iso(minutes_ago=0, days_ahead=0):
    t = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago) + timedelta(days=days_ahead)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


# ── 卡片(mindmap.workspaces[].initiatives[]);sid 用来关联 live ──────────────
def build_data():
    return {
        "agents": {"available": ["claude", "codex"], "default": "claude"},
        "claude_ok": True,
        "config": {
            "lang": "zh", "version": "mock-dev",
            "term_theme": {"key": "tokyo-night"},
            "main_workspaces": ["acme-web", "acme-api"],
            "happy_terminal": False,
        },
        "cost_alarm": None,
        "lifecycle": {"state": "running"},
        "sync": {"state": "ok"},
        "locations": {"by_session_id": {}},
        "merge_jobs": [],
        "archived": [{
            "id": "arch-1", "name": "旧版数据导出工具", "sessions": ["s-arch1"],
            "status": "done", "sealed": True, "last_activity_at": _iso(60 * 24 * 20),
            "summary": "已被新导出服务替代,封存。", "artifacts": [], "tasks": [],
        }],
        "mindmap": {
            "generated_at": _iso(0), "schema_version": 2,
            "workspaces": [
                {"name": "acme-web", "cwd": "~/work/acme-web", "last_activity_at": _iso(3),
                 "initiatives": [
                    # 等你 —— 带 reason + 资源(MR opened / CR under_review)+ 里程碑
                    {"id": "c1", "name": "重构登录页表单校验", "agent": "claude",
                     "sessions": ["s1"], "status": "in_progress",
                     "level": "milestone", "level_set_at": _iso(120),
                     "last_activity_at": _iso(20),
                     "progress": "已把校验规则抽成独立模块,正等你定 MR 拆分粒度。",
                     "summary": "登录页表单校验重构:规则模块化 + 错误态统一。",
                     "next_step": "确认 MR 拆分方案后补集成测试。",
                     "awaiting_user": "拆成两个 MR 还是一个?",
                     "subtitle": None, "blockers": [], "tasks": [],
                     "code_location": {"branch": "feat/login-validate", "is_worktree": False},
                     "artifacts": [
                        {"type": "codereview", "ref_id": "!4821", "title": "重构登录表单校验",
                         "status": "opened", "url": "https://example.test/mr/4821",
                         "last_mentioned_at": _iso(25)},
                        {"type": "change", "ref_id": "33001", "title": "登录页变更单",
                         "status": "UNDER_REVIEW", "last_mentioned_at": _iso(40)},
                     ]},
                    # 在跑 —— 带一张 done_unread 子卡
                    {"id": "c2", "name": "接入支付网关 SDK", "agent": "codex",
                     "sessions": ["s2"], "status": "in_progress",
                     "level": "task", "last_activity_at": _iso(3),
                     "progress": "SDK 初始化 + 下单接口打通,正在接回调验签。",
                     "summary": "支付网关 SDK 接入。", "next_step": None,
                     "awaiting_user": None, "blockers": [], "tasks": [],
                     "artifacts": []},
                    {"id": "c2a", "name": "写支付回调的集成测试", "agent": "codex",
                     "sessions": ["s2a"], "parent_session_id": "s2", "status": "in_progress",
                     "level": "task", "last_activity_at": _iso(8),
                     "progress": "覆盖成功/失败/重复回调三条链路。",
                     "summary": "支付回调集成测试。", "artifacts": [], "tasks": []},
                    # 闲置 —— 最近开过但没在动
                    {"id": "c3", "name": "首页首屏性能优化", "agent": "claude",
                     "sessions": ["s3"], "status": "in_progress",
                     "level": "task", "last_activity_at": _iso(130),
                     "progress": "首屏 LCP 从 3.1s 降到 1.8s,还差图片懒加载。",
                     "summary": "首页性能优化。", "artifacts": [], "tasks": []},
                 ]},
                {"name": "acme-api", "cwd": "~/work/acme-api", "last_activity_at": _iso(40),
                 "initiatives": [
                    # 完成·待查看 —— MR 已合
                    {"id": "c4", "name": "订单查询接口加分页", "agent": "claude",
                     "sessions": ["s4"], "status": "done",
                     "level": "task", "last_activity_at": _iso(40),
                     "progress": "分页 + 游标 + 索引都补齐,MR 已合。",
                     "summary": "订单查询分页。", "next_step": None,
                     "artifacts": [
                        {"type": "codereview", "ref_id": "!4830", "title": "订单查询分页",
                         "status": "merged", "url": "https://example.test/mr/4830",
                         "last_mentioned_at": _iso(45)}],
                     "tasks": []},
                    # 已完成(封存)
                    {"id": "c5", "name": "数据库连接池调优", "agent": "claude",
                     "sessions": ["s5"], "status": "done", "sealed": True,
                     "level": "task", "last_activity_at": _iso(60 * 30),
                     "progress": "连接池上限 + 超时调优完成,压测通过。",
                     "summary": "DB 连接池调优。", "artifacts": [], "tasks": []},
                    # 挂起 —— 等发布窗口,2 天后自动醒
                    {"id": "c6", "name": "灰度发布脚本改造", "agent": "claude",
                     "sessions": ["s6"], "status": "in_progress",
                     "level": "task", "last_activity_at": _iso(60 * 5),
                     "parked_until": _iso(days_ahead=2), "parked_note": "等下周二发布窗口",
                     "progress": "脚本改造完,卡在发布窗口。",
                     "summary": "灰度发布脚本。", "artifacts": [], "tasks": []},
                 ]},
            ],
        },
    }


# ── /api/live 与 /api/events(SSE)的 live 状态图:sid -> {status, ...} ──────────
def build_live():
    return {
        "s1":  {"status": "needs_you", "reason": "拆成两个 MR 还是一个?", "status_since": _iso(20)},
        "s2":  {"status": "running", "status_since": _iso(3)},
        "s2a": {"status": "done_unread", "status_since": _iso(8)},
        "s3":  {"status": "idle", "status_since": _iso(130)},
        "s4":  {"status": "done_unread", "status_since": _iso(40)},
        # s5 无 live → 靠 sealed 落「已完成」;s6 无 live → 靠 parked_until 落「挂起」
    }


def build_reader_resources(card_id, origin=""):
    """Card-scoped reader fixtures for the isolated workbench sandbox."""
    origin = origin.rstrip("/")
    common = [{
        "id": f"{card_id}-mr", "card_id": card_id, "type": "url", "kind": "url",
        "resource_type": "mr", "ref_id": "!4821", "title": "登录表单校验重构",
        "subtitle": "acme-web · !4821", "status": "approved",
        "url": f"{origin}/mock/mr/{card_id}" if origin else f"/mock/mr/{card_id}", "mtime": 0,
    }, {
        "id": f"{card_id}-md", "card_id": card_id, "type": "file", "kind": "markdown",
        "title": "workbench-state.md", "subtitle": "docs/design/workbench-state.md",
        "status": "会话相关", "mtime": 1,
    }, {
        "id": f"{card_id}-diff", "card_id": card_id, "type": "diff", "kind": "diff",
        "title": "acme 工作区变更", "subtitle": ". · 3 files", "status": "未提交", "mtime": 1,
    }]
    if card_id == "c2":
        common[0].update({"title": "支付网关回调验签", "ref_id": "!4822", "subtitle": "acme-web · !4822"})
    return common


def reader_content(rid):
    if rid.endswith("-diff"):
        return "diff --git a/src/state.js b/src/state.js\n@@ -1,2 +1,3 @@\n+const activeCard = state.tabs.active\n-oldAsyncResult.mount()\n+kernel.commit(token, result)\n"
    return "# Workbench State Kernel\n\n当前卡片、终端 tab 与资源阅读器共享一个状态源。\n\n```js\nconst token = state.begin('reader-visible')\nstate.commit(token, event)\n```\n"
