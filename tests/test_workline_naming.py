import json
import sys
import threading
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

import _workline_naming


class WorklineNamingTest(unittest.TestCase):
    def test_collects_only_the_requested_families_and_children(self):
        mindmap = {"workspaces": [{
            "name": "hsf",
            "initiatives": [
                {"id": "idle", "name": "HSF 空闲连接",
                 "summary": "空闲连接能力增强"},
                {"id": "idle-child", "parent_id": "idle", "name": "CI 验证",
                 "progress": "修复 CI 入口"},
                {"id": "virtual", "name": "虚拟线程正式包规划",
                 "summary": "虚拟线程发包验证"},
                {"id": "unrelated", "name": "无关卡片"},
            ],
        }]}
        facts = _workline_naming.collect_family_facts(
            mindmap, "hsf", ["idle", "virtual"])
        self.assertEqual([item["family_id"] for item in facts],
                         ["idle", "virtual"])
        self.assertEqual(
            [card["name"] for card in facts[0]["cards"]],
            ["HSF 空闲连接", "CI 验证"],
        )
        self.assertNotIn("无关卡片", json.dumps(facts, ensure_ascii=False))

    def test_parses_one_short_json_title(self):
        self.assertEqual(
            _workline_naming.parse_title('{"title":"HSF 核心能力增强"}'),
            "HSF 核心能力增强",
        )
        with self.assertRaisesRegex(ValueError, "invalid"):
            _workline_naming.parse_title('{"title":"新工作线"}')

    def test_schedule_returns_immediately_and_calls_back(self):
        released = threading.Event()
        finished = threading.Event()
        received = {}

        def runner(prompt):
            released.wait(1)
            received["prompt"] = prompt
            return '{"title":"HSF 核心能力增强"}', 0

        def callback(task, title, error):
            received.update(task=task, title=title, error=error)
            finished.set()

        service = _workline_naming.WorklineNamingService(runner=runner)
        try:
            scheduled = service.schedule(
                token="name::1", project_key="hsf", group_id="goal::new",
                families=[{"family_id": "idle", "cards": []}],
                callback=callback,
            )
            self.assertTrue(scheduled)
            self.assertFalse(finished.is_set())
            released.set()
            self.assertTrue(finished.wait(2))
            self.assertEqual(received["title"], "HSF 核心能力增强")
            self.assertIsNone(received["error"])
            self.assertIn('"family_id":"idle"', received["prompt"])
        finally:
            service.close()


if __name__ == "__main__":
    unittest.main()
