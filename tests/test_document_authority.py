from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
AUTHORITY = DOCS / "design" / "DD-059-card-and-agent-lifecycle.md"
RETIRED_LIFECYCLE_DDS = (
    "013", "014", "015", "016", "018", "019", "020", "027", "028",
    "030", "033", "036", "038", "046", "048",
)
RETIRED_REFERENCE = re.compile(
    r"DD-(?:" + "|".join(RETIRED_LIFECYCLE_DDS) + r")(?!\d)"
)


def test_retired_lifecycle_specs_are_named_only_by_the_authority():
    """Deleted state models must not regain normative references elsewhere."""
    offenders: list[str] = []
    for path in sorted(DOCS.rglob("*.md")):
        if path == AUTHORITY:
            continue
        for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            if RETIRED_REFERENCE.search(line):
                offenders.append(f"{path.relative_to(ROOT)}:{number}: {line}")
    assert offenders == []


def test_tracked_entry_points_name_the_single_lifecycle_authority():
    for relative in (
        "AGENTS.md", "docs/ARCHITECTURE.md", "docs/design/README.md",
        "bin/control-plane.py",
    ):
        text = (ROOT / relative).read_text()
        assert "DD-059" in text, relative
        assert "DD-048 control plane" not in text, relative
