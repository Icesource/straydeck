from pathlib import Path
import subprocess
import sys
import threading
import time

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
import _reader


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def test_collect_curates_session_files_and_aggregates_each_repo_diff(tmp_path):
    root = tmp_path / "workspace"; root.mkdir()
    git(root, "init"); git(root, "config", "user.email", "x@y"); git(root, "config", "user.name", "x")
    (root / "README.md").write_text("base\n"); git(root, "add", "."); git(root, "commit", "-m", "init")
    child = root / "middleware" / "docs"; child.mkdir(parents=True)
    git(child, "init"); git(child, "config", "user.email", "x@y"); git(child, "config", "user.name", "x")
    (child / "guide.md").write_text("one\n"); git(child, "add", "."); git(child, "commit", "-m", "init")
    (child / "guide.md").write_text("two\n")
    (child / "noise.py").write_text("untracked\n")
    (root / "prototype.html").write_text("<button>ok</button>")
    (root / "unmentioned.md").write_text("do not mechanically list me\n")
    reg = _reader.Registry(tmp_path / "cache")
    got = reg.collect({"id": "card::1", "artifacts": []}, str(root), [
        {"cwd": str(root), "edited_files": ["prototype.html"]}])
    titles = {r["title"] for r in got["resources"]}
    assert "prototype.html" in titles
    assert "guide.md" not in titles
    assert "noise.py" not in titles
    assert "unmentioned.md" not in titles
    assert "docs 工作区变更" in titles
    diffs = [r for r in got["resources"] if r["type"] == "diff"]
    assert len(diffs) == 2
    assert all(r["status"] == "未提交" for r in diffs)
    assert all("??" not in r["status"] for r in got["resources"])


def test_edited_source_files_stay_in_diff_not_local_materials(tmp_path):
    root = tmp_path / "workspace"; root.mkdir()
    git(root, "init"); git(root, "config", "user.email", "x@y"); git(root, "config", "user.name", "x")
    (root / "README.md").write_text("base\n"); git(root, "add", "."); git(root, "commit", "-m", "init")
    for rel in ("bin/cockpit.html", "src/main.py", "tests/test_ui.js", "docs/design/prototype.html", "docs/guide.md"):
        p = root / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(rel)
    reg = _reader.Registry(tmp_path / "cache")
    got = reg.collect({"id": "card::quiet", "artifacts": []}, str(root), [{
        "cwd": str(root), "edited_files": ["bin/cockpit.html", "src/main.py", "tests/test_ui.js",
                                                   "docs/design/prototype.html", "docs/guide.md"]}])
    files = {r["subtitle"] for r in got["resources"] if r["type"] == "file"}
    assert files == {"docs/design/prototype.html", "docs/guide.md"}
    assert any(r["type"] == "diff" for r in got["resources"])


def test_diff_has_file_stats_and_feature_branch_has_commit_timeline(tmp_path):
    root = tmp_path / "workspace"; root.mkdir()
    git(root, "init", "-b", "main"); git(root, "config", "user.email", "x@y"); git(root, "config", "user.name", "x")
    (root / "base.txt").write_text("base\n"); git(root, "add", "."); git(root, "commit", "-m", "base")
    git(root, "switch", "-c", "feature/card")
    (root / "one.txt").write_text("one\ntwo\n"); git(root, "add", "."); git(root, "commit", "-m", "first card commit")
    (root / "two.txt").write_text("three\n"); git(root, "add", "."); git(root, "commit", "-m", "second card commit")
    (root / "one.txt").write_text("one\ntwo\nchanged\n")
    (root / "new.md").write_text("# New\n\nline\n")

    reg = _reader.Registry(tmp_path / "cache")
    got = reg.collect({"id": "card::git", "artifacts": []}, str(root))
    diff = next(r for r in got["resources"] if r["type"] == "diff")
    commits = next(r for r in got["resources"] if r["type"] == "commits")
    assert diff["file_count"] == 2
    assert diff["additions"] == 4 and diff["deletions"] == 0
    assert "+4 −0" in diff["subtitle"]
    diff_content = reg.content(diff["id"], "card::git")
    assert {f["path"] for f in diff_content["files"]} == {"one.txt", "new.md"}
    assert commits["status"] == "2 个"
    assert "2 commits ahead main" in commits["subtitle"]
    history = reg.content(commits["id"], "card::git")
    assert history["count"] == 2
    assert "second card commit" in history["text"]


