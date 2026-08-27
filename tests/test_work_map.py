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


def mature_mindmap():
    value = mindmap()
    for suffix in ("d", "e", "f", "g"):
        value["workspaces"][0]["initiatives"].append({
            "id": f"family-{suffix}", "name": f"长期方向 {suffix.upper()}",
            "card_revision": 1, "work_state": "active",
            "agent_activity": "idle", "progress": "持续推进稳定能力。",
        })
    return value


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
                "action_phrase": "收口工作面直达", "phase": "development",
                "child_order": ["child-a"],
                "contribution": "统一入口", "diagnosis": {
                    "kind": "advancing", "text": "原型已确认。", "confidence": .9,
                },
            }, {
                "family_id": "family-b", "subject_label": "生命周期",
                "action_phrase": "验证父子状态隔离", "phase": "testing",
                "child_order": [],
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
                "action_phrase": "投影当前脉络", "phase": "exploration",
                "child_order": [],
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
    assert family["cards"][0]["intent"] == ""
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


def test_input_marks_sealed_delivery_as_historical_instead_of_active():
    value = mindmap()
    value["workspaces"][0]["initiatives"].append({
        "id": "sealed::mr::42", "name": "历史 MR", "sealed": True,
        "progress": "已经合入。", "artifacts": [{"type": "mr", "status": "merged"}],
    })

    source = work_map.build_input(value)
    sealed = next(
        family["cards"][0]
        for project in source["projects"] for family in project["families"]
        if family["family_id"] == "sealed::mr::42"
    )

    assert sealed["historical_delivery"] is True
    assert sealed["work_state"] == "historical"


def test_normalizer_keeps_historical_delivery_out_of_current_worklines():
    value = mindmap()
    value["workspaces"][0]["initiatives"].append({
        "id": "sealed::mr::42", "name": "历史 MR", "sealed": True,
        "progress": "已经合入。",
    })
    source = work_map.build_input(value)
    raw = candidate()
    stray = raw["projects"][0]
    stray["family_order"].append("sealed::mr::42")
    stray["goals"][0]["members"].append({
        "family_id": "sealed::mr::42", "role": "提供历史交付证据",
    })
    stray["family_assessments"].append({
        "family_id": "sealed::mr::42", "subject_label": "历史 MR",
        "action_phrase": "保留交付证据", "phase": "wrapping_up",
        "child_order": [], "contribution": "历史证据",
        "diagnosis": {"kind": "wrapping_up", "text": "已经合入。", "confidence": 1},
    })

    normalized = work_map.normalize_candidate(
        json.dumps(raw, ensure_ascii=False), source)
    project = normalized["projects"][0]

    assert [member["family_id"] for member in project["goals"][0]["members"]] == [
        "family-a", "family-b",
    ]
    assert "sealed::mr::42" in project["independent_family_ids"]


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
    snapshot = {
        "input_digest": source["input_digest"],
        "prompt_version": work_map.PROMPT_VERSION,
    }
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


def test_auto_refresh_rebuilds_a_snapshot_from_an_old_prompt_version():
    ticks = [0.0]
    source = work_map.build_input(mindmap())
    snapshot = {
        "input_digest": source["input_digest"],
        "prompt_version": work_map.PROMPT_VERSION - 1,
    }
    gate = work_map.AutoRefreshGate(
        cooldown_seconds=300,
        monotonic=lambda: ticks[0],
    )

    assert gate.due(source, snapshot) is False
    pending = gate.schedule_status(source, snapshot)
    assert pending["activity_pending"] is True
    assert pending["next_refresh_in_seconds"] == 300

    ticks[0] = 300
    assert gate.due(source, snapshot) is True

    current = {**snapshot, "prompt_version": work_map.PROMPT_VERSION}
    assert gate.due(source, current) is False
    assert gate.schedule_status(source, current)["activity_pending"] is False


def test_prompt_upgrade_does_not_anchor_ai_to_the_obsolete_snapshot():
    previous = {
        "schema_version": work_map.SCHEMA_VERSION,
        "prompt_version": work_map.PROMPT_VERSION - 1,
        "projects": [{"project_key": "stray", "goals": [{
            "goal_id": "goal::obsolete", "title": "交付证据收口",
            "outcome": "按交付状态聚合。", "members": [],
        }]}],
    }

    upgraded = work_map.build_input(mindmap(), previous=previous)
    current = work_map.build_input(
        mindmap(), previous={**previous, "prompt_version": work_map.PROMPT_VERSION})

    assert upgraded["previous_snapshot"] is None
    assert current["previous_snapshot"]["projects"][0]["goals"][0]["title"] == (
        "交付证据收口")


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


def test_prompt_groups_by_stable_direction_and_keeps_phase_separate():
    value = mindmap()
    value["workspaces"][0]["initiatives"] = [{
        "id": "feature-a", "name": "空闲连接功能",
        "work_state": "active", "agent_activity": "idle",
        "progress": "功能已完成，当前只在修正 CI 矩阵配置。",
        "artifacts": [{"type": "mr", "title": "功能交付 MR"}],
    }, {
        "id": "feature-b", "name": "虚拟线程正式包",
        "work_state": "active", "agent_activity": "idle",
        "progress": "代码与主测试已通过，正在等外部门禁后发版。",
        "next_step": "稳定后复跑发版门禁",
    }, {
        "id": "review-a", "name": "OpenAPI 方案评审",
        "work_state": "active", "agent_activity": "idle",
        "progress": "正在确认资源边界并回写设计文档。",
    }, {
        "id": "review-b", "name": "跨网关路由评审",
        "work_state": "active", "agent_activity": "idle",
        "progress": "正在收敛迁移门禁和评审口径。",
    }]

    prompt = work_map.WorkMapService._prompt(work_map.build_input(value))

    assert "<workline-structure-input>" in prompt
    assert "<current-phase-input>" in prompt
    assert "工作线结构的唯一依据" in prompt
    assert "按产品方向、能力域或持续交付对象组织" in prompt
    assert "方案评审 / 开发 / 测试 / 发版 / 问题排查”是 `phase`" in prompt
    assert "长期在增强 / 标准化 / 治理哪个产品对象或能力域" in prompt
    assert "交付验证与兼容门禁" in prompt
    assert "通常只更新 phase" in prompt
    assert "同一稳定方向承担可解释的不同交付作用" in prompt
    assert "一次改 CI、等门禁、补文档" in prompt
    assert "不要求 family 之间存在直接依赖" in prompt
    assert "分类的产品价值是压缩长列表" in prompt
    assert "对外接入契约 / 资源与路由标准" in prompt
    assert "核心运行时语义（线程、连接" in prompt
    assert "CLI、本机调用、Probe 等操作工具" in prompt
    assert "发包、CI 和兼容门禁只说明" in prompt
    assert "比较所有 active family" in prompt
    assert "已有 6 个以上 active family" in prompt
    assert "超过一半" in prompt
    assert "本机调用工具能力" in prompt
    assert "已交付证据”是状态" in prompt
    assert "连续出现两轮后才应用" in prompt
    assert "功能已完成，当前只在修正 CI 矩阵配置" in prompt
    assert "正在收敛迁移门禁和评审口径" in prompt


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
    assert snapshot["family_assessments"][0]["phase"] == "development"


def test_workline_title_is_frozen_when_membership_stays_the_same():
    source = work_map.build_input(mindmap())
    baseline = work_map.validate_candidate(
        json.dumps(candidate(), ensure_ascii=False), source)
    changed = candidate()
    changed["projects"][0]["goals"][0].update(
        title="AI 临时换的新名字",
        outcome="AI 临时改写的新定义。",
    )

    snapshot = work_map.validate_candidate(
        json.dumps(changed, ensure_ascii=False), source, previous=baseline)

    goal = snapshot["projects"][0]["goals"][0]
    assert goal["goal_id"] == baseline["projects"][0]["goals"][0]["goal_id"]
    assert goal["title"] == "可靠导航"
    assert goal["outcome"] == "导航便捷且不破坏生命周期。"


def test_first_real_workline_is_not_delayed_by_an_empty_previous_map():
    source = work_map.build_input(mindmap())
    sparse = candidate()
    sparse["projects"][0]["goals"] = []
    sparse["projects"][0]["independent_family_ids"] = ["family-a", "family-b"]
    baseline = work_map.validate_candidate(
        json.dumps(sparse, ensure_ascii=False), source)

    snapshot = work_map.validate_candidate(
        json.dumps(candidate(), ensure_ascii=False), source, previous=baseline)

    assert [goal["title"] for goal in snapshot["projects"][0]["goals"]] == [
        "可靠导航",
    ]
    assert snapshot["structure_proposals"] == {}


def test_phase_process_workline_title_gets_one_quality_reconsideration():
    value = candidate()
    value["projects"][0]["goals"][0]["title"] = "交付门禁与发布收口"

    issues = work_map._candidate_quality_issues(
        value, work_map.build_input(mindmap()))

    assert len(issues) == 1
    assert "durable product object or capability" in issues[0]


def test_mature_project_with_more_than_half_independent_gets_reconsidered():
    issues = work_map._candidate_quality_issues(
        candidate(), work_map.build_input(mature_mindmap()))

    assert len(issues) == 1
    assert "leaves 4 of 6 active families independent" in issues[0]


def test_prompt_upgrade_can_replace_a_bad_workline_name_immediately():
    source = work_map.build_input(mindmap())
    baseline = work_map.validate_candidate(
        json.dumps(candidate(), ensure_ascii=False), source)
    baseline["prompt_version"] = work_map.PROMPT_VERSION - 1
    changed = candidate()
    changed["projects"][0]["goals"][0].update(
        title="Stray 导航与生命周期",
        outcome="持续增强导航能力并守住 Card 生命周期边界。",
    )

    snapshot = work_map.validate_candidate(
        json.dumps(changed, ensure_ascii=False), source, previous=baseline)

    goal = snapshot["projects"][0]["goals"][0]
    assert goal["title"] == "Stray 导航与生命周期"
    assert goal["outcome"] == "持续增强导航能力并守住 Card 生命周期边界。"
    assert snapshot["structure_proposals"] == {}


def test_membership_change_requires_two_consecutive_structure_candidates():
    value = mindmap()
    value["workspaces"][0]["initiatives"].append({
        "id": "family-d", "name": "提示词稳定性", "card_revision": 1,
        "work_state": "active", "agent_activity": "idle",
        "progress": "验证工作线结构不会每轮漂移。",
    })
    source = work_map.build_input(value)
    initial = candidate()
    stray = initial["projects"][0]
    stray["family_order"].append("family-d")
    stray["independent_family_ids"] = ["family-d"]
    stray["family_assessments"].append({
        "family_id": "family-d", "subject_label": "结构稳定",
        "action_phrase": "验证分组迁移滞后", "phase": "testing",
        "child_order": [], "contribution": "保护空间记忆",
        "diagnosis": {"kind": "advancing", "text": "正在验证。", "confidence": .9},
    })
    baseline = work_map.validate_candidate(
        json.dumps(initial, ensure_ascii=False), source)

    proposed = json.loads(json.dumps(initial, ensure_ascii=False))
    proposed_stray = proposed["projects"][0]
    proposed_stray["goals"][0]["members"] = [
        {"family_id": "family-b", "role": "验证稳定边界"},
        {"family_id": "family-d", "role": "验证迁移滞后"},
    ]
    proposed_stray["independent_family_ids"] = ["family-a"]

    first = work_map.validate_candidate(
        json.dumps(proposed, ensure_ascii=False), source, previous=baseline)
    assert [member["family_id"] for member in first["projects"][0]["goals"][0]["members"]] == [
        "family-a", "family-b",
    ]
    assert first["projects"][0]["independent_family_ids"] == ["family-d"]
    assert first["structure_proposals"]["stray"]["observations"] == 1

    second = work_map.validate_candidate(
        json.dumps(proposed, ensure_ascii=False), source, previous=first)
    assert [member["family_id"] for member in second["projects"][0]["goals"][0]["members"]] == [
        "family-b", "family-d",
    ]
    assert second["projects"][0]["independent_family_ids"] == ["family-a"]
    assert second["structure_proposals"] == {}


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
        payload = json.loads(prompt.split("<workline-structure-input>\n", 1)[1]
                             .split("\n</workline-structure-input>", 1)[0])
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


def test_service_rebuilds_one_project_without_erasing_other_project_memory(tmp_path):
    source = work_map.build_input(mindmap())
    baseline = work_map.validate_candidate(
        json.dumps(candidate(), ensure_ascii=False), source)
    (tmp_path / "work-map.json").write_text(
        json.dumps(baseline, ensure_ascii=False))
    changed = candidate()
    changed["projects"][0]["goals"][0].update(
        title="重新理解的导航能力",
        outcome="按当前全部 Card 重新建立工作脉络。",
    )
    seen = {}
    committed = []

    def runner(prompt):
        payload = json.loads(prompt.split("<workline-structure-input>\n", 1)[1]
                             .split("\n</workline-structure-input>", 1)[0])
        seen.update(payload)
        return json.dumps(changed, ensure_ascii=False), 0

    service = work_map.WorkMapService(tmp_path, runner=runner)
    try:
        assert service.refresh(
            mindmap(), rebuild_project_keys={"stray"},
            on_commit=lambda snapshot: committed.append(snapshot["run_id"]),
        ) is True
        assert service.wait_for_idle()
        rebuilt = service.load()
        assert rebuilt["projects"][0]["goals"][0]["title"] == "重新理解的导航能力"
        assert [item["project_key"] for item in seen["previous_snapshot"]["projects"]] == [
            "desktop",
        ]
        assert committed == [rebuilt["run_id"]]
        assert service.status()["rebuild_project_keys"] == []
    finally:
        service.close()


def test_service_reconsiders_an_all_independent_mature_project_once(tmp_path):
    sparse = candidate()
    sparse["projects"][0]["goals"] = []
    sparse["projects"][0]["independent_family_ids"] = ["family-a", "family-b"]
    calls = []

    def runner(prompt):
        calls.append(prompt)
        value = sparse if len(calls) == 1 else candidate()
        return json.dumps(value, ensure_ascii=False), 0

    service = work_map.WorkMapService(tmp_path, runner=runner)
    try:
        assert service.refresh(mature_mindmap()) is True
        assert service.wait_for_idle()
        snapshot = service.load()
        assert len(calls) == 2
        assert "<candidate-quality-feedback>" in calls[1]
        assert "previous_snapshot\": null" in calls[1]
        assert snapshot["projects"][0]["goals"][0]["title"] == "可靠导航"
        assert snapshot["quality_review"]["retried"] is True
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
