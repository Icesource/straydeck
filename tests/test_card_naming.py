"""DD-037: 卡名拆两层 —— 锚点(name,冻结)+ 副标题(subtitle,= live title)。
锚点在卡拿到第一份真 title 时冻结,之后只有用户 pin 能改;副标题始终跟着 live
title 走(当前焦点)。化解 DD-036 的改派副作用:锚点冻得不完美没关系,副标题兜
住当前真相。迁移:存量卡(未 frozen)首轮有 title 即冻当前 title。无 title 走临时
名阶梯(prior → 目标首句 → slug/ws),可被首个 title 精化一次。
Run: python3 tests/test_card_naming.py   (or via bin/test / pytest)
"""
import json
import os
import sys
import tempfile
from pathlib import Path

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
import _assemble   # noqa: E402
import _control_plane  # noqa: E402
import summarize   # noqa: E402

NOW = "2026-06-12T12:00:00Z"
HOT_LA = "2026-06-12T10:00:00Z"


def mk_summary(sid, *, la=HOT_LA, cwd="/repo/myproj", title="", goal="做点什么。"):
    fm = {"session_id": sid, "cwd": cwd, "last_activity_at": la,
          "user_turns": "5", "status_guess": "active"}
    if title:
        fm["title"] = title
    body = f"# 目标\n{goal}\n# 当前状态\n进行中。\n"
    return (sid, fm, body, f"session_id: {sid}\n")


def run(summaries, prior=None, created=None, overrides=None):
    return _assemble.assemble(summaries, prior, created or {}, [], set(),
                              {}, {}, NOW, hot_hours=48, min_turns=2,
                              anchor_overrides=overrides or {})


def cards_of(mm):
    return [i for w in mm["workspaces"] for i in w["initiatives"]]


def prior_with(sid, name, *, frozen=False):
    init = {"id": "card::" + sid, "name": name,
            "status": "active", "level": "card",
            "summary": "", "progress": "", "tasks": [],
            "sessions": [sid], "linked_cwds": ["/repo/myproj"],
            "last_activity_at": HOT_LA}
    if frozen:
        init["anchor_frozen"] = True
    return {"workspaces": [{"name": "myproj", "cwd": "/repo/myproj",
                            "initiatives": [init]}]}


# ---- 迁移 + 冻结:存量卡(未 frozen)首轮有 title 即冻当前 title -----------


def test_migration_freezes_current_title():
    """存量卡未带 anchor_frozen,首轮有 title → 冻结当前 title(等价冻当前名)。"""
    prior = prior_with("s1", "HSF 工作区概览")          # 旧名,未 frozen
    mm = run([mk_summary("s1", title="meta-center 预发域名评估单创建")], prior=prior)
    card = cards_of(mm)[0]
    assert card["name"] == "meta-center 预发域名评估单创建"
    assert card["anchor_frozen"] is True
    assert card["id"] == "card::s1"          # DD-029: 改名永不碰 id


def test_frozen_anchor_locks_subtitle_follows():
    """DD-037 核心:锚点冻结后改派,name 不动、subtitle = 新 live title。"""
    prior = prior_with("s1", "HSF 工作区概览", frozen=True)
    mm = run([mk_summary("s1", title="meta-center 预发域名评估单创建")], prior=prior)
    card = cards_of(mm)[0]
    assert card["name"] == "HSF 工作区概览"             # 锁死
    assert card["subtitle"] == "meta-center 预发域名评估单创建"   # 当前焦点
    assert card["anchor_frozen"] is True


def test_anchor_override_wins():
    """用户刷新主标题 → name = 用户值,无视当前 title;副标题仍随 live title。"""
    prior = prior_with("s1", "旧主标题", frozen=True)
    overrides = {"card::s1": "claude-stray 驾驶舱"}
    mm = run([mk_summary("s1", title="正在重构装配器")], prior=prior, overrides=overrides)
    card = cards_of(mm)[0]
    assert card["name"] == "claude-stray 驾驶舱"
    assert card["subtitle"] == "正在重构装配器"


def test_cleared_override_restores_auto_anchor():
    """清空主标题(去掉 override)→ name 回到 AI 自动冻结的 anchor_auto。"""
    prior = {"workspaces": [{"name": "myproj", "cwd": "/repo/myproj",
             "initiatives": [{
                 "id": "card::s1", "name": "claude-stray 驾驶舱",
                 "anchor_auto": "AI 自动名", "anchor_frozen": True,
                 "status": "active", "level": "card",
                 "summary": "", "progress": "", "tasks": [], "sessions": ["s1"],
                 "linked_cwds": ["/repo/myproj"], "last_activity_at": HOT_LA}]}]}
    mm = run([mk_summary("s1", title="当前焦点")], prior=prior, overrides={})
    card = cards_of(mm)[0]
    assert card["name"] == "AI 自动名"          # 回到 AI 冻结锚点
    assert card["subtitle"] == "当前焦点"


