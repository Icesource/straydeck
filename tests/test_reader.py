from pathlib import Path
import subprocess
import sys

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


def test_curated_local_documents_are_bounded_and_prefer_opened_files(tmp_path):
    root = tmp_path / "workspace"; root.mkdir()
    for i in range(12):
        (root / f"file-{i}.md").write_text(str(i))
    reg = _reader.Registry(tmp_path / "cache")
    got = reg.collect({"id": "card::curated", "artifacts": []}, str(root), [{
        "cwd": str(root), "opened_files": ["file-0.md"],
        "edited_files": [f"file-{i}.md" for i in range(1, 12)],
    }])
    files = [r for r in got["resources"] if r["type"] == "file"]
    assert len(files) == _reader.MAX_CURATED_FILES
    assert files[0]["title"] == "file-0.md"


def test_registry_rejects_unissued_path_and_persists_state(tmp_path):
    reg = _reader.Registry(tmp_path / "cache")
    assert reg.content("../../etc/passwd", "card::1") is None
    saved = reg.save_state("card::1", {"open": ["a"], "active": "a", "mode": "split", "ratio": .5,
                                        "ignored": "x"})
    assert saved["open"] == ["a"]
    assert "ignored" not in reg.load_state("card::1")
