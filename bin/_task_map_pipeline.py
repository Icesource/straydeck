"""DD-053 family-level trigger coordinator for Task Map rebuilding.

Session summarization emits only a small signal.  This module durably coalesces
those signals and owns the single 45-minute quiet fallback; it never collects
resources or calls an Agent itself.  The serve adapter performs those effects
only after ``due`` returns a decision.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path


STATE_VERSION = 1
QUIET_FALLBACK_SECONDS = 45 * 60
SIGNAL_PRIORITY = {"none": 0, "refresh": 1, "new_epoch": 2}


def _stamp(card: dict) -> str:
    return str(
        card.get("resource_map_signal_at")
        or card.get("last_activity_at")
        or card.get("updated_at")
        or ""
    )


def family_for_card(states: list[dict], card_id: str) -> tuple[dict, list[dict]] | None:
    """Resolve one stable root and all descendants without Session/DOM identity."""
    state_by_id = {str(row.get("id") or ""): row for row in states}
    selected = state_by_id.get(str(card_id or ""))
    if not selected:
        return None
    root = selected
    seen = set()
    while root.get("parent_id") and str(root.get("id")) not in seen:
        seen.add(str(root.get("id")))
        parent = state_by_id.get(str(root.get("parent_id") or ""))
        if not parent:
            break
        root = parent
    family = [root]
    family_ids = {str(root.get("id") or "")}
    changed = True
    ordered = sorted(states, key=lambda item: (
        str(item.get("created_at") or ""), str(item.get("id") or "")))
    while changed:
        changed = False
        for row in ordered:
            row_id = str(row.get("id") or "")
            if row_id in family_ids:
                continue
            if str(row.get("parent_id") or "") in family_ids:
                family.append(row)
                family_ids.add(row_id)
                changed = True
    return root, family


class Coordinator:
    def __init__(self, cache_dir: str | Path, *, clock=time.time,
                 quiet_seconds: float = QUIET_FALLBACK_SECONDS):
        self.path = Path(cache_dir) / "task-map-pipeline.json"
        self.clock = clock
        self.quiet_seconds = quiet_seconds
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            value = json.loads(self.path.read_text())
            if value.get("version") == STATE_VERSION and isinstance(
                    value.get("families"), dict):
                return value
        except Exception:
            pass
        return {"version": STATE_VERSION, "families": {}}

    def _save(self, value: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2))
        os.replace(tmp, self.path)

    def observe(self, root_id: str, cards: list[dict], *, now: float | None = None) -> dict:
        now = self.clock() if now is None else now
        with self._lock:
            state = self._load()
            changed = root_id not in state["families"]
            family = state["families"].setdefault(root_id, {
                "card_stamps": {}, "dirty": False, "dirty_since": None,
                "last_activity_at": now, "signal": "none", "reason": "",
            })
            for card in cards:
                card_id = str(card.get("id") or "")
                stamp = _stamp(card)
                if not card_id or not stamp or family["card_stamps"].get(card_id) == stamp:
                    continue
                changed = True
                family["card_stamps"][card_id] = stamp
                family["dirty"] = True
                if family.get("dirty_since") is None:
                    family["dirty_since"] = now
                family["last_activity_at"] = now
                signal = str(card.get("resource_map_signal") or "none")
                if signal not in SIGNAL_PRIORITY:
                    signal = "none"
                if SIGNAL_PRIORITY[signal] >= SIGNAL_PRIORITY.get(family.get("signal"), 0):
                    family["signal"] = signal
                    family["reason"] = str(card.get("resource_map_reason") or "")[:100]
            if changed:
                self._save(state)
            return dict(family)

    def due(self, root_id: str, *, now: float | None = None) -> dict | None:
        now = self.clock() if now is None else now
        with self._lock:
            family = self._load()["families"].get(root_id)
            if not family or not family.get("dirty"):
                return None
            signal = str(family.get("signal") or "none")
            last_activity = family.get("last_activity_at")
            quiet = now - float(now if last_activity is None else last_activity)
            if signal == "none" and quiet < self.quiet_seconds:
                return None
            return {
                "root_card_id": root_id,
                "signal": signal if signal in {"refresh", "new_epoch"} else "refresh",
                "reason": family.get("reason") or (
                    f"任务家族静默 {int(self.quiet_seconds // 60)} 分钟后兜底整理"
                ),
                "fallback": signal == "none",
            }

    def force(self, root_id: str, *, reason: str = "用户请求重新整理",
              now: float | None = None) -> None:
        now = self.clock() if now is None else now
        with self._lock:
            state = self._load()
            family = state["families"].setdefault(root_id, {
                "card_stamps": {}, "dirty": False, "dirty_since": None,
                "last_activity_at": now, "signal": "none", "reason": "",
            })
            family.update({
                "dirty": True,
                "dirty_since": now if family.get("dirty_since") is None
                else family.get("dirty_since"),
                "last_activity_at": now, "signal": "refresh", "reason": reason[:100],
            })
            self._save(state)

    def mark_dispatched(self, root_id: str, *, now: float | None = None) -> None:
        now = self.clock() if now is None else now
        with self._lock:
            state = self._load()
            family = state["families"].get(root_id)
            if family:
                family.update({
                    "dirty": False, "dirty_since": None, "signal": "none",
                    "reason": "", "last_dispatched_at": now,
                })
                self._save(state)

    def forget_inactive(self, active_root_ids: set[str]) -> None:
        """Inactive cards keep no recurring timer state or token liability."""
        with self._lock:
            state = self._load()
            families = {
                root_id: family for root_id, family in state["families"].items()
                if root_id in active_root_ids
            }
            if families != state["families"]:
                state["families"] = families
                self._save(state)
