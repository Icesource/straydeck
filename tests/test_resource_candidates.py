import sys
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
from _resource_candidates import (  # noqa: E402
    MAX_SOFT_CANDIDATES,
    build_candidates,
    candidate_revision,
    evidence_strength,
)


def test_local_document_and_remote_review_url_share_one_identity():
    root = {"id": "root", "name": "delivery", "generation": 1}
    resources = {"root": [{
        "id": "local", "card_id": "root", "type": "file",
        "kind": "markdown", "title": "Mixed-SAR 兼容设计",
        "locator": "docs/design.md", "fingerprint": "local-v1",
    }, {
        "id": "remote", "card_id": "root", "type": "url",
        "resource_type": "doc", "title": "Mixed-SAR 兼容设计",
        "url": "https://code.test/review/42/files/design.md",
        "status": "current", "fingerprint": "remote-v1",
    }]}

    candidates = build_candidates(root, [root], resources)

    assert len(candidates) == 1
    assert candidates[0]["resource_id"] == "local"
    assert candidates[0]["alias_ids"] == ["local", "remote"]
    assert candidates[0]["fact"]["url"] == resources["root"][1]["url"]
    assert candidates[0]["fact"]["status"] == "current"


def test_hard_facts_survive_soft_budget_but_unrelated_mr_is_not_hard():
    root = {"id": "root", "name": "delivery", "cwd": "/work/root"}
    child = {"id": "child", "name": "child", "worktree": "/work/child"}
    resources = {"root": [{
        "id": f"soft-{index}", "card_id": "root", "type": "url",
        "resource_type": "link", "title": f"研究链接 {index}",
        "url": f"https://example.test/research/{index}",
    } for index in range(MAX_SOFT_CANDIDATES + 20)], "child": [{
        "id": "mentioned-mr", "card_id": "child", "type": "url",
        "resource_type": "mr", "ref_id": "193", "repo_name": "unrelated",
        "url": "https://code.test/unrelated/mr/193",
    }]}
    resources["root"].append({
        "id": "workspace-change", "card_id": "root", "type": "diff",
        "title": "workspace change", "fingerprint": "change-1",
    })

    candidates = build_candidates(root, [root, child], resources)
    by_id = {row["resource_id"]: row for row in candidates}

    assert by_id["workspace-change"]["hard_inclusion"] is True
    assert evidence_strength(resources["child"][0], child, root["id"]) == "weak"
    assert len([row for row in candidates if not row["hard_inclusion"]]) \
        == MAX_SOFT_CANDIDATES


def test_layer1_delivery_declaration_keeps_cross_repo_mr_hard():
    root = {"id": "root", "name": "HSFOPS 服务下线提醒", "cwd": "/work/hsf-workspace"}
    resource = {
        "id": "mr-risk", "card_id": "root", "type": "url",
        "resource_type": "mr", "ref_id": "29124066",
        "repo_name": "middleware-container/hsfops-react-ui",
        "url": "https://code.test/hsfops-react-ui/codereview/29124066",
        "provenance": ["delivery_declaration", "transcript"],
    }

    candidate = build_candidates(root, [root], {"root": [resource]})[0]

    assert candidate["evidence_strength"] == "hard"
    assert candidate["hard_inclusion"] is True


def test_recent_resource_map_signal_backfills_legacy_cross_repo_mr():
    root = {
        "id": "root", "name": "HSFOPS 服务下线提醒",
        "cwd": "/work/hsf-workspace", "resource_map_signal": "refresh",
        "resource_map_signal_at": "2026-08-10T02:28:33Z",
    }
    resource = {
        "id": "mr-risk", "card_id": "root", "type": "url",
        "resource_type": "mr", "ref_id": "29124066",
        "repo_name": "middleware-container/hsfops-react-ui",
        "url": "https://code.test/hsfops-react-ui/codereview/29124066",
        "last_mentioned_at": "2026-08-10T02:28:30.000Z",
        "provenance": ["transcript"],
    }

    candidate = build_candidates(root, [root], {"root": [resource]})[0]

    assert candidate["evidence_strength"] == "hard"
    assert candidate["hard_inclusion"] is True
    assert candidate["provenance"] == ["transcript", "delivery_signal"]


def test_old_transcript_mr_stays_weak_after_unrelated_resource_refresh():
    root = {
        "id": "root", "cwd": "/work/root", "resource_map_signal": "refresh",
        "resource_map_signal_at": "2026-08-10T02:28:33Z",
    }
    resource = {
        "id": "old-mr", "card_id": "root", "type": "url",
        "resource_type": "mr", "repo_name": "unrelated",
        "url": "https://code.test/unrelated/codereview/1",
        "last_mentioned_at": "2026-08-09T02:28:33Z",
        "provenance": ["transcript"],
    }

    candidate = build_candidates(root, [root], {"root": [resource]})[0]

    assert candidate["evidence_strength"] == "weak"
    assert candidate["hard_inclusion"] is False
    assert candidate["provenance"] == ["transcript"]


def test_delivery_evidence_upgrade_changes_candidate_revision():
    root = {"id": "root", "name": "delivery", "generation": 1, "cwd": "/work/root"}
    resource = {
        "id": "mr", "card_id": "root", "type": "url",
        "resource_type": "mr", "repo_name": "cross-repo",
        "url": "https://code.test/cross-repo/codereview/42",
        "last_mentioned_at": "2026-08-10T02:28:30Z",
        "provenance": ["transcript"],
    }
    weak = build_candidates(root, [root], {"root": [resource]})
    weak_revision = candidate_revision(root, [root], weak)

    root.update({
        "resource_map_signal": "refresh",
        "resource_map_signal_at": "2026-08-10T02:28:33Z",
    })
    hard = build_candidates(root, [root], {"root": [resource]})

    assert weak[0]["evidence_strength"] == "weak"
    assert hard[0]["evidence_strength"] == "hard"
    assert candidate_revision(root, [root], hard) != weak_revision


def test_provider_status_and_next_step_do_not_change_structural_revision():
    root = {
        "id": "root", "name": "delivery", "generation": 2,
        "progress": "实现资源模型", "next_step": "等待 CI",
    }
    resource = {
        "id": "mr", "card_id": "root", "type": "url",
        "resource_type": "mr", "ref_id": "42", "repo_name": "root",
        "url": "https://code.test/root/mr/42", "title": "资源模型",
        "status": "open", "provenance": ["provider_relation"],
        "gates": {"ci": {"state": "running"}},
    }
    candidates = build_candidates(root, [root], {"root": [resource]})
    before = candidate_revision(root, [root], candidates)

    root["next_step"] = "处理评审意见"
    resource["status"] = "approved"
    resource["gates"] = {"ci": {"state": "passed"}}
    candidates = build_candidates(root, [root], {"root": [resource]})

    assert candidate_revision(root, [root], candidates) == before