def test_remote_review_keeps_semantic_title_repo_number_and_real_status(tmp_path):
    root = tmp_path / "workspace"; root.mkdir()
    reg = _reader.Registry(tmp_path / "cache")
    card = {"id": "card::mr", "artifacts": [{
        "type": "mr", "ref_id": "28591661", "title": "补齐资源工作面层级",
        "url": "https://code.example.test/group/repo/codereview/28591661",
        "res_ctx": {"repo": "group/repo"}, "status": "approved",
    }]}
    item = reg.collect(card, str(root))["resources"][0]
    assert item["title"] == "补齐资源工作面层级"
    assert item["subtitle"] == "group/repo · !28591661"
    assert item["status"] == "approved"
    assert item["resource_type"] == "mr"
    assert item["ref_id"] == "28591661"


def test_legacy_remote_resource_survives_missing_workspace(tmp_path):
    reg = _reader.Registry(tmp_path / "cache")
    card = {"id": "card::legacy", "artifacts": [{
        "type": "mr", "ref_id": "28591661", "title": "旧卡片评审",
        "url": "https://code.example.test/group/repo/codereview/28591661",
        "status": "pending",
    }]}
    got = reg.collect(card, str(tmp_path / "already-deleted-workspace"))["resources"]
    assert [(row["type"], row["title"], row["status"]) for row in got] == [
        ("url", "旧卡片评审", "pending"),
    ]


def test_changed_artifacts_invalidate_warm_collection_without_waiting(tmp_path, monkeypatch):
    monkeypatch.setattr(_reader.time, "monotonic", lambda: 100)
    reg = _reader.Registry(tmp_path / "cache")
    card = {"id": "card::delivery", "artifacts": []}
    root = str(tmp_path / "workspace")

    def review(ref):
        return {"type": "mr", "ref_id": ref, "title": "MR " + ref,
                "identity": "codereview:" + ref, "status": "pending",
                "url": "https://code.example.test/team/repo/codereview/" + ref}

    card["artifacts"] = [review("10000000")]
    first = reg.collect(card, root)
    assert reg.collect(card, root) is first
    card["artifacts"].extend(review(str(ref)) for ref in range(10000001, 10000005))
    current = reg.collect(card, root)
    assert len(current["resources"]) == 5
    assert reg.collect(card, root) is current
    card["artifacts"][0]["status"] = "merged"
    assert reg.collect(card, root)["resources"][0]["status"] == "merged"
    card["artifacts"] = []
    assert reg.collect(card, root)["resources"] == []


