import json
import sys
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
import _delivery_map as delivery_map
import _assemble
import _reader


def family():
    root = {
        "id": "card-root", "name": "资源工作台", "generation": 4,
        "progress": "收敛跨仓库资源模型。",
    }
    resources = {
        "card-root": [{
            "id": "mr-core", "card_id": "card-root", "type": "url",
            "resource_type": "mr", "ref_id": "193",
            "title": "Snapshot 核心模型", "subtitle": "core · !193",
            "repo_name": "stray/core", "url": "https://code.test/core/-/merge_requests/193",
            "status": "merged", "provider_identity": "gl-mr:core:193",
            "provenance": ["provider_relation"],
            "gates": {
                "ci": {"state": "passed", "summary": "3 / 3 通过"},
                "review": {"state": "approved", "summary": "已批准"},
                "comments": {"state": "closed", "summary": "8 / 8 已处理"},
            },
        }, {
            "id": "mr-desktop", "card_id": "card-root", "type": "url",
            "resource_type": "mr", "ref_id": "197",
            "title": "依赖地图投影", "subtitle": "desktop · !197",
            "repo_name": "desktop",
            "url": "https://code.test/desktop/-/merge_requests/197",
            "status": "open", "provider_identity": "gl-mr:desktop:197",
            "provenance": ["provider_relation"],
            "gates": {
                "ci": {"state": "running", "summary": "2 / 3 通过"},
                "review": {"state": "pending", "summary": "等待评审"},
                "comments": {"state": "open", "summary": "4 / 5 已处理"},
            },
        }, {
            "id": "mr-docs", "card_id": "card-root", "type": "url",
            "resource_type": "mr", "ref_id": "42",
            "title": "交付依赖说明", "subtitle": "docs · !42",
            "repo_name": "docs", "url": "https://code.test/docs/-/merge_requests/42",
            "status": "open", "provider_identity": "gl-mr:docs:42",
            "provenance": ["provider_relation"],
        }, {
            "id": "issue-184", "card_id": "card-root", "type": "url",
            "resource_type": "issue", "ref_id": "184", "title": "资源工作台验收边界",
            "url": "https://work.test/issue/184", "status": "open",
        }, {
            "id": "doc-057", "card_id": "card-root", "type": "file",
            "kind": "markdown", "title": "DD-058 · 交付依赖地图",
            "locator": "docs/design/DD-058.md", "fingerprint": "doc-v1",
            "document": {
                "canonical_locator": {
                    "url": "https://code.test/docs/blob/main/DD-058.md",
                    "state": "missing",
                },
                "occurrences": [{
                    "mr_id": "mr-docs", "state": "open",
                    "review_url": "https://code.test/docs/-/merge_requests/42/diffs#dd057",
                    "immutable_url": "https://code.test/docs/blob/abc/DD-058.md",
                }],
            },
        }],
    }
    return root, [root], resources


def answer(prompt):
    payload = json.loads(
        prompt.split("<delivery-map-input>\n", 1)[1]
        .split("\n</delivery-map-input>", 1)[0]
    )
    ids = {row["resource_id"] for row in payload["candidates"]}
    assert {"mr-core", "mr-desktop", "mr-docs", "issue-184", "doc-057"} <= ids
    return json.dumps({
        "summary": "核心模型先合入，桌面和文档随后可并行推进。",
        "deliveries": [{
            "id": "delivery::workspace", "title": "资源工作台",
            "summary": "跨三个仓库完成模型、桌面和文档。",
            "mr_ids": ["mr-core", "mr-desktop", "mr-docs"],
            "dependency_coverage": "confirmed",
            "dependency_edges": [{
                "dependent": "mr-desktop", "prerequisite": "mr-core",
                "reason": "桌面读取 core 的 Snapshot。",
                "evidence_resource_ids": ["doc-057"],
            }, {
                "dependent": "mr-docs", "prerequisite": "mr-core",
                "reason": "文档描述合入后的模型。",
                "evidence_resource_ids": ["doc-057"],
            }],
            "attachments": [{
                "resource_id": "issue-184", "role": "requirement",
                "scope": {"kind": "delivery"}, "note": "统一验收边界。",
            }, {
                "resource_id": "doc-057", "role": "design_basis",
                "scope": {"kind": "mrs", "mr_ids": ["mr-core", "mr-desktop", "mr-docs"]},
                "note": "三份 MR 共享同一设计文档。",
            }],
        }],
        "unplaced_mr_ids": [],
    }, ensure_ascii=False)


