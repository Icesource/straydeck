#!/usr/bin/env python3
"""Seed a cache dir with a few mock cards so the test-box has something to show
on first load. Usage: seed.py <cache_dir> [lang]

Pure mock data — no AI, no real sessions. Enough to exercise the UI (cards,
bands, tasks) and AI features like card re-translation. Run by bin/stray-testbox
when --seed is on (the default)."""
import json
import os
import sys

cache = sys.argv[1]
lang = sys.argv[2] if len(sys.argv) > 2 else "zh-CN"
os.makedirs(os.path.join(cache, "summaries"), exist_ok=True)

json.dump({"lang": lang, "version": 1},
          open(os.path.join(cache, "config.json"), "w"),
          ensure_ascii=False, indent=2)

cards = [
    ("sid-login", "修复登录超时问题", "排查并修复用户登录偶发超时。",
     "已定位到连接池配置问题。",
     [("诊断超时根因", "done"), ("调大连接池", "pending")]),
    ("sid-cache", "重构缓存层", "把旧的内存缓存换成分层缓存。",
     "设计稿已评审通过,开始改造。", [("写分层缓存接口", "pending")]),
    ("sid-i18n", "i18n 语言切换", "给驾驶舱加语言切换按钮 + 安装时探测系统语言。",
     "按钮已加,验证通过。", []),
]

inits = []
for sid, name, summ, prog, tasks in cards:
    inits.append({
        "id": "card::" + sid, "name": name, "anchor_auto": name,
        "status": "active", "summary": summ, "progress": prog,
        "sessions": [sid], "linked_cwds": ["/work/demo"],
        "last_activity_at": "2026-06-23T09:00:00Z",
        "level": "card", "level_set_at": "2026-06-23T09:00:00Z",
        "tasks": [{"id": t, "title": t, "status": s} for t, s in tasks],
    })

json.dump({"generated_at": "2026-06-23T10:00:00Z",
           "workspaces": [{"name": "demo", "cwd": "/work/demo",
                           "initiatives": inits}]},
          open(os.path.join(cache, "dashboard.json"), "w"),
          ensure_ascii=False, indent=2)

for sid, name, summ, prog, _tasks in cards:
    open(os.path.join(cache, "summaries", sid + ".md"), "w").write(
        f"---\nsession_id: {sid}\ncwd: /work/demo\n"
        f"last_activity_at: 2026-06-23T09:00:00Z\ntitle: {name}\n"
        f"status_guess: active\n---\n\n# 目标\n\n{summ}\n\n# 当前状态\n\n{prog}\n")

print(f"seeded {len(cards)} mock cards into {cache}")