def test_subtitle_absent_when_equals_anchor():
    """刚冻结时 subtitle==anchor → 不带 subtitle(显示一行)。"""
    mm = run([mk_summary("s1", title="卡片命名 v2")])
    card = cards_of(mm)[0]
    assert card["name"] == "卡片命名 v2"
    assert "subtitle" not in card


def test_temp_name_refines_to_first_title():
    """无 title → 临时名(slug,未 frozen);下一轮 title 到 → 冻结。"""
    created = {"s1": {"parent": "P", "slug": "card-naming"}}
    mm1 = run([mk_summary("s1", title="", goal="")], created=created)
    c1 = cards_of(mm1)[0]
    assert c1["name"] == "card-naming"
    assert c1.get("anchor_frozen") is None        # 临时,未冻
    mm2 = run([mk_summary("s1", title="锚点与副标题落地", goal="")],
              prior=mm1, created=created)
    c2 = cards_of(mm2)[0]
    assert c2["name"] == "锚点与副标题落地"       # 首 title 精化并冻结
    assert c2["anchor_frozen"] is True


def test_initial_title_targets_the_stable_created_card_once():
    created = {"s1": {
        "parent": "P", "slug": "hsfops-openapi-v2",
        "card_id": "card::stable", "creation_name": "hsfops-openapi-v2",
    }}
    mm = run([mk_summary("s1", title="HSF OpenAPI v2 启动")], created=created)

    assert cards_of(mm)[0]["id"] == "card::stable"
    assert _assemble.initial_name_updates(mm, created) == [{
        "card_id": "card::stable",
        "expected_name": "hsfops-openapi-v2",
        "name": "HSF OpenAPI v2 启动",
    }]


def test_canonical_assembly_commits_the_initial_title_to_sqlite():
    with tempfile.TemporaryDirectory() as directory:
        cache = Path(directory)
        store = _control_plane.Store(cache / "control-plane.sqlite")
        store.initialize()
        store.create_card(
            card_id="card::stable", name="hsfops-openapi-v2",
            idempotency_key="initial-title", open_tab=False,
        )
        created = {"s1": {
            "parent": "P", "slug": "hsfops-openapi-v2",
            "card_id": "card::stable", "creation_name": "hsfops-openapi-v2",
        }}
        mm = run([mk_summary("s1", title="HSF OpenAPI v2 启动")], created=created)
        previous_cache = _assemble.c.CACHE_DIR
        try:
            _assemble.c.CACHE_DIR = cache
            assert _assemble._commit_initial_name_updates(mm, created) == 1
        finally:
            _assemble.c.CACHE_DIR = previous_cache
        assert store.card("card::stable")["name"] == "HSF OpenAPI v2 启动"


def test_title_passthrough_same_for_subcard():
    """主子卡同一条规则:created_ent 的有无不改变结果。"""
    prior = prior_with("s1", "老名字")
    created = {"s1": {"parent": "P", "slug": "issue-pr-submit"}}
    mm = run([mk_summary("s1", title="提交 emp_id ISSUE")], prior=prior, created=created)
    assert cards_of(mm)[0]["name"] == "提交 emp_id ISSUE"


def test_no_title_keeps_prior():
    """DD-033 前的老总结(无 title)→ prior 名继承,存量卡零扰动。"""
    prior = prior_with("s1", "继承的老名字")
    mm = run([mk_summary("s1")], prior=prior)
    assert cards_of(mm)[0]["name"] == "继承的老名字"


def test_no_title_no_prior_falls_to_goal_then_slug():
    mm = run([mk_summary("s1", goal="排查 Diamond 推送丢失。然后别的。")])
    assert cards_of(mm)[0]["name"] == "排查 Diamond 推送丢失"
    mm2 = run([mk_summary("s2", goal="")],
              created={"s2": {"parent": "P", "slug": "fix-auth"}})
    assert cards_of(mm2)[0]["name"] == "fix-auth"


def test_title_truncated_to_60():
    mm = run([mk_summary("s1", title="甲" * 80)])
    assert cards_of(mm)[0]["name"] == "甲" * 60


# ---- summarize:委派任务回喂 -------------------------------------------------


def _with_created(tmp, doc):
    (Path(tmp) / "created-cards.json").write_text(
        json.dumps(doc, ensure_ascii=False))
    return Path(tmp) / "created-cards.json"


def test_delegated_task_loader():
    with tempfile.TemporaryDirectory() as tmp:
        old = summarize.CREATED_FILE
        summarize.CREATED_FILE = _with_created(tmp, {
            "tok1": {"sid": "sub-1", "parent": "P",
                     "initial_task": "了解仓库即可, 暂时不做任何动作"},
            "tok2": {"sid": "main-1", "parent": None,
                     "initial_task": "主卡任务不该被当委派"},
            "tok3": {"sid": "sub-2", "parent": "P", "initial_task": ""},
        })
        try:
            assert summarize.load_delegated_task_for_sid("sub-1") == \
                "了解仓库即可, 暂时不做任何动作"
            assert summarize.load_delegated_task_for_sid("main-1") == ""  # 主卡
            assert summarize.load_delegated_task_for_sid("sub-2") == ""   # 空任务
            assert summarize.load_delegated_task_for_sid("nope") == ""
        finally:
            summarize.CREATED_FILE = old


