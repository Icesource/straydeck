import json
import sys
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
import _task_map as task_map


def family():
    root = {
        "id": "card-root", "name": "HSF 研发推进", "generation": 3,
        "cwd": "/work/hsf-workspace", "progress": "正在完成 Mixed-SAR。",
        "next_step": "修复 Mini Mock CI。",
    }
    child = {
        "id": "card-mock", "parent_id": "card-root", "name": "HSF Ops Mini Mock",
        "generation": 1, "worktree": "/work/hsfops-mini", "sessions": ["sid-mock"],
    }
    resources = {
        "card-root": [{
            "id": "research-pr", "card_id": "card-root", "type": "url",
            "resource_type": "pr", "ref_id": "17958",
            "title": "外部贡献者成功案例", "subtitle": "openai/codex · !17958",
            "url": "https://github.com/openai/codex/pull/17958", "status": "merged",
            "fingerprint": "r1", "category": "research",
            "provider_identity": "gh-pr:17958",
        }, {
            "id": "issue", "card_id": "card-root", "type": "url",
            "resource_type": "issue", "ref_id": "18396",
            "title": "序列化参数语义", "url": "https://example.test/issue/18396",
            "status": "open", "fingerprint": "i1",
        }, {
            "id": "doc-url", "card_id": "card-root", "type": "url",
            "resource_type": "doc", "ref_id": "DD-053",
            "title": "Mixed-SAR 设计", "url": "https://example.test/docs/mixed-sar",
            "status": "current", "fingerprint": "d1",
        }],
        "card-mock": [{
            "id": "mr-mock", "card_id": "card-mock", "type": "url",
            "resource_type": "mr", "ref_id": "193",
            "title": "MR 193 · Mini Mock 参数透传",
            "subtitle": "hsfops-mini · !193",
            "url": "https://example.test/hsfops-mini/merge_requests/193",
            "status": "CI failed", "fingerprint": "m1",
            "provider_identity": "codereview:193",
        }],
    }
    return root, [root, child], resources


def worker_answer(prompt):
    payload = json.loads(
        prompt.split("<task-map-input>\n", 1)[1].split("\n</task-map-input>", 1)[0]
    )
    return json.dumps({
        "epoch": {
            "id": "epoch::mixed-sar", "title": "Mixed-SAR 双向兼容",
            "summary": "跨两个仓库完成运行时与 Mini Mock 适配。",
            "focus": "先修复 hsfops-mini 的卡点 CI。",
            "card_ids": ["card-root", "card-mock"],
        },
        "epoch_decision": {
            "action": "continue", "reason": "仍是同一交付。", "confidence": "high",
        },
        "resources": [{
            "resource_id": "mr-mock",
            "placement": "current", "role": "implementation", "phase": "validation",
            "reason": "子卡的实际 MR，会阻塞兼容验证。",
            "owner_card_ids": ["card-mock"], "replaces": [], "confidence": "high",
        }, {
            "resource_id": "issue",
            "placement": "current", "role": "requirement", "phase": "requirement",
            "reason": "定义参数语义和验收边界。",
            "owner_card_ids": ["card-root"], "replaces": [], "confidence": "high",
        }, {
            "resource_id": "research-pr",
            "placement": "research", "role": "research_evidence", "phase": "requirement",
            "reason": "只是研究外部贡献模式的案例。",
            "owner_card_ids": ["card-root"], "replaces": [], "confidence": "high",
        }, {
            "resource_id": "doc-url",
            "placement": "current", "role": "design_basis", "phase": "documentation",
            "reason": "实现与评审引用的设计文档。",
            "owner_card_ids": ["card-root"], "replaces": [], "confidence": "high",
        }],
        "relations": [{
            "from": "doc-url", "to": "issue", "type": "documents",
            "reason": "设计文档解释需求的兼容边界。", "confidence": "high",
        }, {
            "from": "mr-mock", "to": "issue", "type": "implements",
            "reason": "MR 落实需求定义的参数透传。", "confidence": "high",
        }, {
            "from": "mr-mock", "to": "doc-url", "type": "depends_on",
            "reason": "MR 评审依赖设计边界先稳定。", "confidence": "medium",
        }],
        "merge_plan": {
            "levels": [{"order": 1, "resource_ids": ["mr-mock"]}],
            "reason": "先完成 Mock 验证。",
        },
        "next_actions": [{
            "resource_id": "mr-mock", "action": "修复卡点 CI", "reason": "阻塞验证",
        }],
    }, ensure_ascii=False)


