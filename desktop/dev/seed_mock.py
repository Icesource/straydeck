#!/usr/bin/env python3
"""Seed an ISOLATED cache dir with mock cards + SQLite Attention so the desktop shell
has a realistic board (and a non-empty menu bar) in dev/CI.

Usage: seed_mock.py <cache_dir>

Pure mock data, no AI, no real sessions.  ``control-plane.sqlite`` is the same
authoritative feed used by production; no retired ``cache/live`` projection is
created.
"""
import datetime
import json
import os
import sys

cache = sys.argv[1]
projects = sys.argv[2] if len(sys.argv) > 2 else None  # optional: write resumable cwd jsonl
os.makedirs(os.path.join(cache, "summaries"), exist_ok=True)
repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(repo, "bin"))
from _control_plane import Store  # noqa: E402

now = datetime.datetime.now(datetime.timezone.utc)
iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")

json.dump({"lang": "zh-CN", "version": 1},
          open(os.path.join(cache, "config.json"), "w"),
          ensure_ascii=False, indent=2)

# (sid, name, summary, progress, live_status, reason, parent_sid)
cards = [
    ("sid-merge", "DD-031 子卡合并闭环", "把子卡的提交合并回主卡。",
     "合并 agent 跑完，等你确认落地。", "needs_you", "等你确认合并到主卡", None),
    # 子卡(parent=sid-merge)→ 工作面左侧子卡栏有内容,像真 stray
    ("sid-sub-a", "DD-044 桌面壳·切片2", "灵动岛 + 工作面浮窗。",
     "工作面落地，等你验收。", "needs_you", "等你验收切片2", "sid-merge"),
    ("sid-sub-b", "合并闭环 e2e 验证", "验证合并 agent 串行落地。",
     "正在跑 e2e。", "running", None, "sid-merge"),
    ("sid-sub-c", "资源面板打磨", "外部资源呈现优化。",
     "已完成。", "idle", None, "sid-merge"),
    ("sid-cr", "CR 评论自动评审", "给 CR 评论加自动评审管线。",
     "评审脚本写好，等你拍板触发词。", "needs_you", "等你拍板触发词", None),
    ("sid-serve", "拆分 serve.py", "把 serve.py 按职责拆模块。",
     "正在迁移 handler。", "running", None, None),
    ("sid-cache", "重构缓存层", "换成分层缓存。",
     "正在写分层缓存接口。", "running", None, None),
    ("sid-i18n", "i18n 语言切换", "驾驶舱语言切换按钮。",
     "已验证通过，收尾。", "idle", None, None),
]

inits = []
for sid, name, summ, prog, _st, _r, parent in cards:
    it = {
        "id": "card::" + sid, "name": name, "anchor_auto": name,
        "status": "active", "summary": summ, "progress": prog,
        "sessions": [sid], "linked_cwds": ["/work/demo"],
        "last_activity_at": iso, "level": "card", "level_set_at": iso,
        "tasks": [],
    }
    if parent:
        it["parent_session_id"] = parent
    # 子卡 git 状态(merge_status){merged, ahead, dirty}→ pill 上渲染 ✎未提交/⎌N未合并/✓已合并
    git = {
        "sid-sub-a": {"merged": False, "ahead": 0, "dirty": True},    # ✎ 未提交
        "sid-sub-b": {"merged": False, "ahead": 3, "dirty": False},   # ⎌3 未合并 + 合并按钮
        "sid-sub-c": {"merged": True, "ahead": 0, "dirty": False},    # ✓ 已合并
    }.get(sid)
    if git:
        it["merge_status"] = git
    if sid == "sid-merge":  # 给打开的这张卡塞外部资源 + 代码位置,让右侧悬浮面板有内容
        it["artifacts"] = [
            {"type": "cr", "ref_id": "142", "title": "桌面壳切片2 灵动岛+工作面",
             "status": "open", "last_mentioned_at": iso, "url": "https://example.test/cr/142"},
            {"type": "mr", "ref_id": "88", "title": "desktop: 工作面浮窗",
             "status": "open", "last_mentioned_at": iso, "url": "https://example.test/mr/88"},
            {"type": "issue", "ref_id": "31", "title": "hover 跨行不跟手已修",
             "status": "closed", "last_mentioned_at": iso, "url": "https://example.test/issue/31"},
        ]
        it["code_location"] = {"branch": "worktree-dd044-desktop-s1",
                               "worktree": ".claude/worktrees/dd044-desktop-s1"}
    inits.append(it)

json.dump({"generated_at": iso,
           "workspaces": [{"name": "demo", "cwd": "/work/demo",
                           "initiatives": inits}]},
          open(os.path.join(cache, "dashboard.json"), "w"),
          ensure_ascii=False, indent=2)

# resumable cwd jsonl so clicking a card's terminal opens (the fake claude runs here)
if projects:
    pdir = os.path.join(projects, "p")
    os.makedirs(pdir, exist_ok=True)

store = Store(os.path.join(cache, "control-plane.sqlite"))
for sid, name, summ, prog, status, reason, parent in cards:
    created = store.create_card(
        card_id="card::" + sid,
        name=name,
        agent="codex",
        cwd=cache,
        parent_id=("card::" + parent) if parent else None,
        idempotency_key="mock-create::" + sid,
        launch_token="mock-launch::" + sid,
        open_tab=False,
        created_at=iso,
    )
    store.bind_session(
        sid=sid,
        agent="codex",
        source="external",
        card_id=created["card_id"],
        expected_generation=1,
        event_id="mock-bind::" + sid,
        started_at=iso,
    )
    event_type = {
        "needs_you": "UserInputRequired",
        "running": "LaunchRequested",
        "idle": "CardIdled",
    }[status]
    store.apply_lifecycle(
        created["card_id"], event_type,
        reason=(reason or ("launching" if status == "running" else None)),
        expected_generation=1,
        event_id="mock-lifecycle::" + sid,
        observed_at=iso,
    )
    open(os.path.join(cache, "summaries", sid + ".md"), "w").write(
        f"---\nsession_id: {sid}\ncwd: {cache}\nlast_activity_at: {iso}\n"
        f"title: {name}\nstatus_guess: active\n---\n\n# 目标\n\n{summ}\n\n"
        f"# 当前状态\n\n{prog}\n")
    if projects:
        with open(os.path.join(pdir, sid + ".jsonl"), "w") as f:
            f.write(json.dumps({"cwd": cache}) + "\n")

needs = sum(1 for c in cards if c[4] == "needs_you")
running = sum(1 for c in cards if c[4] == "running")
print(f"seeded {len(cards)} cards ({needs} needs_you, {running} running) into {cache}")
