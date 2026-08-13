#!/usr/bin/env python3
"""Seed the isolated testbox with a realistic Card-navigation scenario.

Usage: seed.py <cache_dir> [lang]

This is intentionally obvious mock data: 12 root Card families, 15 children,
mixed Attention states, a five-Card focus set and one revisioned global Work
Map snapshot.  It exists to evaluate structural sensemaking, cross-family
one-hop navigation and parent/child state isolation; it never reads or writes
the user's production cache.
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


# Workbench is the user's deliberately small focus set, not a mirror of the
# entire Card inventory.  It intentionally contains both roots and a child so
# the work surface proves that either can be reached directly.
FOCUS_CARD_IDS = [
    "card::mock-macos",
    "card::mock-lifecycle",
    "card::mock-island-l2",
    "card::mock-performance",
    "card::mock-reading",
]
ACTIVE_CARD_ID = "card::mock-macos"


def work_map_snapshot() -> dict:
    """Return a complete, deterministic DD-060 Work Map fixture."""

    subject_labels = {
        "unified-ux": "Stray 导航", "lifecycle": "生命周期", "performance": "工作面性能",
        "macos": "中文输入", "island": "灵动岛", "multi-mac": "多机控制",
        "companion": "浏览器联动", "sse": "SSE 热读", "sqlite": "SQLite 控制面",
        "weekly": "完成区", "reading": "资料队列", "game": "手感原型",
    }
    action_phrases = {
        "unified-ux": "验证全局工作脉络", "lifecycle": "收口状态事实边界",
        "performance": "守住首帧热路径", "macos": "验收全屏候选窗",
        "island": "确认渐进信息密度", "multi-mac": "保持控制面隔离",
        "companion": "稳定跨端命令通道", "sse": "覆盖跨视图新鲜度",
        "sqlite": "观察连接平台期", "weekly": "维持周度归档节奏",
        "reading": "选择本周精读材料", "game": "暂缓到周末验证",
    }
    child_orders = {
        "card::mock-unified-ux": ["card::mock-ux-island", "card::mock-ux-surface", "card::mock-ux-board"],
        "card::mock-lifecycle": ["card::mock-lifecycle-stop", "card::mock-lifecycle-cleanup"],
        "card::mock-performance": ["card::mock-performance-hook", "card::mock-performance-xterm"],
        "card::mock-macos": ["card::mock-macos-ime", "card::mock-macos-focus"],
        "card::mock-island": ["card::mock-island-l2", "card::mock-island-l3"],
        "card::mock-multi-mac": [], "card::mock-companion": [],
        "card::mock-sse": ["card::mock-sse-overlay"],
        "card::mock-sqlite": ["card::mock-sqlite-fd"],
        "card::mock-weekly": ["card::mock-weekly-archive"],
        "card::mock-reading": [],
        "card::mock-game": ["card::mock-game-input"],
    }

    family_diagnoses = {
        "unified-ux": ("advancing", "信息架构已收束，正在用真实前端验证三表面同构。"),
        "lifecycle": ("wrapping_up", "核心回归已绿，剩余样本边界与清理矩阵待收口。"),
        "performance": ("advancing", "高频热路径在预算内，继续观察工作面首帧。"),
        "macos": ("blocked", "浏览器契约已绿；受全屏 Space 真机候选窗验收阻塞。"),
        "island": ("awaiting_decision", "等待确认 L2 的当前脉络密度，再推进展开行为。"),
        "multi-mac": ("quiet", "局域网路径稳定，目前没有新的推进需求。"),
        "companion": ("quiet", "跨端命令通道稳定，暂时保持独立任务。"),
        "sse": ("wrapping_up", "revision 新鲜度门禁已覆盖，等待查看最终结果。"),
        "sqlite": ("awaiting_decision", "迁移已完成，等待确认 24 小时连接平台期。"),
        "weekly": ("quiet", "本周规则稳定，按周维护即可。"),
        "reading": ("awaiting_decision", "需要选择三篇本周精读材料；多次打开本身不降低价值。"),
        "game": ("quiet", "用户明确暂缓到周末，子卡实验可后台继续。"),
    }
    assessments = []
    for slug, (kind, text) in family_diagnoses.items():
        assessments.append(
            {
                "family_id": f"card::mock-{slug}",
                "subject_label": subject_labels[slug],
                "action_phrase": action_phrases[slug],
                "child_order": child_orders[f"card::mock-{slug}"],
                "contribution": {
                    "unified-ux": "定义并验证统一的 Card 导航与注意力表达",
                    "lifecycle": "提供不可被 AI 越权的 Card 事实边界",
                    "performance": "保证日常切换不会被工具延迟打断",
                    "macos": "验证桌面工作面的真实输入与焦点体验",
                    "island": "把当前工作脉络压缩到常驻入口",
                    "multi-mac": "保持多控制面数据边界清楚",
                    "companion": "打通桌面与浏览器的有限命令联动",
                    "sse": "保证各 WebView 只接受更新的 Card 事实",
                    "sqlite": "收敛唯一权威控制面",
                    "weekly": "维护完成区与周节奏",
                    "reading": "维护个人资料输入",
                    "game": "探索独立的兴趣交互原型",
                }[slug],
                "diagnosis": {
                    "kind": kind,
                    "text": text,
                    "evidence_refs": [f"family::{slug}.progress", f"family::{slug}.lifecycle"],
                    "confidence": 0.86,
                },
            }
        )
    return {
        "schema_version": 1,
        "prompt_version": 1,
        "run_id": "work-map-mock-20260813-01",
        "input_digest": "mock:12-families:27-cards:revision-8",
        "memory_revision": 5,
        "generated_at": iso(1),
        "state": "current",
        # One low-frequency judgment owns every global ordering surface. Card
        # activity may recolor a row between runs, but cannot move it. The
        # Workbench keeps its separate durable user-owned tab order.
        "ordering": {
            "revision": 1,
            "generated_at": iso(1),
            "project_keys": [
                "claude-stray", "desktop-shell", "control-plane",
                "个人效率", "兴趣实验",
            ],
            "family_ids_by_project": {
                "claude-stray": [
                    "card::mock-unified-ux", "card::mock-lifecycle",
                    "card::mock-performance",
                ],
                "desktop-shell": [
                    "card::mock-macos", "card::mock-island",
                    "card::mock-multi-mac", "card::mock-companion",
                ],
                "control-plane": ["card::mock-sse", "card::mock-sqlite"],
                "个人效率": ["card::mock-reading", "card::mock-weekly"],
                "兴趣实验": ["card::mock-game"],
            },
            "child_ids_by_family": child_orders,
        },
        "projects": [
            {
                "project_key": "claude-stray",
                "display_name": "Stray 注意力驾驶舱",
                "summary": "让 Stray 成为可靠、连贯的注意力驾驶舱。",
                "goals": [
                    {
                        "goal_id": "goal::coherent-attention-cockpit",
                        "title": "统一注意力驾驶舱",
                        "outcome": "用户能沿同一工作脉络理解全局、切换当前 Card，并在余光中知道卡点。",
                        "assessment": "结构模型已成形；当前要验证单列工作脉络、唯一工作面导航与岛的渐进压缩。",
                        "confidence": 0.93,
                        "evidence_refs": ["dd::060", "prototype::three-surfaces"],
                        "members": [
                            {"family_id": "card::mock-unified-ux", "role": "重构三个表面的共同信息架构"},
                            {"family_id": "card::mock-lifecycle", "role": "守住 Card 身份与父子状态边界"},
                            {"family_id": "card::mock-performance", "role": "保证频繁切换与热读足够即时"},
                        ],
                    }
                ],
                "independent_family_ids": [],
            },
            {
                "project_key": "desktop-shell",
                "display_name": "桌面原生入口",
                "summary": "让桌面入口在真实 macOS 场景中稳定、轻量。",
                "goals": [
                    {
                        "goal_id": "goal::native-work-surface",
                        "title": "稳定的原生工作入口",
                        "outcome": "工作面、灵动岛和中文输入在真实多 Space 环境中保持可用。",
                        "assessment": "浏览器交互已可验证；当前被真机候选窗验收和 L2 信息密度决策卡住。",
                        "confidence": 0.91,
                        "evidence_refs": ["dd::044", "dd::051", "dd::052"],
                        "members": [
                            {"family_id": "card::mock-macos", "role": "负责真机焦点与中文 IME 验收"},
                            {"family_id": "card::mock-island", "role": "把当前脉络压缩成常驻入口"},
                        ],
                    }
                ],
                "independent_family_ids": ["card::mock-multi-mac", "card::mock-companion"],
            },
            {
                "project_key": "control-plane",
                "display_name": "权威控制面",
                "summary": "用 revisioned SQLite 控制面承载唯一事实。",
                "goals": [
                    {
                        "goal_id": "goal::authoritative-control-plane",
                        "title": "完成权威控制面收口",
                        "outcome": "所有界面读取同一份可拒绝陈旧覆盖的 Card 事实。",
                        "assessment": "迁移和新鲜度门禁已完成，处于最终查看与观察窗。",
                        "confidence": 0.95,
                        "evidence_refs": ["dd::059", "sse::revision-gate"],
                        "members": [
                            {"family_id": "card::mock-sse", "role": "验证跨 WebView 的 revision 新鲜度"},
                            {"family_id": "card::mock-sqlite", "role": "收敛存储、连接与迁移边界"},
                        ],
                    }
                ],
                "independent_family_ids": [],
            },
            {
                "project_key": "个人效率",
                "display_name": "个人效率",
                "summary": "维护个人输入与完成节奏。",
                "goals": [],
                "independent_family_ids": ["card::mock-weekly", "card::mock-reading"],
            },
            {
                "project_key": "兴趣实验",
                "display_name": "兴趣实验",
                "summary": "与主线解耦的交互探索。",
                "goals": [],
                "independent_family_ids": ["card::mock-game"],
            },
        ],
        "family_assessments": assessments,
        "relations": [
            {
                "from_family_id": "card::mock-lifecycle",
                "to_family_id": "card::mock-unified-ux",
                "type": "validates",
                "text": "生命周期边界验证导航不会把子卡状态覆盖到父卡。",
                "evidence_refs": ["test::parent-own-activity"],
                "confidence": 0.94,
            },
            {
                "from_family_id": "card::mock-performance",
                "to_family_id": "card::mock-unified-ux",
                "type": "validates",
                "text": "工作面首帧预算决定统一导航能否高频使用。",
                "evidence_refs": ["dd::052"],
                "confidence": 0.9,
            },
            {
                "from_family_id": "card::mock-macos",
                "to_family_id": "card::mock-island",
                "type": "blocks",
                "text": "真机窗口与 IME 验收约束灵动岛的展开和回焦行为。",
                "evidence_refs": ["native::full-screen-space"],
                "confidence": 0.92,
            },
            {
                "from_family_id": "card::mock-sse",
                "to_family_id": "card::mock-sqlite",
                "type": "validates",
                "text": "revision 覆盖回归验证 SQLite 热读不会被旧事件回滚。",
                "evidence_refs": ["test::revision-overlay"],
                "confidence": 0.96,
            },
        ],
        "portfolio_suggestions": [
            {
                "title": "跨端 Stray 体验一致性",
                "project_keys": ["claude-stray", "desktop-shell"],
                "family_ids": ["card::mock-unified-ux", "card::mock-macos", "card::mock-island"],
                "rationale": "三个 family 共同决定从主看板到桌面入口的认知连续性；建议由用户确认是否建立外层组合。",
                "confidence": 0.8,
            }
        ],
        # Fixture-only copy of the authoritative Workbench read model.  The UI
        # still treats Workbench as owner; this makes the static surfaces render
        # the same five-Card focus set before a terminal sync finishes.
        "focus_card_ids": FOCUS_CARD_IDS,
        "active_card_id": ACTIVE_CARD_ID,
    }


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
        "mock_label": "隔离 MOCK · 12 个 family / 全局工作脉络 / 5 Card 工作面",
    }
    (CACHE / "config.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (CACHE / "work-map.json").write_text(
        json.dumps(work_map_snapshot(), ensure_ascii=False, indent=2), encoding="utf-8"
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

    # All 27 Cards remain addressable through the board/Work Map. Workbench owns
    # only the user's finite focus set and keeps its stable mixed root/child
    # order across activation.
    order = FOCUS_CARD_IDS
    active = ACTIVE_CARD_ID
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