def test_family_map_is_non_blocking_persisted_and_joins_live_facts(tmp_path):
    root, cards, resources = family()
    calls = []

    def runner(_root, prompt):
        calls.append(prompt)
        return worker_answer(prompt), 0

    service = task_map.TaskMapService(tmp_path, runner=runner)
    first = service.assemble(root, cards, resources)
    assert first["map_state"] == "deterministic"
    assert "research-pr" not in {row["id"] for row in first["resources"]}
    assert service.refresh(root, cards, resources) is True
    assert service.wait_for_idle()

    ready = service.assemble(root, cards, resources)
    assert ready["map_state"] == "ready"
    assert ready["title"] == "Mixed-SAR 双向兼容"
    assert [row["id"] for row in ready["resources"]] == ["mr-mock", "issue", "doc-url"]
    assert [row["id"] for row in ready["research_resources"]] == ["research-pr"]
    mr = next(row for row in ready["resources"] if row["id"] == "mr-mock")
    assert mr["display_title"] == "hsfops-mini · Mini Mock 参数透传"
    assert mr["status_bucket"] == "bad"
    assert mr["merge_gate"] == {
        "comments": "unknown", "blocking_ci": "failed",
        "review_evidence": "unknown", "ready": False,
    }
    assert ready["relations"] == [{
        "from": "doc-url", "to": "issue", "type": "documents",
        "reason": "设计文档解释需求的兼容边界。", "confidence": "high",
    }, {
        "from": "mr-mock", "to": "issue", "type": "implements",
        "reason": "MR 落实需求定义的参数透传。", "confidence": "high",
    }, {
        "from": "mr-mock", "to": "doc-url", "type": "depends_on",
        "reason": "MR 评审依赖设计边界先稳定。", "confidence": "medium",
    }]
    assert [edge["type"] for edge in mr["relations_out"]] == [
        "implements", "depends_on",
    ]
    issue = next(row for row in ready["resources"] if row["id"] == "issue")
    assert [edge["type"] for edge in issue["relations_in"]] == [
        "documents", "implements",
    ]
    assert next(stage for stage in ready["stages"] if stage["name"] == "发布")[
        "status"
    ] == "暂无资源"
    assert ready["attention_resource_ids"] == ["mr-mock"]
    assert task_map.current_provider_identities(
        tmp_path, active_root_ids={"card-root"}
    ) == {"codereview:193"}
    assert task_map.current_provider_identities(
        tmp_path, active_root_ids={"other-root"}
    ) == set()
    assert ready["diagnostics"] == {
        "candidate_count": 4, "current_count": 3, "process_count": 0,
        "research_count": 1, "excluded_count": 0, "unresolved_count": 0,
    }
    # Snapshot stores structure but not the status fact. A Provider refresh
    # immediately changes the projection without another AI call.
    resources["card-mock"][0]["status"] = "approved"
    refreshed = service.assemble(root, cards, resources)
    assert next(row for row in refreshed["resources"] if row["id"] == "mr-mock")[
        "status"
    ] == "approved"
    assert len(calls) == 1
    service.close()


def test_background_refresh_updates_provider_index_without_opening_view(tmp_path):
    root, cards, resources = family()
    service = task_map.TaskMapService(
        tmp_path, runner=lambda _root, prompt: (worker_answer(prompt), 0))

    assert service.refresh(root, cards, resources) is True
    assert service.wait_for_idle()

    assert task_map.current_provider_identities(
        tmp_path, active_root_ids={"card-root"}
    ) == {"codereview:193"}
    service.close()


def test_refresh_with_no_candidates_is_a_consumed_noop(tmp_path):
    root = {"id": "root", "name": "empty", "generation": 1}
    service = task_map.TaskMapService(
        tmp_path, runner=lambda _root, _prompt: ("{}", 0))

    assert service.refresh(root, [root], {"root": []}) is None
    service.close()