def test_overlapping_resource_polls_share_one_collection(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    reg = _reader.Registry(tmp_path / "cache")
    calls = 0
    calls_lock = threading.Lock()

    def slow_repos(_root):
        nonlocal calls
        with calls_lock:
            calls += 1
        time.sleep(0.05)
        return []

    monkeypatch.setattr(reg, "_repos", slow_repos)
    monkeypatch.setattr(_reader, "COLLECT_CACHE_SECONDS", 0.01)
    card = {"id": "card::overlap", "artifacts": []}
    results = []
    threads = [threading.Thread(target=lambda: results.append(reg.collect(card, str(root))))
               for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert calls == 1
    assert len(results) == 3
    # Even though the scan itself exceeded the tiny TTL, the cache lifetime
    # begins at completion, so an immediate next poll must still reuse it.
    reg.collect(card, str(root))
    assert calls == 1


def test_curated_local_documents_are_bounded_and_prefer_opened_files(tmp_path):
    root = tmp_path / "workspace"; root.mkdir()
    for i in range(52):
        (root / f"file-{i}.md").write_text(str(i))
    reg = _reader.Registry(tmp_path / "cache")
    got = reg.collect({"id": "card::curated", "artifacts": []}, str(root), [{
        "cwd": str(root), "opened_files": ["file-0.md"],
        "edited_files": [f"file-{i}.md" for i in range(1, 52)],
    }])
    files = [r for r in got["resources"] if r["type"] == "file"]
    assert len(files) == _reader.MAX_CURATED_FILES
    assert files[0]["title"] == "file-0.md"


def test_explicit_committed_document_in_linked_worktree_is_a_card_resource(tmp_path):
    root = tmp_path / "workspace"; root.mkdir()
    git(root, "init"); git(root, "config", "user.email", "x@y"); git(root, "config", "user.name", "x")
    (root / "README.md").write_text("base\n"); git(root, "add", "."); git(root, "commit", "-m", "init")
    linked = tmp_path / "workspace-design"
    git(root, "worktree", "add", "-b", "feature/design", str(linked))
    doc = linked / "docs" / "design" / "DD-048.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# Card lifecycle\n")
    git(linked, "add", "."); git(linked, "commit", "-m", "docs")

    reg = _reader.Registry(tmp_path / "cache")
    got = reg.collect({"id": "card::linked", "artifacts": []}, str(root), [{
        "cwd": str(linked), "opened_files": [str(doc)],
    }])

    files = [r for r in got["resources"] if r["type"] == "file"]
    assert [r["title"] for r in files] == ["Card lifecycle"]
    assert files[0]["raw_title"] == "DD-048.md"
    assert files[0]["subtitle"] == "workspace-design · docs/design/DD-048.md"
    assert len(files[0]["repository_id"]) == 20
    assert files[0]["logical_path"] == "docs/design/DD-048.md"
    content = reg.content(files[0]["id"], "card::linked")
    assert content and content["text"] == "# Card lifecycle\n"


def test_document_titles_and_fingerprints_are_immediate_and_paths_stay_private(tmp_path):
    root = tmp_path / "workspace"; root.mkdir()
    markdown = root / "opaque-name.md"; markdown.write_text("# 用户能看懂的设计标题\n\n内容\n")
    prototype = root / "demo.html"; prototype.write_text("<title>资源工作面原型</title><h1>fallback</h1>")
    reg = _reader.Registry(tmp_path / "cache")
    got = reg.collect({"id": "card::titles", "artifacts": []}, str(root), [{
        "cwd": str(root), "opened_files": [str(markdown), str(prototype)],
    }])
    files = {row["raw_title"]: row for row in got["resources"] if row["type"] == "file"}
    assert files["opaque-name.md"]["title"] == "用户能看懂的设计标题"
    assert files["demo.html"]["title"] == "资源工作面原型"
    assert len(files["opaque-name.md"]["fingerprint"]) == 24
    assert "identity" not in files["opaque-name.md"]
    assert str(root) not in str(files["opaque-name.md"])

def test_explicit_document_in_unrelated_repository_stays_outside_card_boundary(tmp_path):
    root = tmp_path / "workspace"; root.mkdir()
    git(root, "init")
    other = tmp_path / "unrelated"; other.mkdir()
    git(other, "init")
    doc = other / "foreign.md"; doc.write_text("not this card\n")

    reg = _reader.Registry(tmp_path / "cache")
    got = reg.collect({"id": "card::boundary", "artifacts": []}, str(root), [{
        "cwd": str(other), "opened_files": [str(doc)],
    }])
    assert not [r for r in got["resources"] if r["type"] == "file"]


def test_registry_rejects_unissued_path(tmp_path):
    reg = _reader.Registry(tmp_path / "cache")
    assert reg.content("../../etc/passwd", "card::1") is None


def test_registry_keeps_issued_resource_content_non_destructive(tmp_path):
    root = tmp_path / "workspace"; root.mkdir()
    doc = root / "guide.md"; doc.write_text("# Guide\n")
    reg = _reader.Registry(tmp_path / "cache")
    card = {"id": "card::hide", "artifacts": []}
    first = reg.collect(card, str(root), [{"cwd": str(root), "opened_files": [str(doc)]}])
    item = next(row for row in first["resources"] if row["type"] == "file")

    assert reg.content(item["id"], card["id"])["text"] == "# Guide\n"
    collected_again = reg.collect(
        card, str(root), [{"cwd": str(root), "opened_files": [str(doc)]}],
    )
    assert item["id"] in {row["id"] for row in collected_again["resources"]}