def test_mislabeled_ci_run_survives_as_validation_without_entering_mr_order(tmp_path):
    url = "https://code.example.com/g/r/ci/jobs?pipelineId=56310&pipelineRunId=72775361"
    prior = {"artifacts": [{
        "type": "mr", "title": "JDK25 CI 结果", "ref_id": "56310/72775361",
        "url": url, "status": "unknown", "provenance": ["delivery_declaration"],
    }, {
        "type": "other", "title": "Router 验证结果", "url": url,
    }, {
        "type": "mr", "title": "JDK25 CI 修复", "ref_id": "28908439",
        "url": "https://code.example.com/g/r/codereview/28908439",
        "provenance": ["delivery_declaration"],
    }]}
    artifacts = _assemble.merge_artifacts(prior, [], "", set())
    assert len(artifacts) == 2
    root = {"id": "root", "name": "JDK25 验证", "artifacts": artifacts}
    resources = _reader.Registry(tmp_path / "cache").collect(root, str(tmp_path))["resources"]
    by_type = {row["resource_type"]: row for row in resources}
    ci_id, mr_id = by_type["ci"]["id"], by_type["mr"]["id"]
    candidates = delivery_map.build_candidates(root, [root], {"root": resources})
    snapshot = delivery_map.validate_snapshot(json.dumps({
        "summary": "MR 实现修复，CI 验证结果。",
        "deliveries": [{
            "title": "JDK25", "summary": "兼容性验证", "mr_ids": [ci_id, mr_id],
            "attachments": [{"resource_id": ci_id, "role": "validation",
                             "scope": {"kind": "mrs", "mr_ids": [mr_id]}}],
        }],
        "unplaced_mr_ids": [ci_id],
    }), root, [root], candidates, "revision")
    projected = delivery_map.project(snapshot, root, [root], candidates, "ready")
    assert [row["id"] for row in projected["deliveries"][0]["mrs"]] == [mr_id]
    assert projected["unplaced_mrs"] == []
    ci = next(row for row in projected["resources"] if row["id"] == ci_id)
    assert ci["type"] == "CI"
    assert ci["url"] == url
    assert projected["deliveries"][0]["mrs"][0]["resource_ids"] == [ci_id]


def test_summary_edges_directly_drive_the_validated_merge_order():
    root, cards, resources = family()
    candidates = delivery_map.build_candidates(root, cards, resources)
    revision = delivery_map.candidate_revision(root, cards, candidates)
    snapshot = delivery_map.validate_snapshot(
        answer("<delivery-map-input>\n" + json.dumps({"candidates": [
            {"resource_id": row["resource_id"]} for row in candidates
        ]}) + "\n</delivery-map-input>"),
        root, cards, candidates, revision,
    )

    projected = delivery_map.project(
        snapshot, root, cards, candidates, "ready",
    )
    delivery = projected["deliveries"][0]
    assert [edge["state"] for edge in delivery["edges"]] == ["confirmed", "confirmed"]
    assert [edge["authority"] for edge in delivery["edges"]] == ["summary", "summary"]
    assert delivery["waves"] == [["mr-core"], ["mr-desktop", "mr-docs"]]
    assert delivery["coverage"] == "confirmed"
    assert delivery["mrs"][1]["waiting_for"] == []
    assert delivery["mrs"][1]["own_gate_ready"] is False


def test_summary_selects_a_bounded_doc_only_rail_without_mr_inventory():
    root = {"id": "root", "name": "长期设计会话", "generation": 1}
    resources = {"root": [{
        "id": f"doc-{index}", "card_id": "root", "type": "file",
        "kind": "markdown", "title": f"历史资料 {index}",
        "locator": f"docs/history-{index}.md", "fingerprint": f"v{index}",
    } for index in range(30)]}
    candidates = delivery_map.build_candidates(root, [root], resources)
    revision = delivery_map.candidate_revision(root, [root], candidates)
    snapshot = delivery_map.validate_snapshot(json.dumps({
        "summary": "只保留当前仍有用的设计依据。",
        "deliveries": [],
        "standalone_resource_ids": ["doc-3", "doc-17"],
        "unplaced_mr_ids": [],
    }), root, [root], candidates, revision)

    projected = delivery_map.project(
        snapshot, root, [root], candidates, "ready")

    assert [row["id"] for row in projected["resources"]] == ["doc-3", "doc-17"]
    assert projected["standalone_resource_ids"] == ["doc-3", "doc-17"]


