#!/usr/bin/env python3
"""DD-044 切片1 · 桌面壳「数据契约」端到端测试。

桌面壳的菜单栏(Rust feed.rs + bands.rs)以 `/api/data` 的 DD-059 CardView
为唯一状态源；`/api/events` 只触发及时刷新。
这个测试启一个**完全隔离**的真 serve(随机端口 + 临时 cache/projects + 隔离
tmux socket + NO_BG,绝不碰生产 9876),seed 进 mock 卡 + live 记录,然后断言
这些端点返回的形状/语义正是 bands.rs 解析所依赖的——把 Rust 单测(纯聚合)和
真实 serve 行为对接起来。

跑:  python3 desktop/tests/test_desktop_feed.py
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DESKTOP = os.path.dirname(HERE)
REPO = os.path.dirname(DESKTOP)
SERVE = os.path.join(REPO, "bin", "serve.py")
SEED = os.path.join(DESKTOP, "dev", "seed_mock.py")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def get(url, timeout=5):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode())


class DesktopFeedContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = os.path.realpath(tempfile.mkdtemp(prefix="stray-desktop-test-"))
        cls.cache = os.path.join(cls.dir, "cache")
        cls.projects = os.path.join(cls.dir, "projects")
        os.makedirs(cls.cache)
        os.makedirs(cls.projects)
        # seed mock cards + live records into the isolated cache
        subprocess.check_call([sys.executable, SEED, cls.cache],
                              stdout=subprocess.DEVNULL)
        cls.port = free_port()
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("TMUX", "ZELLIJ", "STRAY_", "CLAUDE"))}
        env.update({
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": cls.dir,
            # pin serve to THIS worktree (else repo_root() walks shared .git to main)
            "STRAY_REPO_ROOT": REPO,
            "STRAY_CACHE_DIR": cls.cache,
            "STRAY_PROJECTS_DIR": cls.projects,
            "STRAY_PORTS": str(cls.port),
            "STRAY_TMUX_SOCKET": f"st-desktop-test-{os.getpid()}",
            "STRAY_NO_BG": "1",
        })
        cls.log = open(os.path.join(cls.dir, "serve.log"), "w")
        cls.proc = subprocess.Popen([sys.executable, SERVE, "--no-open"],
                                    env=env, stdout=cls.log,
                                    stderr=subprocess.STDOUT)
        cls.base = f"http://127.0.0.1:{cls.port}"
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                st, _ = get(cls.base + "/ping", timeout=2)
                if st == 200:
                    break
            except Exception:
                time.sleep(0.3)
        else:
            cls.tearDownClass()
            raise AssertionError("serve did not boot")

    @classmethod
    def tearDownClass(cls):
        try:
            cls.proc.terminate()
            cls.proc.wait(timeout=5)
        except Exception:
            cls.proc.kill()
        cls.log.close()
        import shutil
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_ping_shape(self):
        st, j = get(self.base + "/ping")
        self.assertEqual(st, 200)
        self.assertEqual(j.get("service"), "claude-stray")

    def test_dashboard_has_seeded_cards(self):
        st, j = get(self.base + "/api/data")
        self.assertEqual(st, 200)
        names = []
        for ws in (j.get("mindmap") or {}).get("workspaces", []):
            for init in ws.get("initiatives", []):
                names.append(init.get("name"))
                # bands.rs joins by session_id → sessions[] must be present
                self.assertTrue(init.get("sessions"), f"{init.get('name')} has no sessions")
        self.assertIn("DD-031 子卡合并闭环", names)
        self.assertGreaterEqual(len(names), 5)

    def test_card_activity_matches_seed(self):
        st, j = get(self.base + "/api/data")
        self.assertEqual(st, 200)
        cards = {
            init.get("sessions", [None])[0]: init
            for ws in (j.get("mindmap") or {}).get("workspaces", [])
            for init in ws.get("initiatives", [])
        }
        self.assertEqual(cards["sid-merge"]["agent_activity"], "needs_user")
        self.assertEqual(cards["sid-cr"]["agent_activity"], "needs_user")
        self.assertEqual(cards["sid-serve"]["agent_activity"], "running")
        self.assertEqual(cards["sid-cache"]["agent_activity"], "running")

    def test_band_counts_aggregate_to_expected(self):
        """Replicate bands.rs's CardView fold and assert the band counts for the
        seed_mock cards: 3 needs_you, 3 running, 2 idle (subcards are flat
        initiatives in the mindmap, so they count too). These numbers track
        dev/seed_mock.py — update both together if the seed set changes."""
        _, data = get(self.base + "/api/data")
        needs = running = idle = 0
        needs_titles = []
        for ws in (data.get("mindmap") or {}).get("workspaces", []):
            for init in ws.get("initiatives", []):
                activity = init.get("agent_activity")
                if activity in ("needs_user", "done_unread"):
                    needs += 1
                    needs_titles.append(init.get("name"))
                elif activity == "running":
                    running += 1
                elif activity == "idle":
                    idle += 1
        self.assertEqual(needs, 3, "seed_mock has 3 needs_you cards")
        self.assertEqual(running, 3)
        self.assertEqual(idle, 2)
        self.assertIn("CR 评论自动评审", needs_titles)

    def test_sse_emits_a_live_frame(self):
        """/api/events must stream a `data: <json>` frame whose payload is the
        JSON invalidation frame; the native feed then refreshes `/api/data`."""
        req = urllib.request.Request(self.base + "/api/events",
                                     headers={"Accept": "text/event-stream"})
        with urllib.request.urlopen(req, timeout=8) as r:
            payload = None
            deadline = time.time() + 6
            while time.time() < deadline:
                line = r.readline().decode("utf-8", "replace")
                if line.startswith("data: "):
                    payload = line[6:].strip()
                    break
            self.assertIsNotNone(payload, "no SSE data frame within timeout")
            snap = json.loads(payload)
            self.assertIsInstance(snap, dict)
            self.assertTrue(snap)
            for item in snap.values():
                self.assertTrue(item.get("card_id"))
                self.assertIsInstance(item.get("card_revision"), int)
        _, data = get(self.base + "/api/data")
        cards = [
            init
            for ws in (data.get("mindmap") or {}).get("workspaces", [])
            for init in ws.get("initiatives", [])
        ]
        self.assertTrue(any(
            init.get("agent_activity") == "needs_user" for init in cards
        ))


if __name__ == "__main__":
    unittest.main(verbosity=2)
