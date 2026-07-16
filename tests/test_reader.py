from pathlib import Path
import subprocess
import sys

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
import _reader


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def test_collect_nested_repos_and_resolve_relative_files(tmp_path):
    root = tmp_path / "workspace"; root.mkdir()
    git(root, "init"); git(root, "config", "user.email", "x@y"); git(root, "config", "user.name", "x")
    (root / "README.md").write_text("base\n"); git(root, "add", "."); git(root, "commit", "-m", "init")
    child = root / "middleware" / "docs"; child.mkdir(parents=True)
    git(child, "init"); git(child, "config", "user.email", "x@y"); git(child, "config", "user.name", "x")
    (child / "guide.md").write_text("one\n"); git(child, "add", "."); git(child, "commit", "-m", "init")
    (child / "guide.md").write_text("two\n")
    (root / "prototype.html").write_text("<button>ok</button>")
    reg = _reader.Registry(tmp_path / "cache")
    got = reg.collect({"id": "card::1", "artifacts": []}, str(root), [
        {"cwd": str(root), "edited_files": ["prototype.html"]}])
    titles = {r["title"] for r in got["resources"]}
    assert "prototype.html" in titles
    assert "guide.md" in titles
    assert "docs 工作区变更" in titles


def test_registry_rejects_unissued_path_and_persists_state(tmp_path):
    reg = _reader.Registry(tmp_path / "cache")
    assert reg.content("../../etc/passwd", "card::1") is None
    saved = reg.save_state("card::1", {"open": ["a"], "active": "a", "mode": "split", "ratio": .5,
                                        "ignored": "x"})
    assert saved["open"] == ["a"]
    assert "ignored" not in reg.load_state("card::1")