def test_legacy_snapshot_cannot_hide_new_hard_mr_while_map_rebuilds():
    root = {"id": "root", "name": "HSFOPS 服务下线提醒", "generation": 1}
    resource = {
        "id": "mr-risk", "card_id": "root", "type": "url",
        "resource_type": "mr", "ref_id": "29124066",
        "title": "HSF 下线风险评审 MR", "repo_name": "hsfops-react-ui",
        "url": "https://code.test/hsfops-react-ui/codereview/29124066",
        "provenance": ["delivery_declaration"],
    }
    candidates = delivery_map.build_candidates(root, [root], {"root": [resource]})
    revision = delivery_map.candidate_revision(root, [root], candidates)
    legacy_snapshot = delivery_map.fallback_snapshot(
        root, [root], candidates, revision)
    legacy_snapshot["unplaced_mr_ids"] = []

    projected = delivery_map.project(
        legacy_snapshot, root, [root], candidates, "stale")

    assert [row["id"] for row in projected["unplaced_mrs"]] == ["mr-risk"]
    assert [row["id"] for row in projected["resources"]] == ["mr-risk"]


def test_summary_cycle_is_rejected_before_replacing_last_good():
    root, cards, resources = family()
    candidates = delivery_map.build_candidates(root, cards, resources)
    with pytest.raises(ValueError, match="dependency cycle"):
        delivery_map.validate_snapshot(json.dumps({
            "summary": "错误循环",
            "deliveries": [{
                "id": "cycle", "title": "cycle", "summary": "cycle",
                "mr_ids": ["mr-core", "mr-desktop"],
                "dependency_coverage": "confirmed",
                "dependency_edges": [
                    {"dependent": "mr-core", "prerequisite": "mr-desktop"},
                    {"dependent": "mr-desktop", "prerequisite": "mr-core"},
                ],
                "attachments": [],
            }],
            "standalone_resource_ids": [], "unplaced_mr_ids": ["mr-docs"],
        }), root, cards, candidates,
            delivery_map.candidate_revision(root, cards, candidates))


def test_one_document_is_shared_without_inventing_review_occurrences():
    root, cards, resources = family()
    candidates = delivery_map.build_candidates(root, cards, resources)
    snapshot = delivery_map.validate_snapshot(
        answer("<delivery-map-input>\n" + json.dumps({"candidates": [
            {"resource_id": row["resource_id"]} for row in candidates
        ]}) + "\n</delivery-map-input>"),
        root, cards, candidates,
        delivery_map.candidate_revision(root, cards, candidates),
    )
    view = delivery_map.project(snapshot, root, cards, candidates, "ready")

    assert [row["id"] for row in view["resources"]].count("doc-057") == 1
    attachment = next(
        row for row in view["deliveries"][0]["attachments"]
        if row["resource_id"] == "doc-057"
    )
    assert attachment["scope"]["mr_ids"] == ["mr-core", "mr-desktop", "mr-docs"]
    assert all(
        "doc-057" in mr["resource_ids"]
        for mr in view["deliveries"][0]["mrs"]
    )
    document = next(row for row in view["resources"] if row["id"] == "doc-057")
    assert document["document"]["occurrences"] == [{
        "mr_id": "mr-docs", "state": "open",
        "review_url": "https://code.test/docs/-/merge_requests/42/diffs#dd057",
        "immutable_url": "https://code.test/docs/blob/abc/DD-058.md",
    }]
    assert delivery_map.resolve_open_target(
        document, mr_context="mr-desktop") == {
            "state": "ready", "kind": "review",
            "url": "https://code.test/docs/-/merge_requests/42/diffs#dd057",
        }


def test_same_repository_document_has_one_stable_identity_across_cards():
    root = {"id": "root", "name": "root", "generation": 1}
    child = {"id": "child", "name": "child", "parent_id": "root"}
    base = {
        "type": "file", "kind": "markdown", "title": "共享设计",
        "repository_id": "repo-opaque", "logical_path": "docs/design/shared.md",
        "locator": "docs/design/shared.md", "fingerprint": "same-content",
        "provenance": ["opened_or_mentioned"],
    }
    candidates = delivery_map.build_candidates(root, [root, child], {
        "root": [{**base, "id": "reader-root", "card_id": "root"}],
        "child": [{**base, "id": "reader-child", "card_id": "child"}],
    })

    assert len(candidates) == 1
    document = candidates[0]
    assert document["resource_id"].startswith("doc::")
    assert set(document["alias_ids"]) == {"reader-root", "reader-child"}
    assert document["evidence_card_ids"] == ["root", "child"]

    projected = delivery_map._resource_row(document)
    assert projected["open_target"] == {
        "state": "ready", "kind": "reader", "resource_id": "reader-root",
    }


def test_resource_projection_keeps_readable_and_full_repository_names():
    root, cards, resources = family()
    resources["card-root"][0]["summary"] = "稳定资源事实模型。"
    candidate = next(
        row for row in delivery_map.build_candidates(root, cards, resources)
        if row["resource_id"] == "mr-core"
    )

    projected = delivery_map._resource_row(candidate)

    assert projected["repo"] == "core"
    assert projected["repo_full"] == "stray/core"
    assert projected["summary"] == "稳定资源事实模型。"


