from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import _runtime_doctor as doctor


def _ping(pid: int, digest: str = "same"):
    return {
        "runtime": {"pid": pid, "source_digest": digest},
        "control_plane": {"audit_ok": True},
    }


class RuntimeDoctorTests(unittest.TestCase):
    def _collect(self, *, processes, envs, pings, registry=None,
                 tmux_holders=None, holder_ownership=None):
        patches = [
            mock.patch.object(doctor, "_processes", return_value=processes),
            mock.patch.object(
                doctor, "_process_env", side_effect=lambda pid: envs.get(pid, {}),
            ),
            mock.patch.object(
                doctor, "_listen_ports",
                side_effect=lambda pid, _env: [9876 if pid == 11 else 9877],
            ),
            mock.patch.object(
                doctor, "_ping", side_effect=lambda port: pings.get(port),
            ),
            mock.patch.object(
                doctor, "source_identity",
                return_value={"source_digest": "same", "repo_head": "head"},
            ),
            mock.patch.object(
                doctor, "_registry", side_effect=lambda _cache: list(registry or []),
            ),
            mock.patch.object(doctor, "_recent_events", return_value=[]),
            mock.patch.object(
                doctor, "_tmux_holders",
                return_value=list(tmux_holders or []),
            ),
            mock.patch.object(
                doctor, "_holder_ownership",
                side_effect=lambda _cache: dict(holder_ownership or {}),
            ),
        ]
        with (
            patches[0], patches[1], patches[2], patches[3], patches[4],
            patches[5], patches[6], patches[7], patches[8],
        ):
            return doctor.collect()

    def test_relative_serve_command_is_part_of_runtime_topology(self):
        self.assertEqual(
            doctor._component("/usr/bin/python3 bin/serve.py --no-open"),
            "serve",
        )

    def test_process_inventory_uses_one_consistent_ps_snapshot(self):
        output = (
            "  11  1 Wed Jul 29 17:00:00 2026 /usr/bin/python3 bin/serve.py --no-open\n"
            "  21 11 Wed Jul 29 17:00:01 2026 /opt/bin/ttyd -p 60001 -b /term/a\n"
            "  30  1 Wed Jul 29 17:00:02 2026 /bin/sleep 30\n"
        )
        with mock.patch.object(
            doctor, "_run",
            return_value=subprocess.CompletedProcess([], 0, output, ""),
        ) as run:
            processes = doctor._processes()

        self.assertEqual([item.pid for item in processes], [11, 21])
        self.assertEqual(processes[0].started_at, "Wed Jul 29 17:00:00 2026")
        run.assert_called_once()

    def test_registry_reads_authoritative_sqlite_not_retired_json(self):
        with tempfile.TemporaryDirectory() as raw:
            cache = Path(raw)
            con = sqlite3.connect(cache / "control-plane.sqlite")
            try:
                con.execute(
                    "CREATE TABLE terminal_runtime("
                    "identity_key TEXT,route_key TEXT,pid INTEGER,port INTEGER,"
                    "card_id TEXT,holder_kind TEXT,revision INTEGER,kind TEXT)"
                )
                con.execute(
                    "INSERT INTO terminal_runtime VALUES(?,?,?,?,?,?,?,?)",
                    ("sid-one", "route-one", 42, 9010, "card::one",
                     "tmux", 7, "card"),
                )
                con.commit()
            finally:
                con.close()
            (cache / "terminals.json").write_text(
                '{"stale":{"pid":99,"port":9999}}')

            self.assertEqual(doctor._registry(cache), [{
                "identity": "sid-one",
                "route": "route-one",
                "pid": 42,
                "port": 9010,
                "card_id": "card::one",
                "holder": "tmux",
                "revision": 7,
                "kind": "card",
                "cache_dir": str(cache),
            }])

    def test_registry_claims_superseded_adapter_from_durable_ledger(self):
        with tempfile.TemporaryDirectory() as raw:
            cache = Path(raw)
            con = sqlite3.connect(cache / "control-plane.sqlite")
            try:
                con.execute(
                    "CREATE TABLE terminal_runtime("
                    "identity_key TEXT,route_key TEXT,pid INTEGER,port INTEGER,"
                    "card_id TEXT,holder_kind TEXT,revision INTEGER,kind TEXT)"
                )
                con.execute(
                    "CREATE TABLE terminal_adapter_instances("
                    "id TEXT,identity_key TEXT,route_key TEXT,pid INTEGER,"
                    "port INTEGER,card_id TEXT,state TEXT,kind TEXT)"
                )
                con.execute(
                    "INSERT INTO terminal_adapter_instances VALUES(?,?,?,?,?,?,?,?)",
                    ("adapter::old", "sid-one", "route-one", 41, 9009,
                     "card::one", "retiring", "card"),
                )
                con.commit()
            finally:
                con.close()

            self.assertEqual(doctor._registry(cache), [{
                "identity": "sid-one",
                "route": "route-one",
                "pid": 41,
                "port": 9009,
                "card_id": "card::one",
                "holder": None,
                "revision": None,
                "kind": "card",
                "adapter_id": "adapter::old",
                "adapter_state": "retiring",
                "cache_dir": str(cache),
            }])

    def test_wal_control_plane_is_readable_without_existing_sidecars(self):
        with tempfile.TemporaryDirectory() as raw:
            cache = Path(raw)
            path = cache / "control-plane.sqlite"
            con = sqlite3.connect(path)
            try:
                con.execute("PRAGMA journal_mode=WAL")
                con.executescript(
                    """
                    CREATE TABLE cards(id TEXT PRIMARY KEY, work_state TEXT);
                    CREATE TABLE sessions(sid TEXT, card_id TEXT);
                    CREATE TABLE launch_attempts(token TEXT, card_id TEXT);
                    CREATE TABLE terminal_runtime(
                      holder_name TEXT,identity_key TEXT,route_key TEXT,
                      pid INTEGER,port INTEGER,card_id TEXT,holder_kind TEXT,
                      revision INTEGER,kind TEXT
                    );
                    CREATE TABLE events(
                      seq INTEGER PRIMARY KEY,card_id TEXT,type TEXT,
                      payload_json TEXT,created_at TEXT
                    );
                    INSERT INTO cards VALUES('card::one','active');
                    INSERT INTO terminal_runtime VALUES(
                      'stray-current','sid-one','route-one',42,9010,
                      'card::one','tmux',7,'card'
                    );
                    INSERT INTO events VALUES(
                      1,'card::one','RuntimeExited','{}','now'
                    );
                    """
                )
                con.commit()
            finally:
                con.close()

            self.assertFalse(Path(str(path) + "-wal").exists())
            self.assertEqual(doctor._registry(cache)[0]["card_id"], "card::one")
            self.assertEqual(
                doctor._holder_ownership(cache)["stray-current"][0]["card_id"],
                "card::one",
            )
            self.assertEqual(doctor._recent_events(cache)[0]["type"], "RuntimeExited")

    def test_holder_ownership_comes_from_runtime_card_and_resident_chat_facts(self):
        with tempfile.TemporaryDirectory() as raw:
            cache = Path(raw)
            con = sqlite3.connect(cache / "control-plane.sqlite")
            try:
                con.executescript(
                    """
                    CREATE TABLE cards(id TEXT PRIMARY KEY, work_state TEXT);
                    CREATE TABLE sessions(sid TEXT, card_id TEXT);
                    CREATE TABLE launch_attempts(token TEXT, card_id TEXT);
                    CREATE TABLE terminal_runtime(
                      holder_name TEXT,identity_key TEXT,card_id TEXT,
                      holder_kind TEXT
                    );
                    INSERT INTO cards VALUES('card::one','active');
                    INSERT INTO sessions VALUES('session-abcdef','card::one');
                    INSERT INTO launch_attempts VALUES('new-12345678','card::one');
                    INSERT INTO terminal_runtime VALUES(
                      'stray-current','session-abcdef','card::one','tmux'
                    );
                    """
                )
                con.commit()
            finally:
                con.close()
            (cache / "chat.json").write_text(
                '{"sessions":{"codex":{"sid":"chat-12345678"}}}',
                encoding="utf-8",
            )

            owners = doctor._holder_ownership(cache)

        self.assertEqual(
            owners["stray-current"][0]["source"], "terminal_runtime",
        )
        self.assertEqual(
            owners["stray-session-"][0]["source"], "card_session",
        )
        self.assertEqual(
            owners["stray-new-1234"][0]["source"], "card_attempt",
        )
        self.assertEqual(
            owners["stray-chat-123"][0]["source"], "resident_chat",
        )

    def test_duplicate_cache_owners_are_reported_even_on_different_ports(self):
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw) / "repo"
            cache = repo / "cache"
            (repo / "bin").mkdir(parents=True)
            cache.mkdir()
            processes = [
                doctor.Process(11, 1, "start-a", f"/usr/bin/python3 {repo}/bin/serve.py"),
                doctor.Process(12, 1, "start-b", f"/usr/bin/python3 {repo}/bin/serve.py"),
            ]
            envs = {
                11: {"STRAY_CACHE_DIR": str(cache), "STRAY_REPO_ROOT": str(repo)},
                12: {"STRAY_CACHE_DIR": str(cache), "STRAY_REPO_ROOT": str(repo)},
            }
            with mock.patch.object(
                doctor, "_lock",
                return_value={"held": True, "owner": {"pid": 11}, "exists": True},
            ):
                report = self._collect(
                    processes=processes, envs=envs,
                    pings={9876: _ping(11), 9877: _ping(12)},
                )

        duplicate = [
            item for item in report["findings"]
            if item["code"] == "duplicate_cache_owners"
        ]
        self.assertTrue(duplicate)
        self.assertEqual(duplicate[0]["pids"], [11, 12])
        self.assertGreaterEqual(report["summary"]["errors"], 1)

    def test_unregistered_ttyd_is_visible_but_registered_adapter_is_not_warned(self):
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw) / "repo"
            cache = repo / "cache"
            (repo / "bin").mkdir(parents=True)
            cache.mkdir()
            processes = [
                doctor.Process(11, 1, "serve-start", f"/usr/bin/python3 {repo}/bin/serve.py"),
                doctor.Process(
                    21, 11, "ttyd-start", "/opt/bin/ttyd -p 61001 -b /term/card-a",
                ),
                doctor.Process(
                    22, 1, "orphan-start",
                    f"/opt/bin/ttyd -p 61002 -b /term/card-b -I {cache}/ttyd-index.html",
                ),
            ]
            registry = [{
                "route": "card-a", "pid": 21, "port": 61001, "card_id": "card::a",
                "holder": "tmux", "cache_dir": str(cache.resolve()),
            }]
            with mock.patch.object(
                doctor, "_listen_ports",
                side_effect=lambda pid, _env: [9876] if pid == 11 else [],
            ), mock.patch.object(
                doctor, "_lock",
                return_value={"held": True, "owner": {"pid": 11}, "exists": True},
            ):
                report = self._collect(
                    processes=processes,
                    envs={
                        11: {
                            "STRAY_CACHE_DIR": str(cache),
                            "STRAY_REPO_ROOT": str(repo),
                        },
                    },
                    pings={9876: _ping(11)}, registry=registry,
                )

        warnings = {
            item["pid"] for item in report["findings"]
            if item["code"] == "unregistered_ttyd"
        }
        self.assertIn(22, warnings)
        self.assertNotIn(21, warnings)
        self.assertEqual(report["summary"]["registered_ttyds"], 1)

    def test_tmux_holder_findings_require_persisted_ownership(self):
        with tempfile.TemporaryDirectory() as raw:
            repo = Path(raw) / "repo"
            cache = repo / "cache"
            (repo / "bin").mkdir(parents=True)
            cache.mkdir()
            process = doctor.Process(
                11, 1, "serve-start", f"/usr/bin/python3 {repo}/bin/serve.py",
            )
            holders = [{
                "name": name, "socket": "stray", "pane_pids": [pid],
                "cwd": "/work", "created_at": None, "activity_at": None,
            } for name, pid in (
                ("stray-owned", 21),
                ("stray-chat", 22),
                ("stray-deleted", 23),
                ("stray-orphan", 24),
            )]
            ownership = {
                "stray-owned": [{
                    "source": "card_session", "identity": "owned",
                    "card_id": "card::owned", "work_state": "active",
                }],
                "stray-chat": [{
                    "source": "resident_chat", "identity": "chat",
                }],
                "stray-deleted": [{
                    "source": "card_attempt", "identity": "deleted",
                    "card_id": "card::deleted", "work_state": "deleted",
                }],
            }
            with mock.patch.object(
                doctor, "_lock",
                return_value={"held": True, "owner": {"pid": 11}, "exists": True},
            ):
                report = self._collect(
                    processes=[process],
                    envs={
                        11: {
                            "STRAY_CACHE_DIR": str(cache),
                            "STRAY_REPO_ROOT": str(repo),
                        },
                    },
                    pings={9876: _ping(11)},
                    tmux_holders=holders,
                    holder_ownership=ownership,
                )

        findings = {item["code"]: item for item in report["findings"]}
        self.assertEqual(findings["unowned_tmux_holder"]["holder"], "stray-orphan")
        self.assertEqual(findings["deleted_card_holder"]["holder"], "stray-deleted")
        self.assertEqual(report["summary"]["tmux_holders"], 4)
        self.assertEqual(report["summary"]["owned_tmux_holders"], 3)

    def test_render_names_loaded_disk_lock_and_audit_boundaries(self):
        report = {
            "summary": {
                "serves": 1, "desktops": 0, "ttyds": 0,
                "registered_ttyds": 0, "errors": 0, "warnings": 0,
            },
            "serves": [{
                "pid": 11, "ppid": 1, "ports": [9876], "cache_dir": "/cache",
                "started_at": "now",
                "runtime": {"source_digest": "loaded-digest"},
                "disk": {"source_digest": "disk-digest"},
                "owner_lock": {"held": True, "owner": {"pid": 11}},
                "ping": [{"payload": {"control_plane": {"audit_ok": True}}}],
            }],
            "desktops": [], "ttyds": [], "recent_events": {}, "findings": [],
        }

        rendered = doctor.render(report)

        self.assertIn("loaded loaded-diges", rendered)
        self.assertIn("disk disk-digest", rendered)
        self.assertIn("lock held/11", rendered)
        self.assertIn("audit ok", rendered)


if __name__ == "__main__":
    unittest.main()
