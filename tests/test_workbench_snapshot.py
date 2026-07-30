"""Transport projection contracts for the cockpit's periodic snapshot."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
os.environ.setdefault("STRAY_NO_BG", "1")
sys.path.insert(0, str(REPO / "bin"))
_spec = importlib.util.spec_from_file_location(
    "serve_workbench_snapshot", REPO / "bin" / "serve.py",
)
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


def test_workbench_projection_replaces_task_detail_with_counts():
    archived_init = {
        "id": "card::archived",
        "tasks": [{"status": "done"}, {"status": "pending"}],
    }
    data = {
        "mindmap": {
            "workspaces": [{
                "initiatives": [{
                    "id": "card::active",
                    "tasks": [
                        {"status": "pending"},
                        {"done": True},
                        {"status": "running"},
                    ],
                }],
            }],
        },
        "archived": [{"init": archived_init}],
    }

    serve._compact_workbench_tasks(data)

    active = data["mindmap"]["workspaces"][0]["initiatives"][0]
    assert "tasks" not in active
    assert active["tasks_total"] == 3
    assert active["tasks_pending"] == 1

    archived = data["archived"][0]["init"]
    assert "tasks" not in archived
    assert archived["tasks_total"] == 2
    assert archived["tasks_pending"] == 1
    # Archive records are cached and shared; a transport projection must not
    # mutate the cached source object.
    assert archived_init["tasks"] == [
        {"status": "done"}, {"status": "pending"},
    ]

    # Projection helpers may be composed by a future cached response path.
    # Reapplying one must not erase the already-computed counts.
    serve._compact_workbench_tasks(data)
    active = data["mindmap"]["workspaces"][0]["initiatives"][0]
    assert active["tasks_total"] == 3
    assert active["tasks_pending"] == 1
