#!/usr/bin/env python3
"""Seed the isolated testbox with a realistic Card-navigation scenario.

Usage: seed.py <cache_dir> [lang]

This is intentionally obvious mock data: 12 root Card families, 15 children,
mixed Attention states and a durable Workbench order.  It exists to evaluate
board density, cross-family one-hop navigation and parent/child state isolation;
it never reads or writes the user's production cache.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path


CACHE = Path(sys.argv[1])
LANG = sys.argv[2] if len(sys.argv) > 2 else "zh-CN"
REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "bin"))

from _control_plane import Store  # noqa: E402


def iso(minutes_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z"
    )


def card(
    slug: str,
    name: str,
    workspace: str,
    activity: str,
    reason: str,
    minutes_ago: int,
    *,
    parent: str | None = None,
    agent: str = "codex",
    subtitle: str = "",
    progress: str = "",
    summary: str = "",
    tasks: tuple[tuple[str, str], ...] = (),
    merge: dict | None = None,
) -> dict:
    return {
        "slug": slug,
        "id": f"card::mock-{slug}",
        "sid": f"mock-{slug}",
        "name": name,
        "workspace": workspace,
        "cwd": f"/workspace/{workspace}",
        "activity": activity,
        "reason": reason,
        "at": iso(minutes_ago),
        "parent": f"card::mock-{parent}" if parent else None,
        "parent_sid": f"mock-{parent}" if parent else None,
        "agent": agent,
        "subtitle": subtitle,
        "progress": progress or reason,
        "summary": summary or reason,
        "tasks": tasks,
        "merge": merge,
    }


# Root order is deliberate: it is the durable Card/Workbench order and keeps
# several child-bearing families near one another for the one-hop acceptance.
CARDS = [
    card(
        "unified-ux", "统一 Card 导航与注意力 UX", "claude-stray", "idle",
        "主卡自身暂时闲置；三个子方向仍各自推进", 31,
        progress="三表面信息架构已统一，等待高保真走查。",
        summary="让看板、工作面与灵动岛共享同一套 Card family / Attention 语义。",
        tasks=(("统一 family 图谱", "done"), ("隔离环境走查", "pending")),
    ),
    card(
        "ux-surface", "工作面 family 导航", "claude-stray", "done_unread",
        "全局 family 树已完成，待走查", 5, parent="unified-ux",
        subtitle="所有主卡与子卡常驻左翼",
        progress="已移除可见顶层 tab，并接通跨 family 子卡直达。",
        merge={"merged": False, "ahead": 3, "dirty": False},
    ),
    card(
        "ux-board", "主看板扫描布局", "claude-stray", "running",
        "正在验证 12 个 family 的宽屏密度", 1, parent="unified-ux",
        subtitle="双列工作区 + 紧凑全景图",
        progress="Playwright 正在比较 1440 / 1728 / 2560 三档宽度。",
        merge={"merged": False, "ahead": 1, "dirty": True},
    ),
    card(
        "ux-island", "灵动岛 L1–L3 渐进披露", "claude-stray", "needs_user",
        "需要确认 L2 是否默认展示当前 family", 9, parent="unified-ux",
        subtitle="同一脑图的渐进压缩",
        progress="L1 总量、L2 family、L3 Card 已映射到同一 Attention 模型。",
        merge={"merged": True, "ahead": 0, "dirty": False},
    ),
    card(
        "lifecycle", "DD-059 生命周期收口", "claude-stray", "done_unread",
        "状态隔离回归已完成，待查看", 18,
        progress="父卡 own activity 与 child family attention 已分离。",
        tasks=(("Card own activity", "done"), ("恢复矩阵", "done")),
    ),
    card(
        "lifecycle-stop", "Stop / task_complete 因果边界", "claude-stray", "needs_user",
        "有一组缺失 rollout 样本需要定夺", 7, parent="lifecycle",
        subtitle="Stop 只作为候选边界",
        progress="中间 Stop 不再投影为 done_unread。",
        merge={"merged": False, "ahead": 2, "dirty": False},
    ),
    card(
        "lifecycle-cleanup", "删除与清理账本", "claude-stray", "running",
        "正在跑 adapter / holder 回收矩阵", 2, parent="lifecycle",
        subtitle="tombstone 立即生效，清理异步收敛",
        merge={"merged": False, "ahead": 1, "dirty": False},
    ),
    card(
        "performance", "Workbench 性能预算", "claude-stray", "running",
        "正在采集 xterm 首帧和热读延迟", 3,
        progress="SSE 热路径已稳定，继续压缩 workbench 首次可交互时间。",
    ),
    card(
        "performance-xterm", "ttyd Canvas 渲染回归", "claude-stray", "idle",
        "基线稳定，无需立即处理", 43, parent="performance",
        subtitle="Canvas 默认，DOM 仅诊断",
        merge={"merged": True, "ahead": 0, "dirty": False},
    ),
    card(
        "performance-hook", "Hook 300ms 热路径", "claude-stray", "done_unread",
        "性能报告已生成，待查看", 12, parent="performance",
        subtitle="单次 stdin + 单次 Python",
        merge={"merged": False, "ahead": 1, "dirty": False},
    ),
    card(
        "macos", "macOS 工作面与中文 IME", "desktop-shell", "needs_user",
        "需要真机确认全屏 Space 的候选窗位置", 4, agent="claude",
        progress="浏览器契约已绿，等待原生窗口验收。",
    ),
    card(
        "macos-focus", "NSPanel 焦点所有权", "desktop-shell", "done_unread",
        "窗口诊断已完成，待核对录屏", 14, parent="macos", agent="claude",
        subtitle="显隐与 focus transaction 分离",
        merge={"merged": False, "ahead": 4, "dirty": False},
    ),
    card(
        "macos-ime", "中文组合输入回归", "desktop-shell", "running",
        "正在验证 Shift 标点与候选窗", 2, parent="macos", agent="claude",
        subtitle="composition generation 只前进不回退",
        merge={"merged": False, "ahead": 1, "dirty": False},
    ),
    card(
        "island", "灵动岛注意力压缩", "desktop-shell", "running",
        "正在校准 L1 计数与 L2 family 顺序", 6, agent="claude",
        progress="颜色只辅助，文字与拓扑承担主要语义。",
    ),
    card(
        "island-l2", "L2 当前 family 预览", "desktop-shell", "needs_user",
        "请确认是否保留两条最紧急子卡", 8, parent="island", agent="claude",
        subtitle="根卡 own 状态 + 子卡注意力",
        merge={"merged": False, "ahead": 2, "dirty": False},
    ),
    card(
        "island-l3", "L3 全景图展开态", "desktop-shell", "idle",
        "等待 L2 方向确认后继续", 37, parent="island", agent="claude",
        subtitle="直接复用看板 family atlas",
        merge={"merged": True, "ahead": 0, "dirty": False},
    ),
    card(
        "multi-mac", "多 Mac 数据源切换", "desktop-shell", "idle",
        "局域网连接稳定", 65, agent="claude",
        progress="本机与 Mac mini 保持独立控制面。",
    ),
    card(
        "companion", "浏览器 Companion 联动", "desktop-shell", "idle",
        "录屏与截图通道保持稳定", 73, agent="claude",
        progress="桌面壳与浏览器只共享命令，不镜像 Card 状态。",
    ),
    card(
        "sse", "Revisioned SSE 热读模型", "control-plane", "done_unread",
        "乱序覆盖回归已完成，待查看", 21,
        progress="card_id + revision 的新鲜度门禁已覆盖。",
    ),
    card(
        "sse-overlay", "跨 WebView revision 覆盖", "control-plane", "idle",
        "已并入主路径", 52, parent="sse",
        subtitle="延迟旧 SSE 不再回滚 Card",
        merge={"merged": True, "ahead": 0, "dirty": False},
    ),
    card(
        "sqlite", "SQLite 控制面迁移", "control-plane", "idle",
        "生产切换完成，持续观察", 84,
        progress="JSON 仅保留兼容投影，SQLite 是唯一权威。",
    ),
    card(
        "sqlite-fd", "连接与 FD 平台期", "control-plane", "needs_user",
        "需要确认 24h 观测窗口是否足够", 16, parent="sqlite",
        subtitle="长进程连接显式 close owner",
        merge={"merged": False, "ahead": 1, "dirty": False},
    ),
    card(
        "weekly", "周报与完成区整理", "个人效率", "idle",
        "本周无阻塞", 112, agent="claude",
        progress="完成卡按滚动宽限窗退出主看板。",
    ),
    card(
        "weekly-archive", "完成区信息密度", "个人效率", "done_unread",
        "两周归档样式已完成", 24, parent="weekly", agent="claude",
        subtitle="完成不是第四套导航",
        merge={"merged": False, "ahead": 1, "dirty": False},
    ),
    card(
        "reading", "阅读队列与资料侧翼", "个人效率", "needs_user",
        "需要选择三篇本周精读材料", 11, agent="claude",
        progress="资源按事实类型分组，不按 AI 推测改归属。",
    ),
    card(
        "game", "Clockwork Folktale 手感原型", "兴趣实验", "idle",
        "暂缓到周末", 190,
        progress="移动、跳跃和镜头阻尼已完成第一轮。",
    ),
    card(
        "game-input", "手柄输入曲线", "兴趣实验", "running",
        "正在生成三组曲线对比", 4, parent="game",
        subtitle="低速精细，高速果断",
        merge={"merged": False, "ahead": 2, "dirty": False},
    ),
]


def dashboard_row(item: dict) -> dict:
    tasks = [
        {"id": f"{item['slug']}::{index}", "title": title, "status": status}
        for index, (title, status) in enumerate(item["tasks"], 1)
    ]
    row = {
        "id": item["id"],
        "name": item["name"],
        "anchor_auto": item["name"],
        "status": "active",
        "work_state": "active",
        "runtime_policy": "active",
        "agent": item["agent"],
        "agent_activity": item["activity"],
        "activity_reason": item["reason"],
        "activity_since": item["at"],
        "attention_phase": item["activity"],
        "attention_reason": item["reason"],
        "attention_since": item["at"],
        "summary": item["summary"],
        "progress": item["progress"],
        "subtitle": item["subtitle"],
        "sessions": [item["sid"]],
        "current_session_id": item["sid"],
        "linked_cwds": [item["cwd"]],
        "last_activity_at": item["at"],
        "level": "card",
        "level_set_at": item["at"],
        "tasks": tasks,
        "artifacts": [],
        "blockers": [],
    }
    if item["parent"]:
        row["parent_id"] = item["parent"]
        row["parent_session_id"] = item["parent_sid"]
        row["merge_status"] = item["merge"]
    return row


def seed() -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    (CACHE / "summaries").mkdir(exist_ok=True)
    config = {
        "lang": LANG,
        "version": 1,
        "default_agent": "codex",
        "main_workspaces": ["claude-stray", "desktop-shell", "control-plane"],
        "mock_scenario": True,
        "mock_label": "隔离 MOCK · 12 families / 27 Cards",
    }
    (CACHE / "config.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    by_workspace: dict[str, list[dict]] = {}
    for item in CARDS:
        by_workspace.setdefault(item["workspace"], []).append(dashboard_row(item))
        (CACHE / "summaries" / f"{item['sid']}.md").write_text(
            "---\n"
            f"session_id: {item['sid']}\n"
            f"cwd: {item['cwd']}\n"
            f"last_activity_at: {item['at']}\n"
            f"title: {item['name']}\n"
            "status_guess: active\n"
            "---\n\n"
            f"# 目标\n\n{item['summary']}\n\n"
            f"# 当前状态\n\n{item['progress']}\n",
            encoding="utf-8",
        )

    dashboard = {
        "generated_at": iso(0),
        "workspaces": [
            {"name": name, "cwd": f"/workspace/{name}", "initiatives": rows}
            for name, rows in by_workspace.items()
        ],
    }
    (CACHE / "dashboard.json").write_text(
        json.dumps(dashboard, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    store = Store(CACHE / "control-plane.sqlite")
    store.initialize()
    # Create roots before children so SQLite can enforce stable parent_id.
    for item in sorted(CARDS, key=lambda value: bool(value["parent"])):
        store.create_card(
            name=item["name"],
            agent=item["agent"],
            cwd=item["cwd"],
            parent_id=item["parent"],
            idempotency_key=f"testbox-mock::{item['slug']}",
            card_id=item["id"],
            launch_token=f"mock-launch-{item['slug']}",
            open_tab=False,
            created_at=item["at"],
        )
        store.bind_session(
            sid=item["sid"],
            agent=item["agent"],
            source="import",
            card_id=item["id"],
            expected_generation=1,
            started_at=item["at"],
            event_id=f"testbox-bind::{item['slug']}",
        )

    # The visual fixture models the already-reduced Card projection without
    # claiming that fake Runtime/Turn processes exist.  This isolated write is
    # equivalent to a captured /api/data read model; Store.audit below still
    # enforces Card state, ancestry, stable identity and Workbench invariants.
    with store.transaction() as connection:
        for item in CARDS:
            connection.execute(
                "UPDATE cards SET agent_activity=?,activity_reason=?,"
                "activity_since=?,revision=revision+1,updated_at=? WHERE id=?",
                (item["activity"], item["reason"], item["at"], item["at"], item["id"]),
            )
            connection.execute(
                "INSERT INTO attention"
                "(card_id,sid,phase,reason,unread,phase_since,observed_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(card_id) DO UPDATE SET "
                "sid=excluded.sid,phase=excluded.phase,reason=excluded.reason,"
                "unread=excluded.unread,phase_since=excluded.phase_since,"
                "observed_at=excluded.observed_at,updated_at=excluded.updated_at",
                (
                    item["id"], item["sid"], item["activity"], item["reason"],
                    int(item["activity"] == "done_unread"), item["at"], item["at"], item["at"],
                ),
            )

    # Keep every mock Card addressable, but start on a child whose root has a
    # different own status.  This makes parent/child isolation immediately
    # visible and lets another family's child be reached with one click.
    order = [item["id"] for item in CARDS]
    active = "card::mock-ux-island"
    store.replace_workbench(
        order,
        active,
        event_id="testbox-mock::workbench-v1",
    )
    audit = store.audit()
    if not audit["ok"]:
        raise RuntimeError(f"invalid testbox fixture: {audit['errors']}")


seed()
roots = sum(1 for item in CARDS if not item["parent"])
children = len(CARDS) - roots
print(f"seeded {roots} mock families / {children} child Cards into {CACHE}")