def test_delegated_task_missing_file_is_quiet():
    old = summarize.CREATED_FILE
    summarize.CREATED_FILE = Path("/nonexistent/created-cards.json")
    try:
        assert summarize.load_delegated_task_for_sid("any") == ""
    finally:
        summarize.CREATED_FILE = old


def test_build_prompt_injects_delegated_task():
    with tempfile.TemporaryDirectory() as tmp:
        old_created = summarize.CREATED_FILE
        old_dash = summarize.DASHBOARD_FILE
        old_sums = summarize.SUMMARIES_DIR
        summarize.CREATED_FILE = _with_created(tmp, {
            "tok1": {"sid": "sub-1", "parent": "P",
                     "initial_task": "帮用户提交 HSFOps emp_id ISSUE"}})
        summarize.DASHBOARD_FILE = Path(tmp) / "dashboard.json"   # 不存在
        summarize.SUMMARIES_DIR = Path(tmp)
        try:
            # 行首的真块标记(Rule 15 指引文本里也提到 `<delegated_task>`,
            # 裸子串会误中指引)
            p = summarize.build_prompt("sub-1", {"cwd": "/x"}, "", "zh-CN")
            assert "\n<delegated_task>" in p
            assert "帮用户提交 HSFOps emp_id ISSUE" in p
            p2 = summarize.build_prompt("main-x", {"cwd": "/x"}, "", "zh-CN")
            assert "\n<delegated_task>" not in p2
        finally:
            summarize.CREATED_FILE = old_created
            summarize.DASHBOARD_FILE = old_dash
            summarize.SUMMARIES_DIR = old_sums


def test_prior_title_from_own_md_not_dashboard_anchor():
    """DD-037: prior_title 喂 session 自己上一轮 title(防抖副标题),
    不再喂 dashboard 的 name(那是冻结锚点)。"""
    with tempfile.TemporaryDirectory() as tmp:
        old_dash, old_sums = summarize.DASHBOARD_FILE, summarize.SUMMARIES_DIR
        summarize.SUMMARIES_DIR = Path(tmp)
        summarize.DASHBOARD_FILE = Path(tmp) / "dashboard.json"
        # dashboard 锚点 = 「冻结锚点」,但上一轮 title = 「当前焦点」
        summarize.DASHBOARD_FILE.write_text(json.dumps({"workspaces": [
            {"initiatives": [{"name": "冻结锚点", "sessions": ["s9"]}]}]}))
        (Path(tmp) / "s9.md").write_text('title: "当前焦点 v3"\n# 目标\nx\n')
        try:
            assert summarize.load_prior_title_for_sid("s9") == "当前焦点 v3"
        finally:
            summarize.DASHBOARD_FILE, summarize.SUMMARIES_DIR = old_dash, old_sums


def test_legacy_prompt_example_title_is_not_reinforced():
    """A copied schema example must get one clean regeneration, not become
    permanent through Rule 15's prior-title stability loop."""
    with tempfile.TemporaryDirectory() as tmp:
        old_sums = summarize.SUMMARIES_DIR
        summarize.SUMMARIES_DIR = Path(tmp)
        (Path(tmp) / "s9.md").write_text(
            "title: HSF Tracer 链路追踪修复\n# 目标\n澄清跨域路由\n")
        try:
            assert summarize.load_prior_title_for_sid("s9") == ""
            prompt = summarize.build_prompt("s9", {"cwd": "/x"}, "", "zh-CN")
            assert "\n<prior_title>" not in prompt
        finally:
            summarize.SUMMARIES_DIR = old_sums


def test_prompt_schema_has_no_reusable_legacy_title():
    text = (Path(REPO) / "prompts" / "summarize-session.md").read_text()
    assert "HSF Tracer 链路追踪修复" not in text
    assert "<semantic mission title grounded in turns>" in text


def test_prompt_rule15_has_mission_clause():
    text = (Path(REPO) / "prompts" / "summarize-session.md").read_text()
    assert "delegated_task" in text          # Rule 15 提到委派任务
    assert "工作区概览" in text               # 活动名反例在册


def test_prompt_scan_line_is_durable_restart_checkpoint_not_completion_inference():
    text = (Path(REPO) / "prompts" / "summarize-session.md").read_text()
    assert "scan_line:" in text
    assert "the one-glance restart checkpoint" in text
    assert "where work stopped / where to resume" in text
    assert "A completed\n      Turn does not prove the Card's task is fully complete" in text


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items())
           if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in fns:
        try:
            fn(); print(f"  ok   {fn.__name__}")
        except Exception as e:
            failed += 1; print(f"  FAIL {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
