import json
import sys
from pathlib import Path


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
        }],
    }
    return root, [root, child], resources


def worker_answer(prompt):
    payload = json.loads(
        prompt.split("<task-map-input>\n", 1)[1].split("\n</task-map-input>", 1)[0]
    )
    return json.dumps({
        "title": "Mixed-SAR 双向兼容",
        "summary": "跨两个仓库完成运行时与 Mini Mock 适配。",
        "focus": "先修复 hsfops-mini 的卡点 CI。",
        "workstreams": [{
            "id": "mock", "title": "Mock 兼容",
            "purpose": "完成 Mock 参数透传。",
            "card_ids": ["card-mock"],
        }],
        "resources": [{
            "resource_id": "mr-mock",
            "disposition": "current_delivery", "role": "implementation",
            "reason": "子卡的实际 MR，会阻塞兼容验证。",
            "workstream_id": "mock", "order_hint": 1, "depends_on": [],
        }, {
            "resource_id": "issue",
            "disposition": "current_delivery", "role": "requirement",
            "reason": "定义参数语义和验收边界。",
            "workstream_id": "mock", "order_hint": None, "depends_on": [],
        }, {
            "resource_id": "research-pr",
            "disposition": "research_evidence", "role": "research_evidence",
            "reason": "只是研究外部贡献模式的案例。",
            "workstream_id": "mock", "order_hint": None, "depends_on": [],
        }, {
            "resource_id": "doc-url",
            "disposition": "current_delivery", "role": "design_basis",
            "reason": "实现与评审引用的设计文档。",
            "workstream_id": "mock", "order_hint": None, "depends_on": [],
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
    assert first["map_state"] in {"building", "ready"}
    assert "research-pr" not in {row["id"] for row in first["resources"]}
    assert service.wait_for_idle()

    ready = service.assemble(root, cards, resources)
    assert ready["map_state"] == "ready"
    assert ready["title"] == "Mixed-SAR 双向兼容"
    assert [row["id"] for row in ready["resources"]] == ["mr-mock", "issue", "doc-url"]
    mr = next(row for row in ready["resources"] if row["id"] == "mr-mock")
    assert mr["display_title"] == "hsfops-mini · Mini Mock 参数透传"
    assert mr["status_bucket"] == "bad"
    assert mr["merge_gate"] == {
        "comments": "unknown", "blocking_ci": "failed",
        "review_evidence": "unknown", "ready": False,
    }
    assert ready["attention_resource_ids"] == ["mr-mock"]
    assert ready["diagnostics"] == {
        "candidate_count": 4, "current_count": 3, "process_count": 0,
        "research_count": 1, "excluded_count": 0,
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


def test_weak_transcript_pr_cannot_be_promoted_to_delivery():
    root, cards, resources = family()
    candidates = task_map.build_candidates(root, cards, resources)
    revision = task_map._candidate_revision(root, cards, candidates)
    raw = json.dumps({
        "title": "任务", "summary": "资源关系。",
        "workstreams": [{"id": "one", "title": "当前", "card_ids": ["card-root"]}],
        "resources": [{
            "resource_id": "research-pr",
            "disposition": "current_delivery", "role": "implementation",
            "reason": "标题看起来相关。", "workstream_id": "one",
        }, {
            "resource_id": "mr-mock",
            "disposition": "current_delivery", "role": "implementation",
            "reason": "子卡实际 MR。", "workstream_id": "one",
        }],
    }, ensure_ascii=False)
    snapshot = task_map.validate_snapshot(raw, root, cards, candidates, revision)
    refs = {row["resource_id"]: row for row in snapshot["resource_refs"]}
    assert refs["research-pr"]["disposition"] == "excluded"
    assert refs["mr-mock"]["disposition"] == "current_delivery"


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
    service.assemble(root, cards, resources)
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
