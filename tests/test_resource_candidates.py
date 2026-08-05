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
