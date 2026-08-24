import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
import _work_map as work_map


def mindmap(progress="正在收口导航结构。"):
    def card(card_id, name, *, parent_id=None, revision=1, artifacts=None):
        value = {
            "id": card_id, "name": name, "card_revision": revision,
            "work_state": "active", "agent_activity": "idle",
            "progress": progress, "artifacts": artifacts or [],
        }
        if parent_id:
            value["parent_id"] = parent_id
        return value

    return {"workspaces": [{
        "name": "stray",
        "initiatives": [
            card("family-a", "导航重构", artifacts=[{
                "id": "doc-a", "type": "file", "title": "DD-060",
                "summary": "工作脉络设计",
            }]),
            card("child-a", "工作面直达", parent_id="family-a"),
            card("family-b", "生命周期回归"),
        ],
    }, {
        "name": "desktop",
        "initiatives": [card("family-c", "灵动岛压缩")],
    }]}


def candidate():
    return {
        "project_order": ["stray", "desktop"],
        "projects": [{
            "project_key": "stray", "display_name": "Stray 注意力驾驶舱",
            "tier": "main",
            "summary": "统一导航与事实边界。",
            "family_order": ["family-a", "family-b"],
            "goals": [{
                "title": "可靠导航", "outcome": "导航便捷且不破坏生命周期。",
                "assessment": "正在共同收口。",
                "members": [
                    {"family_id": "family-a", "role": "提供交互入口"},
                    {"family_id": "family-b", "role": "守住事实边界"},
                ],
            }],
            "independent_family_ids": [],
            "family_assessments": [{
                "family_id": "family-a", "subject_label": "Stray 导航",
                "action_phrase": "收口工作面直达", "child_order": ["child-a"],
                "contribution": "统一入口", "diagnosis": {
                    "kind": "advancing", "text": "原型已确认。", "confidence": .9,
                },
            }, {
                "family_id": "family-b", "subject_label": "生命周期",
                "action_phrase": "验证父子状态隔离", "child_order": [],
                "contribution": "保护事实", "diagnosis": {
                    "kind": "wrapping_up", "text": "回归接近收口。", "confidence": .8,
                },
            }],
        }, {
            "project_key": "desktop", "display_name": "桌面入口",
            "tier": "side",
            "summary": "压缩当前工作脉络。",
            "family_order": ["family-c"], "goals": [],
            "independent_family_ids": ["family-c"],
            "family_assessments": [{
                "family_id": "family-c", "subject_label": "灵动岛",
                "action_phrase": "投影当前脉络", "child_order": [],
                "contribution": "余光入口", "diagnosis": {
                    "kind": "quiet", "text": "等待后续验收。", "confidence": .7,
                },
            }],
        }],
        "relations": [{
            "from_family_id": "family-b", "to_family_id": "family-a",
            "type": "validates", "text": "生命周期回归验证导航。", "confidence": .9,
        }],
    }


def test_input_keeps_card_families_and_resource_facts_intact():
    source = work_map.build_input(
        mindmap(),
        workbench={"open_card_ids": ["child-a"], "active_card_id": "child-a"},
    )

    assert [project["project_key"] for project in source["projects"]] == ["stray", "desktop"]
    family = source["projects"][0]["families"][0]
    assert family["family_id"] == "family-a"
    assert [card["card_id"] for card in family["cards"]] == ["family-a", "child-a"]
    assert family["cards"][0]["resources"][0]["title"] == "DD-060"
    assert family["cards"][1]["is_current"] is True

    changed = work_map.build_input(mindmap("摘要事实已变化。"))
    navigation_only = work_map.build_input(
        mindmap(), workbench={"active_card_id": "family-b"})
    assert changed["input_digest"] != source["input_digest"]
    assert changed["topology_digest"] == source["topology_digest"]
    assert navigation_only["input_digest"] == source["input_digest"]
    assert navigation_only["topology_digest"] == source["topology_digest"]


def test_input_never_promotes_an_orphan_child_to_a_family():
    value = mindmap()
    value["workspaces"][0]["initiatives"] = [{
        "id": "orphan", "parent_id": "archived-parent", "name": "子卡",
        "work_state": "active", "card_revision": 2,
    }]

    source = work_map.build_input(value)

    assert [project["project_key"] for project in source["projects"]] == ["desktop"]
    assert all(
        family["family_id"] != "orphan"
        for project in source["projects"] for family in project["families"]
    )