def test_weak_transcript_pr_cannot_be_promoted_to_delivery():
    root, cards, resources = family()
    candidates = task_map.build_candidates(root, cards, resources)
    revision = task_map._candidate_revision(root, cards, candidates)
    raw = json.dumps({
        "epoch": {"id": "epoch::one", "title": "任务", "summary": "资源关系。",
                  "focus": "", "card_ids": ["card-root"]},
        "epoch_decision": {"action": "continue", "confidence": "high"},
        "resources": [{
            "resource_id": "research-pr",
            "placement": "current", "role": "implementation", "phase": "implementation",
            "reason": "标题看起来相关。", "owner_card_ids": ["card-root"],
            "replaces": [], "confidence": "medium",
        }, {
            "resource_id": "mr-mock",
            "placement": "current", "role": "implementation", "phase": "implementation",
            "reason": "子卡实际 MR。", "owner_card_ids": ["card-mock"],
            "replaces": [], "confidence": "high",
        }],
        "relations": [], "merge_plan": {"levels": []}, "next_actions": [],
    }, ensure_ascii=False)
    snapshot = task_map.validate_snapshot(raw, root, cards, candidates, revision)
    refs = {row["resource_id"]: row for row in snapshot["resources"]}
    assert refs["research-pr"]["placement"] == "excluded"
    assert refs["mr-mock"]["placement"] == "current"


def test_unknown_gate_facts_stay_unknown_instead_of_ai_invention():
    gate = task_map._gate_projection({"status": "opened"})
    assert gate == {
        "comments": "unknown", "blocking_ci": "unknown",
        "review_evidence": "unknown", "ready": None,
    }
    approved = task_map._gate_projection({"status": "approved"})
    assert approved["review_evidence"] == "present"
    assert approved["comments"] == "unknown"
    assert approved["blocking_ci"] == "unknown"


def test_local_document_and_its_url_are_one_map_object_with_both_aliases():
    root = {"id": "root", "name": "task", "generation": 1}
    cards = [root]
    resources = {"root": [{
        "id": "local", "card_id": "root", "type": "file", "kind": "markdown",
        "title": "Mixed-SAR 兼容设计", "locator": "docs/design.md",
        "fingerprint": "local-v1",
    }, {
        "id": "remote", "card_id": "root", "type": "url", "kind": "url",
        "resource_type": "doc", "title": "Mixed-SAR 兼容设计",
        "url": "https://docs.example/mixed-sar", "status": "current",
        "fingerprint": "remote-v1",
    }]}

    candidates = task_map.build_candidates(root, cards, resources)

    assert len(candidates) == 1
    assert candidates[0]["alias_ids"] == ["local", "remote"]
    assert candidates[0]["fact"]["url"] == "https://docs.example/mixed-sar"
    assert candidates[0]["fact"]["status"] == "current"


def test_failed_builder_keeps_fallback_and_backs_off(tmp_path):
    root, cards, resources = family()
    calls = []

    def runner(_root, _prompt):
        calls.append("called")
        return "provider unavailable", 1

    service = task_map.TaskMapService(tmp_path, runner=runner)
    assert service.refresh(root, cards, resources) is True
    assert service.wait_for_idle()
    failed = service.assemble(root, cards, resources)
    assert failed["map_state"] == "deterministic"
    assert failed["map_error"] == "provider unavailable"
    assert failed["resources"]
    # Polling the view must not turn a failed background model into a
    # repeated paid call every few seconds.
    for _ in range(5):
        service.assemble(root, cards, resources)
    assert calls == ["called"]
    service.close()


def test_hard_candidates_survive_soft_budget_and_child_mentions_are_not_hard():
    root, cards, resources = family()
    resources["card-mock"][0]["subtitle"] = "unrelated/repo · !193"
    resources["card-root"] = [{
        "id": f"soft-{index}", "card_id": "card-root", "type": "url",
        "resource_type": "link", "title": f"研究链接 {index}",
        "url": f"https://example.test/research/{index}",
    } for index in range(task_map.MAX_SOFT_CANDIDATES + 20)]
    resources["card-root"].append({
        "id": "hard-change", "card_id": "card-root", "type": "diff",
        "title": "workspace change", "fingerprint": "change-1",
    })

    candidates = task_map.build_candidates(root, cards, resources)
    by_id = {row["resource_id"]: row for row in candidates}

    assert "hard-change" in by_id
    assert by_id["hard-change"]["hard_inclusion"] is True
    assert task_map._evidence_strength(
        resources["card-mock"][0], cards[1], root["id"]
    ) == "weak"
    assert len([row for row in candidates if not row["hard_inclusion"]]) \
        == task_map.MAX_SOFT_CANDIDATES


