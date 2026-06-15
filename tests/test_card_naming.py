"""DD-036: 卡名直通 Layer-1 title(主子卡统一)+ 子卡委派任务喂给 Layer-1。
真实案例:待机子卡(任务=「了解仓库即可」)被改派去提 ISSUE,Layer-1 title 早已
自纠为「meta-center 预发域名评估单创建」,但装配器 prior-wins 把卡名焊死在
「HSF 工作区概览」。新规则:有 title 即直通(稳定性=Rule 15 的 prior 回喂);
无 title(DD-033 前老总结)→ prior → 目标首句 → slug/ws 名。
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


def run(summaries, prior=None, created=None):
    return _assemble.assemble(summaries, prior, created or {}, [], set(),
                              {}, {}, NOW, hot_hours=48, min_turns=2)


def cards_of(mm):
    return [i for w in mm["workspaces"] for i in w["initiatives"]]


def prior_with(sid, name):
    return {"workspaces": [{"name": "myproj", "cwd": "/repo/myproj",
                            "initiatives": [{
                                "id": "card::" + sid, "name": name,
                                "status": "active", "level": "card",
                                "summary": "", "progress": "", "tasks": [],
                                "sessions": [sid], "linked_cwds": ["/repo/myproj"],
                                "last_activity_at": HOT_LA}]}]}


# ---- 直通:title 即卡名 ------------------------------------------------------


def test_title_passthrough_heals_stale_prior():
    """触发案例:改派后 Layer-1 title 自纠,装配器不得再用 prior 焊死。"""
    prior = prior_with("s1", "HSF 工作区概览")
    mm = run([mk_summary("s1", title="meta-center 预发域名评估单创建")], prior=prior)
    card = cards_of(mm)[0]
    assert card["name"] == "meta-center 预发域名评估单创建"
    assert card["id"] == "card::s1"          # DD-029: 改名永不碰 id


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


def test_prompt_rule15_has_mission_clause():
    text = (Path(REPO) / "prompts" / "summarize-session.md").read_text()
    assert "delegated_task" in text          # Rule 15 提到委派任务
    assert "工作区概览" in text               # 活动名反例在册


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