def test_auto_refresh_waits_five_minutes_and_only_runs_for_card_fact_activity():
    ticks = [0.0]
    wall = [datetime.now(timezone.utc).timestamp()]
    value = mindmap()
    value["workspaces"][0]["initiatives"][0]["last_activity_at"] = (
        datetime.fromtimestamp(wall[0], timezone.utc).isoformat())
    source = work_map.build_input(value)
    gate = work_map.AutoRefreshGate(
        cooldown_seconds=300,
        activity_grace_seconds=360,
        monotonic=lambda: ticks[0],
        wall_clock=lambda: wall[0],
    )

    assert gate.due(source, None) is False
    initial = gate.schedule_status(source, None)
    assert initial["activity_pending"] is True
    assert initial["next_refresh_in_seconds"] == 300
    ticks[0] = 299
    assert gate.due(source, None) is False
    assert gate.schedule_status(source, None)["next_refresh_in_seconds"] == 1
    ticks[0] = 300
    assert gate.due(source, None) is True
    assert gate.schedule_status(source, None)["next_refresh_in_seconds"] == 0
    gate.mark_scheduled()
    assert gate.schedule_status(source, None)["next_refresh_in_seconds"] == 300

    # The successful snapshot clears dirty state. Workbench navigation is not
    # part of the digest and therefore cannot spend another AI run.
    snapshot = {"input_digest": source["input_digest"]}
    navigated = work_map.build_input(
        value, workbench={"active_card_id": "family-b"})
    ticks[0] = 900
    assert navigated["input_digest"] == source["input_digest"]
    assert gate.due(navigated, snapshot) is False
    assert gate.schedule_status(navigated, snapshot)["activity_pending"] is False


def test_auto_refresh_ignores_old_startup_data_but_observes_a_new_card():
    ticks = [0.0]
    wall = [datetime.now(timezone.utc).timestamp()]
    old = mindmap()
    old["workspaces"][0]["initiatives"][0]["last_activity_at"] = (
        datetime.fromtimestamp(wall[0] - 3600, timezone.utc).isoformat())
    old_source = work_map.build_input(old)
    gate = work_map.AutoRefreshGate(
        cooldown_seconds=300,
        monotonic=lambda: ticks[0],
        wall_clock=lambda: wall[0],
    )

    assert gate.due(old_source, None) is False
    ticks[0] = 600
    new = mindmap()
    new["workspaces"][0]["initiatives"].append({
        "id": "family-new", "name": "刚新增的 Card",
        "work_state": "active", "card_revision": 1,
    })
    new_source = work_map.build_input(new)
    # A digest transition observed by the running serve is activity even if a
    # producer omitted its timestamp. The previous cooldown has elapsed.
    assert gate.due(new_source, None) is True


def test_prompt_prioritizes_unresolved_family_work_over_card_freshness(tmp_path):
    value = mindmap()
    cards = value["workspaces"][0]["initiatives"]
    cards[0].update(
        agent_activity="done_unread",
        activity_reason="父卡已有结果",
        progress="父卡交付完成。",
    )
    cards[1].update(
        agent_activity="running",
        activity_reason="子卡出现系统性 E2E 失败",
        progress="仍有九个矩阵失败，需要定位根因。",
    )
    cards[2].update(
        agent_activity="done_unread",
        activity_reason="八天前已完成",
        progress="主要交付已经完成，没有下一步。",
    )

    prompt = work_map.WorkMapService._prompt(work_map.build_input(value))

    # This is the ordering contract: the worker sees both Card-level facts,
    # but must judge attention at family level.  Neither a parent's completion
    # nor an unread/stale result may hide a still-failing child branch.
    assert "必须先汇总整个 family" in prompt
    assert "主卡自身状态不能代表 family" in prompt
    assert "done_unread` 只表示当前 Turn 已产出且结果待查看" in prompt
    assert "不表示 Card 或任务完成" in prompt
    assert "任何机械状态都不能直接决定重要性" in prompt
    assert "只有 progress / next_step / blocker 等内容证据" in prompt
    assert "项目排序优先看它是否承载用户持续负责的核心工作" in prompt
    assert "临时问答、消费咨询、占位会话或偶发兴趣" in prompt
    assert "不能把一轮新对话误判为项目重要性变化" in prompt
    assert "previous_snapshot 用于抑制无意义跳动" in prompt
    assert "每个 goal 是一个工作线单元" in prompt
    assert "工作线的全部 member 连续写入 `family_order`" in prompt
    assert "后者不得排在该工作线前面" in prompt
    assert "family_order` 必须与 diagnosis 的语义" in prompt
    assert "子卡出现系统性 E2E 失败" in prompt
    assert "八天前已完成" in prompt


def test_validator_owns_all_three_ordering_levels_and_stable_subjects():
    source = work_map.build_input(mindmap())
    previous = {
        "schema_version": 1, "memory_revision": 4,
        "family_assessments": [{
            "family_id": "family-a", "subject_label": "既有导航标签",
        }],
        "projects": [], "ordering": {"revision": 3},
    }
    snapshot = work_map.validate_candidate(
        json.dumps(candidate(), ensure_ascii=False), source,
        previous=previous, ordering_revision=4,
    )

    assert snapshot["ordering"]["project_keys"] == ["stray", "desktop"]
    assert snapshot["projects"][0]["display_name"] == "Stray 注意力驾驶舱"
    assert [project["tier"] for project in snapshot["projects"]] == ["main", "side"]
    assert snapshot["ordering"]["family_ids_by_project"]["stray"] == ["family-a", "family-b"]
    assert snapshot["ordering"]["child_ids_by_family"]["family-a"] == ["child-a"]
    assert snapshot["memory_revision"] == 5
    assert snapshot["family_assessments"][0]["subject_label"] == "既有导航标签"