def test_override_removes_current_resource_without_mutating_snapshot():
    root, cards, resources = family()
    candidates = task_map.build_candidates(root, cards, resources)
    revision = task_map._candidate_revision(root, cards, candidates)
    snapshot = task_map.validate_snapshot(
        worker_answer('<task-map-input>\n{}\n</task-map-input>'),
        root, cards, candidates, revision)

    view = task_map.project(
        snapshot, root, cards, candidates, "ready",
        overrides={"mr-mock": {"map_excluded": True}},
    )

    assert "mr-mock" not in {row["id"] for row in view["resources"]}
    assert [row["id"] for row in view["removed_resources"]] == ["mr-mock"]
    assert next(row for row in snapshot["resources"] if row["resource_id"] == "mr-mock")[
        "placement"
    ] == "current"


def test_unresolved_hard_resource_stays_visible_in_secondary_projection():
    root, cards, resources = family()
    candidates = task_map.build_candidates(root, cards, resources)
    revision = task_map._candidate_revision(root, cards, candidates)
    answer = json.loads(worker_answer('<task-map-input>\n{}\n</task-map-input>'))
    next(row for row in answer["resources"] if row["resource_id"] == "mr-mock")[
        "placement"
    ] = "unresolved"
    snapshot = task_map.validate_snapshot(
        json.dumps(answer), root, cards, candidates, revision)

    view = task_map.project(snapshot, root, cards, candidates, "ready")

    assert "mr-mock" not in {row["id"] for row in view["resources"]}
    assert [row["id"] for row in view["unresolved_resources"]] == ["mr-mock"]


def test_epoch_switch_requires_explicit_signal_and_high_confidence():
    root, cards, resources = family()
    candidates = task_map.build_candidates(root, cards, resources)
    revision = task_map._candidate_revision(root, cards, candidates)
    first = task_map.validate_snapshot(
        worker_answer('<task-map-input>\n{}\n</task-map-input>'),
        root, cards, candidates, revision)
    answer = json.loads(worker_answer('<task-map-input>\n{}\n</task-map-input>'))
    answer["epoch"]["id"] = "epoch::next"
    answer["epoch_decision"] = {
        "action": "start_new", "reason": "任务切换", "confidence": "high",
    }

    refused = task_map.validate_snapshot(
        json.dumps(answer), root, cards, candidates, revision,
        previous=first, requested_signal="refresh")
    accepted = task_map.validate_snapshot(
        json.dumps(answer), root, cards, candidates, revision,
        previous=first, requested_signal="new_epoch")

    assert refused["epoch"]["id"] == first["epoch"]["id"]
    assert refused["epoch_decision"]["action"] == "continue"
    assert accepted["epoch"]["id"] == "epoch::next"
    assert accepted["epoch_decision"]["action"] == "start_new"


def test_current_resource_does_not_flicker_to_excluded_without_lifecycle_evidence():
    root, cards, resources = family()
    candidates = task_map.build_candidates(root, cards, resources)
    revision = task_map._candidate_revision(root, cards, candidates)
    first = task_map.validate_snapshot(
        worker_answer('<task-map-input>\n{}\n</task-map-input>'),
        root, cards, candidates, revision)
    answer = json.loads(worker_answer('<task-map-input>\n{}\n</task-map-input>'))
    next(row for row in answer["resources"] if row["resource_id"] == "doc-url")[
        "placement"
    ] = "excluded"

    next_snapshot = task_map.validate_snapshot(
        json.dumps(answer), root, cards, candidates, revision, previous=first)

    assert next(
        row for row in next_snapshot["resources"] if row["resource_id"] == "doc-url"
    )["placement"] == "current"


def test_dependency_cycle_rejects_whole_ai_snapshot():
    root, cards, resources = family()
    candidates = task_map.build_candidates(root, cards, resources)
    revision = task_map._candidate_revision(root, cards, candidates)
    answer = json.loads(worker_answer('<task-map-input>\n{}\n</task-map-input>'))
    answer["relations"] = [{
        "from": "mr-mock", "to": "issue", "type": "depends_on",
        "reason": "one", "confidence": "high",
    }, {
        "from": "issue", "to": "mr-mock", "type": "depends_on",
        "reason": "two", "confidence": "high",
    }]

    with pytest.raises(ValueError, match="dependency cycle"):
        task_map.validate_snapshot(
            json.dumps(answer), root, cards, candidates, revision)