def test_gate_projection_only_uses_typed_provider_facts():
    root, cards, resources = family()
    resources["card-root"][2]["status"] = "approved and CI passed"
    candidates = delivery_map.build_candidates(root, cards, resources)
    snapshot = delivery_map.fallback_snapshot(
        root, cards, candidates,
        delivery_map.candidate_revision(root, cards, candidates),
    )
    # Put the MR into a deterministic test delivery without asking AI.
    snapshot["deliveries"] = [{
        "id": "delivery::one", "title": "one", "summary": "one",
        "mr_ids": ["mr-docs"], "dependency_coverage": "partial",
        "dependency_edges": [], "attachments": [],
    }]
    snapshot["unplaced_mr_ids"] = ["mr-core", "mr-desktop"]
    view = delivery_map.project(snapshot, root, cards, candidates, "deterministic")
    gates = view["deliveries"][0]["mrs"][0]["gates"]
    assert {key: value["state"] for key, value in gates.items()} == {
        "ci": "unknown", "review": "unknown", "comments": "unknown",
    }


def test_confirmed_cycle_is_rejected():
    with pytest.raises(ValueError, match="dependency cycle"):
        delivery_map.topological_waves(
            ["a", "b"], [{"dependent": "a", "prerequisite": "b"},
                         {"dependent": "b", "prerequisite": "a"}],
        )


def test_document_target_tracks_review_then_canonical_without_identity_change():
    resource = family()[2]["card-root"][-1]
    review = delivery_map.resolve_open_target(resource, mr_context="mr-docs")
    assert review == {
        "state": "ready", "kind": "review",
        "url": "https://code.test/docs/-/merge_requests/42/diffs#dd057",
    }

    resource["document"]["canonical_locator"]["state"] = "available"
    resource["document"]["occurrences"][0]["state"] = "merged"
    canonical = delivery_map.resolve_open_target(resource)
    assert canonical == {
        "state": "ready", "kind": "canonical",
        "url": "https://code.test/docs/blob/main/DD-058.md",
    }
    assert resource["id"] == "doc-057"


def test_service_keeps_last_good_structure_while_provider_state_changes(tmp_path):
    root, cards, resources = family()
    service = delivery_map.DeliveryMapService(
        tmp_path, runner=lambda _root, prompt: (answer(prompt), 0),
    )
    assert service.refresh(root, cards, resources) is True
    assert service.wait_for_idle()
    first = service.assemble(root, cards, resources)
    assert first["map_state"] == "ready"
    order = [mr["id"] for mr in first["deliveries"][0]["mrs"]]

    resources["card-root"][1]["gates"]["ci"] = {
        "state": "passed", "summary": "3 / 3 通过",
    }
    refreshed = service.assemble(root, cards, resources)
    assert [mr["id"] for mr in refreshed["deliveries"][0]["mrs"]] == order
    assert refreshed["deliveries"][0]["mrs"][1]["gates"]["ci"]["state"] == "passed"
    service.close()


def test_failed_builder_keeps_truthful_fallback_and_backs_off(tmp_path):
    root, cards, resources = family()
    calls = []

    def runner(_root, _prompt):
        calls.append("called")
        return "provider unavailable", 1

    service = delivery_map.DeliveryMapService(tmp_path, runner=runner)
    assert service.refresh(root, cards, resources) is True
    assert service.wait_for_idle()

    fallback = service.assemble(root, cards, resources)
    assert fallback["map_state"] == "deterministic"
    assert fallback["map_error"] == "provider unavailable"
    assert fallback["unplaced_mrs"]
    assert service.refresh(root, cards, resources) is False
    assert calls == ["called"]
    service.close()


def test_empty_family_refresh_is_a_consumed_noop(tmp_path):
    root = {"id": "root", "name": "empty", "generation": 1}
    service = delivery_map.DeliveryMapService(
        tmp_path, runner=lambda _root, _prompt: ("{}", 0))

    assert service.refresh(root, [root], {"root": []}) is None
    service.close()


def test_background_refresh_indexes_only_open_provider_mrs(tmp_path):
    root, cards, resources = family()
    service = delivery_map.DeliveryMapService(
        tmp_path, runner=lambda _root, prompt: (answer(prompt), 0))

    assert service.refresh(root, cards, resources) is True
    assert service.wait_for_idle()
    assert delivery_map.current_provider_identities(
        tmp_path, active_root_ids={"card-root"}) == {
            "gl-mr:desktop:197", "gl-mr:docs:42",
        }
    assert delivery_map.current_provider_identities(
        tmp_path, active_root_ids={"other"}) == set()
    service.close()
