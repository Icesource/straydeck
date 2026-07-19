import json
import sys
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))

import _reader
import _resource_enrichment as enrichment


def collect_doc(tmp_path, text="# Card Runtime\n\n统一卡片和会话。\n"):
    root = tmp_path / "workspace"; root.mkdir(exist_ok=True)
    doc = root / "DD-048.md"; doc.write_text(text)
    registry = _reader.Registry(tmp_path / "reader-cache")
    resources = registry.collect({"id": "card-1", "artifacts": []}, str(root), [{
        "cwd": str(root), "opened_files": [str(doc)],
    }])["resources"]
    return registry, resources, doc


def answer_for_prompt(prompt):
    marker = prompt.split("<card-resources>\n", 1)[1].split("\n</card-resources>", 1)[0]
    payload = json.loads(marker)
    return json.dumps({"resources": [{
        "identity": row["identity"],
        "display_title": "卡片运行时状态模型",
        "summary": "统一卡片、会话、终端和工作面的生命周期。",
        "category": "design", "importance": "primary", "confidence": 0.96,
    } for row in payload["resources"]]}, ensure_ascii=False)


def test_enrichment_is_non_blocking_deduplicated_and_persisted(tmp_path):
    registry, resources, _doc = collect_doc(tmp_path)
    entered = threading.Event(); release = threading.Event(); calls = []

    def runner(card, prompt):
        calls.append(card["id"]); entered.set(); release.wait(3)
        return answer_for_prompt(prompt), 0

    worker = enrichment.ResourceEnricher(tmp_path / "cache", runner=runner)
    card = {"id": "card-1", "name": "stray 长期主卡", "agent": "codex"}
    first = worker.overlay_and_schedule(card, resources, registry)
    assert first[0]["title"] == "Card Runtime"
    assert first[0]["enrichment_state"] == "pending"
    assert entered.wait(1)
    for _ in range(20):
        worker.overlay_and_schedule(card, resources, registry)
    assert calls == ["card-1"]
    release.set(); assert worker.wait_for_idle()

    refreshed = registry.collect(card, str(tmp_path / "workspace"), [{
        "cwd": str(tmp_path / "workspace"), "opened_files": [str(tmp_path / "workspace" / "DD-048.md")],
    }])["resources"]
    refreshed = worker.overlay_and_schedule(card, refreshed, registry)
    assert refreshed[0]["title"] == "卡片运行时状态模型"
    assert refreshed[0]["summary"] == "统一卡片、会话、终端和工作面的生命周期。"
    assert refreshed[0]["category"] == "design"
    assert refreshed[0]["importance"] == "primary"
    assert refreshed[0]["enrichment_state"] == "ready"

    cold = enrichment.ResourceEnricher(tmp_path / "cache", enabled=False)
    refreshed = cold.overlay_and_schedule(card, refreshed, registry)
    assert refreshed[0]["title"] == "卡片运行时状态模型"
    cold.close(); worker.close()


def test_invalid_ai_facts_are_rejected_and_mechanical_resource_survives(tmp_path):
    registry, resources, _doc = collect_doc(tmp_path)

    def runner(_card, prompt):
        identity = json.loads(prompt.split("<card-resources>\n", 1)[1].split("\n</card-resources>", 1)[0])["resources"][0]["identity"]
        return json.dumps({"resources": [{
            "identity": identity, "display_title": "x" * 50, "summary": "虚构状态",
            "category": "made-up", "importance": "hidden", "confidence": 2,
            "status": "merged", "url": "https://invented.invalid",
        }]}), 0

    worker = enrichment.ResourceEnricher(tmp_path / "cache", runner=runner)
    card = {"id": "card-1", "name": "card", "agent": "claude"}
    worker.overlay_and_schedule(card, resources, registry)
    assert worker.wait_for_idle()
    again = registry.collect(card, str(tmp_path / "workspace"), [{
        "cwd": str(tmp_path / "workspace"), "opened_files": [str(tmp_path / "workspace" / "DD-048.md")],
    }])["resources"]
    again = worker.overlay_and_schedule(card, again, registry)
    assert again[0]["title"] == "Card Runtime"
    assert again[0]["enrichment_state"] == "error"
    assert "url" not in again[0]
    worker.close()


def test_contract_accepts_only_known_identities_and_enums():
    raw = json.dumps({"resources": [{
        "identity": "known", "display_title": "排查手册", "summary": "定位依赖污染。",
        "category": "guide", "importance": "supporting", "confidence": 0.8,
        "status": "merged",
    }, {
        "identity": "invented", "display_title": "假的", "summary": "假的。",
        "category": "guide", "importance": "primary", "confidence": 1,
    }]}, ensure_ascii=False)
    got = enrichment.validate_presentations(raw, {"known"})
    assert list(got) == ["known"]
    assert set(got["known"]) == {"display_title", "summary", "category", "importance", "confidence"}