@pytest.mark.parametrize("mutation, message", [
    (lambda value: value["projects"][0].update(family_order=["family-a"]), "family_order"),
    (lambda value: value["projects"][0]["family_assessments"][0].update(child_order=[]), "child_order"),
])
def test_validator_rejects_partial_identity_coverage(mutation, message):
    value = candidate()
    mutation(value)
    with pytest.raises(ValueError, match=message):
        work_map.validate_candidate(json.dumps(value), work_map.build_input(mindmap()))


def test_runtime_normalizer_repairs_coverage_without_moving_identity():
    source = work_map.build_input(mindmap())
    value = candidate()
    # Reproduce the three production failures: an omitted project, a truncated
    # family order, and a goal member borrowed from another project.
    value["projects"] = value["projects"][:1]
    stray = value["projects"][0]
    stray["family_order"] = ["family-a"]
    stray["goals"][0]["members"].append({
        "family_id": "family-c", "role": "错误的跨项目成员",
    })
    stray["family_assessments"][0]["child_order"] = []
    value["project_order"] = ["stray"]

    repaired = work_map.normalize_candidate(
        json.dumps(value, ensure_ascii=False), source)
    snapshot = work_map.validate_candidate(
        json.dumps(repaired, ensure_ascii=False), source)

    assert snapshot["ordering"]["project_keys"] == ["stray", "desktop"]
    assert snapshot["ordering"]["family_ids_by_project"]["stray"] == [
        "family-a", "family-b",
    ]
    assert snapshot["ordering"]["child_ids_by_family"]["family-a"] == ["child-a"]
    assert snapshot["projects"][0]["goals"][0]["members"] == [
        {"family_id": "family-a", "role": "提供交互入口"},
        {"family_id": "family-b", "role": "守住事实边界"},
    ]
    assert snapshot["projects"][1]["independent_family_ids"] == ["family-c"]
    assert {item["family_id"] for item in snapshot["family_assessments"]} == {
        "family-a", "family-b", "family-c",
    }


def test_service_commits_structurally_repaired_candidate(tmp_path):
    value = candidate()
    value["projects"].pop()
    value["project_order"] = ["stray"]
    service = work_map.WorkMapService(
        tmp_path, runner=lambda _prompt: (json.dumps(value), 0))
    try:
        assert service.refresh(mindmap()) is True
        assert service.wait_for_idle()
        assert service.status()["state"] == "idle"
        assert service.load()["ordering"]["project_keys"] == ["stray", "desktop"]
    finally:
        service.close()


def test_service_commits_one_atomic_snapshot_and_passes_previous_context(tmp_path):
    seen = {}

    def runner(prompt):
        payload = json.loads(prompt.split("<work-map-input>\n", 1)[1]
                             .split("\n</work-map-input>", 1)[0])
        seen.update(payload)
        return json.dumps(candidate(), ensure_ascii=False), 0

    service = work_map.WorkMapService(tmp_path, runner=runner)
    try:
        service.update_schedule({
            "activity_pending": True,
            "next_refresh_in_seconds": 300,
        })
        assert service.refresh(mindmap()) is True
        assert service.refresh(mindmap()) is False
        assert service.wait_for_idle()
        assert service.load()["state"] == "current"
        assert service.status()["state"] == "idle"
        assert service.status()["activity_pending"] is False
        assert service.status()["next_refresh_in_seconds"] is None
        assert seen["previous_snapshot"] is None
    finally:
        service.close()


def test_progress_changed_during_run_commits_then_converges_next_cycle(tmp_path):
    old = {"schema_version": 1, "run_id": "old", "ordering": {"revision": 1}}
    (tmp_path / "work-map.json").write_text(json.dumps(old))
    service = work_map.WorkMapService(
        tmp_path, runner=lambda _prompt: (json.dumps(candidate()), 0))
    try:
        changed = work_map.build_input(mindmap("AI 运行期间的新进展。"))
        assert service.refresh(mindmap(), latest_source=lambda: changed)
        assert service.wait_for_idle()
        assert service.load()["run_id"] != "old"
        assert service.status()["state"] == "idle"
        assert service.load()["input_digest"] != changed["input_digest"]
        assert service.load()["topology_digest"] == changed["topology_digest"]
    finally:
        service.close()


def test_topology_changed_during_run_retains_last_good_snapshot(tmp_path):
    old = {"schema_version": 1, "run_id": "old", "ordering": {"revision": 1}}
    (tmp_path / "work-map.json").write_text(json.dumps(old))
    service = work_map.WorkMapService(
        tmp_path, runner=lambda _prompt: (json.dumps(candidate()), 0))
    try:
        changed_value = mindmap()
        changed_value["workspaces"][0]["initiatives"].append({
            "id": "family-new", "name": "AI 运行期间新建的 Card",
            "work_state": "active", "card_revision": 1,
        })
        changed = work_map.build_input(changed_value)
        assert service.refresh(mindmap(), latest_source=lambda: changed)
        assert service.wait_for_idle()
        assert service.load()["run_id"] == "old"
        assert service.status()["state"] == "stale"
    finally:
        service.close()
