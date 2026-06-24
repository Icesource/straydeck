"""资源上下文注入(用户 2026-06-24):卡内 agent 看不到右侧面板的外部资源/状态。
resource-context.py 在 UserPromptSubmit 注入一份紧凑资源态,节奏 = 每 3 轮重注 +
状态变化时重注。这里覆盖纯 digest() 的节奏 / 变化检测 / 去重 / 跳过逻辑。
"""
import importlib.util
import os
import sys
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "bin" / "resource-context.py"


def _load():
    spec = importlib.util.spec_from_file_location("resource_context", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


RC = _load()
EFF = lambda a: a.get("status") or ""          # status as-is for tests


def art(t, ref, status="pending", title="", identity=None):
    a = {"type": t, "ref_id": ref, "status": status, "title": title}
    if identity:
        a["identity"] = identity
    return a


class TestDigest(unittest.TestCase):
    def test_first_turn_injects_full_list(self):
        arts = [art("cr", "34619972", "merged", "FQCN 迁移"), art("mr", "27800001", "pending")]
        block, st = RC.digest(arts, {}, EFF, {})
        self.assertIn("本卡外部资源", block)
        self.assertIn("CR 34619972 已合并", block)
        self.assertIn("MR 27800001 待评审", block)
        self.assertEqual(st["turns"], 0)                 # reset after inject

    def test_silent_until_third_turn(self):
        arts = [art("cr", "1", "pending")]
        _, s1 = RC.digest(arts, {}, EFF, {})             # turn1 → inject, turns=0
        b2, s2 = RC.digest(arts, {}, EFF, s1)            # turn2 → silent
        b3, s3 = RC.digest(arts, {}, EFF, s2)            # turn3 → silent
        b4, s4 = RC.digest(arts, {}, EFF, s3)            # turn4 (3 since) → inject
        self.assertEqual(b2, "")
        self.assertEqual(b3, "")
        self.assertNotEqual(b4, "")

    def test_status_change_forces_reinject(self):
        a = [art("cr", "1", "pending")]
        _, s1 = RC.digest(a, {}, EFF, {})                # inject
        b2, s2 = RC.digest(a, {}, EFF, s1)               # silent (no change, turn2)
        self.assertEqual(b2, "")
        a2 = [art("cr", "1", "merged")]                  # status moved
        b3, _ = RC.digest(a2, {}, EFF, s2)               # → re-inject immediately
        self.assertIn("CR 1 已合并", b3)

    def test_dedup_same_ref_prefers_settled(self):
        arts = [art("mr", "27400860", "pending", identity="mr:27400860"),
                art("mr", "27400860", "merged", identity="codereview:27400860")]
        block, _ = RC.digest(arts, {}, EFF, {})
        self.assertEqual(block.count("27400860"), 1)     # one line, not two
        self.assertIn("27400860 已合并", block)           # settled status wins

    def test_deployment_pending_reads_as_deploying(self):
        block, _ = RC.digest([art("deployment", "555", "pending")], {}, EFF, {})
        self.assertIn("DP 555 发布中", block)             # NOT 待评审

    def test_code_locations_skipped(self):
        arts = [art("branch", "feat/x", "active"), art("worktree", "/w", "active")]
        block, st = RC.digest(arts, {}, EFF, {})
        self.assertEqual(block, "")                      # nothing external → silent
        self.assertEqual(st["snap"], {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
