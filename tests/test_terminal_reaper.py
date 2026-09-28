"""Regression for '终端打不开' (用户 2026-06-18): serve is fine but a webterminal
won't open. Root cause: terminal-open reused a ttyd whenever its PID was alive,
never checking that the tmux holder session INSIDE it still existed. A ttyd whose
holder died (claude exited / tmux server crashed) keeps running but its
`tmux attach` target is gone → it paints a BLANK terminal. They also pile up
(10 ttyd / 5 holders observed).

These cover the pure decision logic that drives both the self-healing open
(reuse only when the holder is alive) and the periodic reaper.
"""
import importlib.util
import os
import sys
import unittest
import tempfile
from pathlib import Path
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
_spec = importlib.util.spec_from_file_location("serve", os.path.join(REPO, "bin", "serve.py"))
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


class TestClassifyTerminals(unittest.TestCase):
    def setUp(self):
        # ttyd pid alive iff > 0; holder alive iff ent["holder_ok"]
        self.alive = lambda pid: bool(pid) and int(pid) > 0
        self.holder = lambda ent: bool(ent.get("holder_ok"))

    def test_keep_only_when_whole_chain_alive(self):
        reg = {"s1": {"pid": 100, "holder": "tmux", "holder_ok": True,
                      "based": True}}
        keep, reap = serve._classify_terminals(reg, self.alive, self.holder)
        self.assertIn("s1", keep)
        self.assertEqual(reap, {})

    def test_dead_ttyd_with_live_holder_is_retained_for_reattach(self):
        reg = {"s1": {"pid": 0, "holder": "tmux", "holder_ok": True,
                      "based": True}}
        keep, reap = serve._classify_terminals(reg, self.alive, self.holder)
        self.assertIn("s1", keep)
        self.assertEqual(reap, {})

    def test_dead_ttyd_without_holder_is_reaped(self):
        reg = {"s1": {"pid": 0, "holder": "tmux", "holder_ok": False,
                      "based": True}}
        keep, reap = serve._classify_terminals(reg, self.alive, self.holder)
        self.assertEqual(keep, {})
        self.assertEqual(reap["s1"][0], "dead_adapter")

    def test_live_ttyd_dead_holder_is_reaped_as_blank(self):
        # THE bug: ttyd alive but holder gone → blank terminal → '打不开'.
        reg = {"s1": {"pid": 100, "holder": "tmux", "holder_ok": False,
                      "based": True}}
        keep, reap = serve._classify_terminals(reg, self.alive, self.holder)
        self.assertEqual(keep, {})
        self.assertEqual(reap["s1"][0], "dead_holder")

    def test_mixed_registry_partitions_correctly(self):
        reg = {
            "good": {"pid": 100, "holder": "tmux", "holder_ok": True,
                     "based": True},
            "deadttyd": {"pid": 0, "holder": "tmux", "holder_ok": True,
                         "based": True},
            "blank": {"pid": 100, "holder": "tmux", "holder_ok": False,
                      "based": True},
        }
        keep, reap = serve._classify_terminals(reg, self.alive, self.holder)
        self.assertEqual(set(keep), {"good", "deadttyd"})
        self.assertEqual(set(reap), {"blank"})


class TestHolderSessionAlive(unittest.TestCase):
    def test_no_holder_entry_is_trivially_alive(self):
        # direct-resume terminal (no tmux/screen) — nothing to probe.
        self.assertTrue(serve._holder_session_alive({"holder": None}))
        self.assertTrue(serve._holder_session_alive({}))

    def test_tmux_holder_without_name_is_dead(self):
        # can't probe a nameless holder → treat as dead so we respawn, never
        # reuse a terminal we can't verify.
        self.assertFalse(serve._holder_session_alive({"holder": "tmux", "name": ""}))

    def test_forced_probe_bypasses_short_tmux_cache(self):
        with mock.patch.object(
                serve, "_tmux_sessions", return_value=frozenset()) as sessions:
            self.assertFalse(serve._holder_session_alive(
                {"holder": "tmux", "name": "stray-card"}, force=True))
        sessions.assert_called_once_with(force=True)


class TestHolderAgentInputReady(unittest.TestCase):
    def test_agent_process_shapes_cover_codex_claude_and_happy_adapters(self):
        self.assertTrue(serve._argv_is_agent(("codex",), "codex"))
        self.assertTrue(serve._argv_is_agent(
            ("node", "/opt/@openai/codex/bin/codex"), "codex"))
        self.assertTrue(serve._argv_is_agent(("claude",), "claude"))
        self.assertTrue(serve._argv_is_agent(("happy", "claude"), "claude"))
        self.assertTrue(serve._argv_is_agent(
            ("node", "/opt/@anthropic-ai/claude-code/cli.js"), "claude"))
        self.assertFalse(serve._argv_is_agent(("codex",), "claude"))
        self.assertFalse(serve._argv_is_agent(("claude",), "codex"))

    def test_process_snapshot_keeps_later_rows_after_malformed_command(self):
        result = mock.Mock(
            stdout='101 1 broken "quote\n102 1 claude --resume sid\n')
        with mock.patch.object(serve.Path, "is_dir", return_value=False), \
             mock.patch.object(serve.subprocess, "run", return_value=result):
            rows = serve._process_rows()
        self.assertEqual(rows[101], (1, ("broken", '"quote')))
        self.assertEqual(rows[102], (1, ("claude", "--resume", "sid")))

    def test_codex_descendant_after_startup_grace_is_ready(self):
        rows = {
            100: (1, ("bash", "-lc", "codex")),
            101: (100, ("node", "/usr/local/bin/codex")),
            102: (101, ("/opt/@openai/codex/bin/codex",)),
        }
        with mock.patch.object(serve.shutil, "which", return_value="/opt/tmux"):
            self.assertTrue(serve._holder_agent_input_ready(
                {
                    "holder": "tmux", "name": "stray-new",
                    "agent": "codex", "spawned_at": 10, "new_card": True,
                },
                now=12, rows=rows, pane_pid=100,
                captured_pane="  › Find and fix a bug\n",
            ))

    def test_launch_shell_or_too_young_agent_rejects_input(self):
        shell_only = {100: (1, ("bash", "-lc", "codex"))}
        codex = {
            **shell_only,
            101: (100, ("node", "/usr/local/bin/codex")),
        }
        ent = {
            "holder": "tmux", "name": "stray-new",
            "agent": "codex", "spawned_at": 10,
        }
        with mock.patch.object(serve.shutil, "which", return_value="/opt/tmux"):
            self.assertFalse(serve._holder_agent_input_ready(
                ent, now=12, rows=shell_only, pane_pid=100))
            self.assertFalse(serve._holder_agent_input_ready(
                ent, now=10.5, rows=codex, pane_pid=100))

    def test_unrelated_agent_process_is_not_a_holder_descendant(self):
        rows = {
            100: (1, ("bash",)),
            200: (1, ("node", "/usr/local/bin/codex")),
        }
        with mock.patch.object(serve.shutil, "which", return_value="/opt/tmux"):
            self.assertFalse(serve._holder_agent_input_ready(
                {
                    "holder": "tmux", "name": "stray-new",
                    "agent": "codex", "spawned_at": 10,
                },
                now=12, rows=rows, pane_pid=100,
            ))

    def test_new_card_waits_for_real_tui_prompt_not_only_process(self):
        rows = {
            100: (1, ("bash",)),
            101: (100, ("node", "/usr/local/bin/codex")),
        }
        ent = {
            "holder": "tmux", "name": "stray-new", "new_card": True,
            "agent": "codex", "spawned_at": 10,
        }
        with mock.patch.object(serve.shutil, "which", return_value="/opt/tmux"):
            self.assertFalse(serve._holder_agent_input_ready(
                ent, now=12, rows=rows, pane_pid=100,
                captured_pane="OpenAI Codex is starting\n"))
            self.assertFalse(serve._holder_agent_input_ready(
                ent, now=12, rows=rows, pane_pid=100,
                captured_pane=(
                    "Update available! 0.149.0 -> 0.151.0\n"
                    "> 1. Update now\n  2. Skip\n"
                    "Press enter to continue\n"
                )))
            self.assertTrue(serve._holder_agent_input_ready(
                ent, now=12, rows=rows, pane_pid=100,
                captured_pane="  › Implement {feature}\n"))
            self.assertTrue(serve._holder_agent_input_ready(
                {**ent, "input_started": True},
                now=12, rows=rows, pane_pid=100, captured_pane=""))

    def test_runtime_refresh_requires_the_current_prompt_near_the_bottom(self):
        rows = {
            100: (1, ("bash",)),
            101: (100, ("node", "/usr/local/bin/codex")),
        }
        ent = {
            "holder": "tmux", "name": "stray-chat",
            "agent": "codex", "spawned_at": 10,
        }
        with mock.patch.object(serve.shutil, "which", return_value="/opt/tmux"):
            self.assertFalse(serve._holder_agent_input_ready(
                ent, now=12, rows=rows, pane_pid=100, require_prompt=True,
                captured_pane="› old prompt\n" + "\n".join(
                    f"running {n}" for n in range(10))))
            self.assertTrue(serve._holder_agent_input_ready(
                ent, now=12, rows=rows, pane_pid=100, require_prompt=True,
                captured_pane="request failed\n  › Ask Codex to do anything\nstatus" + "\n" * 40))


class TestPidAlive(unittest.TestCase):
    def test_reaped_child_is_not_alive_even_while_pid_was_addressable(self):
        with mock.patch.object(serve.os, "waitpid", return_value=(42, 0)), \
             mock.patch.object(serve.os, "kill") as kill:
            self.assertFalse(serve._pid_alive(42))
        kill.assert_not_called()

    def test_live_child_falls_through_to_kernel_probe(self):
        with mock.patch.object(serve.os, "waitpid", return_value=(0, 0)), \
             mock.patch.object(serve.os, "kill") as kill, \
             mock.patch.object(serve.Path, "read_text", side_effect=OSError):
            self.assertTrue(serve._pid_alive(42))
        kill.assert_called_once_with(42, 0)


class TestTerminalAdapterConnect(unittest.TestCase):
    def test_newborn_adapter_retries_refusal_until_ttyd_listens(self):
        connected = mock.Mock(name="connected socket")
        attempts = [
            ConnectionRefusedError(serve.errno.ECONNREFUSED,
                                   "Connection refused"),
            ConnectionRefusedError(serve.errno.ECONNREFUSED,
                                   "Connection refused"),
            connected,
        ]

        def connect(*_args, **_kwargs):
            result = attempts.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        with mock.patch.object(serve.time, "time", return_value=100.0), \
             mock.patch.object(serve.time, "monotonic", side_effect=[10.0, 10.1, 10.2]), \
             mock.patch.object(serve.time, "sleep"), \
             mock.patch.object(serve, "_pid_alive", return_value=True), \
             mock.patch("socket.create_connection", side_effect=connect) as create:
            result = serve._connect_terminal_adapter({
                "port": 9010, "pid": 42, "spawned_at": 99.5,
            })

        self.assertIs(result, connected)
        self.assertEqual(create.call_count, 3)

    def test_established_adapter_does_not_mask_connection_refusal(self):
        refusal = ConnectionRefusedError(
            serve.errno.ECONNREFUSED, "Connection refused")
        with mock.patch.object(serve.time, "time", return_value=100.0), \
             mock.patch.object(serve.time, "monotonic", side_effect=[10.0, 10.0]), \
             mock.patch.object(serve, "_pid_alive") as alive, \
             mock.patch("socket.create_connection", side_effect=refusal) as create:
            with self.assertRaises(ConnectionRefusedError):
                serve._connect_terminal_adapter({
                    "port": 9010, "pid": 42, "spawned_at": 90.0,
                })

        create.assert_called_once()
        alive.assert_not_called()


class TestTerminalStopAuthority(unittest.TestCase):
    def entry(self):
        return {
            "pid": 42, "port": 9010, "route_key": "route-one",
            "runtime_revision": 7, "holder": "tmux", "name": "stray-route",
        }

    def holder_entry(self):
        return {
            "holder_id": "holder::one", "holder": "tmux",
            "holder_namespace": serve._TMUX_SOCKET,
            "name": "stray-route", "route_key": "route-one",
        }

    def test_ttyd_identity_requires_exact_executable_route_and_port(self):
        rows = {
            42: (1, ("/opt/bin/ttyd", "-p", "9010", "-W",
                     "-b", "/term/route-one", "bash")),
        }
        self.assertTrue(serve._ttyd_process_matches(self.entry(), rows))
        self.assertFalse(serve._ttyd_process_matches(
            {**self.entry(), "route_key": "other"}, rows))
        self.assertFalse(serve._ttyd_process_matches(
            {**self.entry(), "port": 9011}, rows))
        self.assertFalse(serve._ttyd_process_matches(
            self.entry(), {42: (1, ("python", "-p", "9010",
                                    "-b", "/term/route-one"))}))

    def test_registered_reservation_adopts_only_one_exact_live_process(self):
        reserved = {
            "pid": None, "port": 9010, "route_key": "route-one",
        }
        rows = {
            42: (1, ("/opt/bin/ttyd", "-p", "9010",
                     "-b", "/term/route-one")),
            43: (1, ("/opt/bin/ttyd", "-p", "9011",
                     "-b", "/term/route-one")),
        }
        with mock.patch.object(serve, "_pid_alive", return_value=True):
            self.assertEqual(
                serve._registered_ttyd_pid(reserved, rows), 42)
        rows[44] = rows[42]
        with mock.patch.object(serve, "_pid_alive", return_value=True):
            self.assertIsNone(
                serve._registered_ttyd_pid(reserved, rows))

    def test_route_is_persisted_before_spawned_pid_is_published(self):
        old = serve._TERMINALS
        serve._TERMINALS = {}
        persisted = []

        def persist():
            persisted.append({
                key: dict(value) for key, value in serve._TERMINALS.items()
            })
            return True

        proc = mock.Mock(pid=42)
        try:
            with mock.patch.object(
                    serve, "_prepare_terminal_runtime_entry",
                    side_effect=lambda identity, value: {
                        **value, "kind": "card", "card_id": "card::one",
                        "generation": 1,
                    }), mock.patch.object(
                        serve, "_persist_terminal_registry",
                        side_effect=persist):
                reserved = serve._reserve_terminal_adapter(
                    "sid", {"route_key": "route-one"}, 9010)
                published = serve._publish_terminal_adapter(
                    "sid", reserved, proc)
        finally:
            serve._TERMINALS = old

        self.assertIsNone(persisted[0]["sid"]["pid"])
        self.assertTrue(persisted[0]["sid"]["adapter_id"].startswith("adapter::"))
        self.assertEqual(persisted[0]["sid"]["port"], 9010)
        self.assertEqual(persisted[0]["sid"]["adapter_status"], "spawning")
        self.assertEqual(persisted[1]["sid"]["pid"], 42)
        self.assertEqual(published["adapter_status"], "connecting")

    def test_persist_converges_legacy_holder_only_adapter_projection(self):
        old = serve._TERMINALS
        stale = {
            "adapter_id": "adapter::stale",
            "pid": None,
            "port": None,
            "adapter_status": "disconnected",
            "holder": "tmux",
            "name": "stray-stale",
        }
        healthy = {
            "adapter_id": "adapter::healthy",
            "pid": 42,
            "port": 9010,
            "adapter_status": "interactive",
        }
        serve._TERMINALS = {"stale": stale, "healthy": healthy}
        store = mock.Mock()
        store.sync_terminal_runtime.return_value = {}
        try:
            with mock.patch.object(serve, "_owns_terminal_registry",
                                   return_value=True), \
                 mock.patch.object(serve, "_control_store", return_value=store):
                self.assertTrue(serve._persist_terminal_registry())
        finally:
            serve._TERMINALS = old

        self.assertIsNone(stale["adapter_id"])
        self.assertEqual(stale["last_adapter_id"], "adapter::stale")
        self.assertEqual(healthy["adapter_id"], "adapter::healthy")
        store.sync_terminal_runtime.assert_called_once()

    def test_stop_without_owner_lease_never_reaches_process_kill(self):
        with mock.patch.object(serve, "_owns_terminal_registry",
                               return_value=False), \
             mock.patch.object(serve, "_kill_pid_verified") as kill:
            self.assertFalse(serve._stop_terminal_adapter("card", self.entry()))
        kill.assert_not_called()

    def test_stale_runtime_revision_never_reaches_process_kill(self):
        store = mock.Mock()
        store.authorize_terminal_stop.return_value = (False, "runtime_changed")
        with mock.patch.object(serve, "_owns_terminal_registry",
                               return_value=True), \
             mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve, "_kill_pid_verified") as kill:
            self.assertFalse(serve._stop_terminal_adapter("card", self.entry()))
        kill.assert_not_called()

    def test_process_identity_mismatch_never_reaches_process_kill(self):
        store = mock.Mock()
        store.authorize_terminal_stop.return_value = (True, "authorized")
        with mock.patch.object(serve, "_owns_terminal_registry",
                               return_value=True), \
             mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve, "_pid_alive", return_value=True), \
             mock.patch.object(serve, "_ttyd_process_matches",
                               return_value=False), \
             mock.patch.object(serve, "_kill_pid_verified") as kill:
            self.assertFalse(serve._stop_terminal_adapter("card", self.entry()))
        kill.assert_not_called()

    def test_authorized_exact_runtime_stops_the_adapter(self):
        store = mock.Mock()
        store.authorize_terminal_stop.return_value = (True, "authorized")
        with mock.patch.object(serve, "_owns_terminal_registry",
                               return_value=True), \
             mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve, "_pid_alive", return_value=True), \
             mock.patch.object(serve, "_ttyd_process_matches",
                               return_value=True), \
             mock.patch.object(serve, "_kill_pid_verified",
                               return_value=True) as kill:
            self.assertTrue(serve._stop_terminal_adapter("card", self.entry()))
        store.authorize_terminal_stop.assert_called_once_with(
            "card", revision=7, route_key="route-one", pid=42, port=9010)
        kill.assert_called_once_with(42)

    def test_adapter_ledger_authorizes_superseded_process_without_runtime_revision(self):
        store = mock.Mock()
        store.authorize_terminal_adapter_stop.return_value = (
            True, "authorized",
        )
        entry = {
            "adapter_id": "adapter::old",
            "pid": 42, "port": 9010, "route_key": "route-one",
        }
        with mock.patch.object(serve, "_owns_terminal_registry",
                               return_value=True), \
             mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve, "_pid_alive", return_value=True), \
             mock.patch.object(serve, "_ttyd_process_matches",
                               return_value=True), \
             mock.patch.object(serve, "_kill_pid_verified",
                               return_value=True) as kill:
            self.assertTrue(serve._stop_terminal_adapter("card", entry))
        store.authorize_terminal_adapter_stop.assert_called_once_with(
            "adapter::old", route_key="route-one", pid=42, port=9010,
        )
        store.finish_terminal_adapter.assert_called_once_with(
            "adapter::old", state="stopped", reason="terminal lifecycle",
        )
        self.assertIsNone(entry["adapter_id"])
        kill.assert_called_once_with(42)

    def test_authorized_dead_runtime_is_already_stopped(self):
        store = mock.Mock()
        store.authorize_terminal_stop.return_value = (True, "authorized")
        with mock.patch.object(serve, "_owns_terminal_registry",
                               return_value=True), \
             mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve, "_pid_alive", return_value=False), \
             mock.patch.object(serve, "_ttyd_process_matches") as matches, \
             mock.patch.object(serve, "_kill_pid_verified") as kill:
            self.assertTrue(serve._stop_terminal_adapter("card", self.entry()))
        matches.assert_not_called()
        kill.assert_not_called()

    def test_holder_ledger_authorizes_already_absent_exact_session(self):
        store = mock.Mock()
        store.authorize_terminal_holder_stop.return_value = (
            True, "authorized",
        )
        store.finish_terminal_holder.return_value = True
        calls = []
        store.record_driver_exit.side_effect = (
            lambda holder_id, reason: calls.append(
                ("runtime", holder_id, reason)))
        store.finish_terminal_holder.side_effect = (
            lambda holder_id, state, reason: calls.append(
                ("holder", holder_id, state, reason)) or True)
        with mock.patch.object(serve, "_owns_terminal_registry",
                               return_value=True), \
             mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve.shutil, "which", return_value="/opt/tmux"), \
             mock.patch.object(serve, "_tmux_sessions",
                               return_value=frozenset()), \
             mock.patch.object(serve.subprocess, "run") as run:
            self.assertTrue(serve._stop_terminal_holder(
                "card", self.holder_entry(), reason="test close",
            ))
        store.authorize_terminal_holder_stop.assert_called_once_with(
            "holder::one", holder_kind="tmux",
            holder_namespace=serve._TMUX_SOCKET, holder_name="stray-route",
        )
        store.finish_terminal_holder.assert_called_once_with(
            "holder::one", state="stopped", reason="test close",
        )
        self.assertEqual(calls, [
            ("runtime", "holder::one", "test close"),
            ("holder", "holder::one", "stopped", "test close"),
        ])
        run.assert_not_called()

    def test_holder_stop_does_not_publish_terminal_ledger_if_runtime_stop_fails(self):
        store = mock.Mock()
        store.authorize_terminal_holder_stop.return_value = (
            True, "authorized",
        )
        store.record_driver_exit.side_effect = RuntimeError("sqlite busy")
        with mock.patch.object(serve, "_owns_terminal_registry",
                               return_value=True), \
             mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve.shutil, "which", return_value="/opt/tmux"), \
             mock.patch.object(serve, "_tmux_sessions",
                               return_value=frozenset()), \
             mock.patch.object(serve.subprocess, "run"):
            self.assertFalse(serve._stop_terminal_holder(
                "card", self.holder_entry(), reason="Agent upgrade",
            ))
        store.record_driver_exit.assert_called_once_with(
            "holder::one", reason="Agent upgrade",
        )
        store.finish_terminal_holder.assert_not_called()

    def test_foreign_tmux_namespace_never_reaches_process_command(self):
        store = mock.Mock()
        store.authorize_terminal_holder_stop.return_value = (
            True, "authorized",
        )
        entry = {**self.holder_entry(), "holder_namespace": "other-socket"}
        with mock.patch.object(serve, "_owns_terminal_registry",
                               return_value=True), \
             mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve.subprocess, "run") as run:
            self.assertFalse(serve._stop_terminal_holder("card", entry))
        run.assert_not_called()
        store.finish_terminal_holder.assert_not_called()

    def test_holder_without_durable_id_never_reaches_process_command(self):
        entry = {**self.holder_entry(), "holder_id": None}
        with mock.patch.object(serve.subprocess, "run") as run:
            self.assertFalse(serve._stop_terminal_holder("card", entry))
        run.assert_not_called()

    def test_absent_holder_finishes_failed_without_process_command(self):
        store = mock.Mock()
        store.authorize_terminal_holder_stop.return_value = (
            True, "authorized",
        )
        store.finish_terminal_holder.return_value = True
        with mock.patch.object(serve, "_owns_terminal_registry",
                               return_value=True), \
             mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve, "_holder_session_alive",
                               return_value=False), \
             mock.patch.object(serve.subprocess, "run") as run:
            self.assertTrue(serve._finish_absent_terminal_holder(
                "card", self.holder_entry(), reason="observed absent",
            ))
        store.finish_terminal_holder.assert_called_once_with(
            "holder::one", state="failed", reason="observed absent",
        )
        store.record_driver_exit.assert_called_once_with(
            "holder::one", reason="observed absent",
        )
        run.assert_not_called()

    def test_reappeared_holder_is_never_finished_or_killed(self):
        store = mock.Mock()
        store.authorize_terminal_holder_stop.return_value = (
            True, "authorized",
        )
        with mock.patch.object(serve, "_owns_terminal_registry",
                               return_value=True), \
             mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve, "_holder_session_alive",
                               return_value=True) as alive, \
             mock.patch.object(serve.subprocess, "run") as run:
            self.assertFalse(serve._finish_absent_terminal_holder(
                "card", self.holder_entry(), reason="observed absent",
            ))
        alive.assert_called_once_with(self.holder_entry(), force=True)
        store.finish_terminal_holder.assert_not_called()
        run.assert_not_called()

    def test_duplicate_scanner_is_diagnostic_only(self):
        old = serve._TERMINALS
        serve._TERMINALS = {
            "card": {
                "route_key": "route-one", "pid": 42, "port": 9010,
            },
        }
        try:
            with mock.patch.object(serve, "_process_rows", return_value={
                42: (1, ("/opt/bin/ttyd", "-p", "9010",
                         "-b", "/term/route-one")),
                43: (1, ("/opt/bin/ttyd", "-p", "9011",
                         "-b", "/term/route-one")),
                44: (1, ("/opt/bin/ttyd", "-p", "9020",
                         "-b", "/term/isolated")),
            }), mock.patch.object(serve, "_kill_pid_verified") as kill:
                conflicts = serve._diagnose_duplicate_ttyds()
        finally:
            serve._TERMINALS = old
        self.assertEqual(conflicts, [{
            "route_key": "route-one",
            "observed_pid": 43,
            "observed_port": 9011,
            "expected_identity": "card",
            "expected_pid": 42,
            "expected_port": 9010,
        }])
        kill.assert_not_called()

    def test_retired_adapter_reaper_only_kills_ledger_owned_exact_process(self):
        store = mock.Mock()
        store.terminal_adapters.return_value = [{
            "id": "adapter::old", "identity_key": "card",
            "route_key": "route-one", "pid": 43, "port": 9011,
            "state": "retiring",
        }]
        store.authorize_terminal_adapter_stop.return_value = (
            True, "authorized",
        )
        with mock.patch.object(serve, "_owns_terminal_registry",
                               return_value=True), \
             mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve, "_process_rows", return_value={
                 43: (1, ("/opt/bin/ttyd", "-p", "9011",
                          "-b", "/term/route-one")),
             }), \
             mock.patch.object(serve, "_pid_alive", return_value=True), \
             mock.patch.object(serve, "_kill_pid_verified",
                               return_value=True) as kill:
            self.assertEqual(serve._reap_retired_terminal_adapters(), 1)
        store.retire_unclaimed_terminal_adapters.assert_called_once_with()
        store.authorize_terminal_adapter_stop.assert_called_once()
        store.finish_terminal_adapter.assert_called_once()
        kill.assert_called_once_with(43)


class TestCardTerminalCleanup(unittest.TestCase):
    def test_delete_stops_off_tab_holder_and_unpublished_adapter_from_ledgers(self):
        handler = object.__new__(serve.Handler)
        store = mock.Mock()
        store.card.return_value = {
            "work_state": "archived", "deleted_at": "2026-08-11T00:00:00Z",
            "sessions": [], "attempts": [],
        }
        store.terminal_holders.return_value = [{
            "id": "holder::off-tab", "identity_key": "sid-off-tab",
            "route_key": "token-off-tab", "holder_kind": "tmux",
            "holder_namespace": serve._TMUX_SOCKET,
            "holder_name": "stray-off-tab", "state": "active",
        }]
        store.terminal_adapters.return_value = [{
            "id": "adapter::reserved", "identity_key": "sid-off-tab",
            "route_key": "token-off-tab", "card_id": "card::one",
            "pid": None, "port": 9010, "state": "reserved",
        }]
        store.finish_terminal_adapter.return_value = True
        store.connection.return_value = mock.MagicMock()
        store.connection.return_value.__enter__.return_value.execute.return_value = []
        old = serve._TERMINALS
        serve._TERMINALS = {}
        try:
            with mock.patch.object(serve, "_control_store", return_value=store), \
                 mock.patch.object(
                     serve, "_stop_terminal_holder", return_value=True,
                 ) as stop_holder:
                cleaned, identities = handler._close_card_terminals("card::one")
        finally:
            serve._TERMINALS = old
        self.assertTrue(cleaned)
        self.assertEqual(identities, ["sid-off-tab"])
        stop_holder.assert_called_once()
        store.finish_terminal_adapter.assert_called_once_with(
            "adapter::reserved", state="failed",
            reason="card deleted before adapter publication",
        )

    def test_runtime_reconcile_rejects_foreign_tmux_namespace(self):
        store = mock.Mock()
        store.terminal_holders.return_value = [{
            "id": "holder::foreign", "holder_kind": "tmux",
            "holder_namespace": "another-stray", "holder_name": "same-name",
        }]
        store.agent_runtimes.return_value = [{
            "id": "runtime::foreign", "holder_id": "holder::foreign",
            "driver_pid": 42, "driver_started_at": "Mon Aug 11 10:00:00 2026",
        }]
        store.reconcile_agent_runtimes.return_value = {
            "observed": 1, "exited": 1,
        }
        with mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve, "_agent_driver_process_starts", return_value={
                 42: "Mon Aug 11 10:00:00 2026",
             }), \
             mock.patch.object(serve, "_holder_session_alive") as holder_alive:
            result = serve._control_reconcile_agent_runtimes()

        self.assertEqual(result, {"observed": 1, "exited": 1})
        holder_alive.assert_not_called()
        store.reconcile_agent_runtimes.assert_called_once_with(set())

    def test_startup_converges_only_explicit_hibernation_policy(self):
        store = mock.Mock()
        store.cards.return_value = [
            {"id": "card::active", "work_state": "active",
             "runtime_policy": "active"},
            # A migrated legacy completion deliberately remains active.
            {"id": "card::legacy-done", "work_state": "completed",
             "runtime_policy": "active"},
            {"id": "card::parked", "work_state": "parked",
             "runtime_policy": "hibernated"},
        ]
        with mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(
                 serve, "_stop_card_runtimes", return_value=(True, ["sid-one"]),
             ) as stop:
            result = serve._converge_hibernated_card_runtimes()

        self.assertEqual(result, {"cards": 1, "stopped": 1, "failed": []})
        stop.assert_called_once_with(
            "card::parked", reason="startup hibernation convergence",
        )


class TestTerminalRepaint(unittest.TestCase):
    def test_ws_handshake_is_forwarded_before_control_plane_observation(self):
        events = []

        class Socket:
            def __init__(self, name):
                self.name = name

            def sendall(self, data):
                events.append(("send", self.name, data))

        def broken_observation():
            events.append(("observe",))
            raise RuntimeError("new schema is unavailable to old serve")

        marked = serve._forward_terminal_ws_chunk(
            b"HTTP/1.1 101 Switching Protocols\r\n\r\n",
            from_upstream=True,
            client=Socket("client"),
            upstream=Socket("upstream"),
            interactive_marked=False,
            on_first_upstream=broken_observation,
        )

        self.assertTrue(marked)
        self.assertEqual(events[0][0:2], ("send", "client"))
        self.assertEqual(events[1], ("observe",))

    def test_client_ws_bytes_never_trigger_upstream_observation(self):
        sent = []
        upstream = mock.Mock()
        upstream.sendall.side_effect = lambda data: sent.append(data)
        observation = mock.Mock()

        marked = serve._forward_terminal_ws_chunk(
            b"user input",
            from_upstream=False,
            client=mock.Mock(),
            upstream=upstream,
            interactive_marked=False,
            on_first_upstream=observation,
        )

        self.assertFalse(marked)
        self.assertEqual(sent, [b"user input"])
        observation.assert_not_called()

    def test_tmux_repaint_targets_each_client_without_restarting_holder(self):
        listed = mock.Mock(return_value=mock.Mock(
            returncode=0, stdout="/dev/ttys001\n/dev/ttys002\n/dev/ttys001\n"))
        refreshed = mock.Mock(return_value=mock.Mock(returncode=0))
        with mock.patch.object(serve.shutil, "which", return_value="/opt/bin/tmux"), \
             mock.patch.object(serve, "_ensure_tmux_window_size",
                               return_value=True) as sizing, \
             mock.patch.object(serve.subprocess, "run",
                               side_effect=[listed(), refreshed(), refreshed()]) as run:
            count = serve._refresh_tmux_terminal({"holder": "tmux", "name": "stray-card"})
        self.assertEqual(count, 2)
        sizing.assert_called_once_with()
        self.assertEqual(run.call_args_list[0].args[0], [
            "/opt/bin/tmux", "-L", serve._TMUX_SOCKET, "list-clients", "-t",
            "stray-card", "-F", "#{client_tty}"])
        self.assertEqual(run.call_args_list[1].args[0][-1], "/dev/ttys001")
        self.assertEqual(run.call_args_list[2].args[0][-1], "/dev/ttys002")
        self.assertIn("-R", run.call_args_list[1].args[0])
        self.assertNotIn("-S", run.call_args_list[1].args[0])

    def test_non_tmux_terminal_needs_no_repaint(self):
        with mock.patch.object(serve.subprocess, "run") as run:
            self.assertEqual(serve._refresh_tmux_terminal({"holder": "screen"}), 0)
        run.assert_not_called()

    def test_tmux_contract_uses_smallest_client_so_no_attached_view_is_clipped(self):
        conf = serve._build_tmux_conf()
        self.assertIn("set -g window-size smallest", conf)
        self.assertNotIn("window-size latest", conf)
        self.assertNotIn("window-size largest", conf)

    def test_live_tmux_contract_updates_the_socket_scoped_global_option(self):
        completed = mock.Mock(returncode=0)
        with mock.patch.object(serve.shutil, "which",
                               return_value="/opt/bin/tmux"), \
             mock.patch.object(serve.subprocess, "run",
                               return_value=completed) as run:
            self.assertTrue(serve._ensure_tmux_window_size())
        self.assertEqual(run.call_args.args[0], [
            "/opt/bin/tmux", "-L", serve._TMUX_SOCKET,
            "set-option", "-gw", "window-size", "smallest",
        ])


class TestTerminalVisible(unittest.TestCase):
    def visible(self, ent, now=100):
        return serve._terminal_visible(
            ent, holder="tmux", pid_alive=lambda pid: pid == 7,
            holder_alive=lambda item: bool(item.get("holder_ok")),
            now=now, fresh_sec=15)

    def test_newborn_is_published_before_port_and_holder_are_ready(self):
        ent = {"pid": 7, "port": 0, "holder": "tmux", "based": True,
               "spawned_at": 99, "holder_ok": False}
        self.assertTrue(self.visible(ent))

    def test_established_terminal_requires_process_and_holder_not_tcp_sample(self):
        base = {"pid": 7, "port": 9876, "holder": "tmux", "based": True,
                "spawned_at": 1, "holder_ok": True}
        self.assertTrue(self.visible(base))
        self.assertFalse(self.visible({**base, "holder_ok": False}))
        self.assertTrue(self.visible({**base, "port": 0}))

    def test_wrong_holder_or_old_unbased_terminal_is_hidden(self):
        fresh = {"pid": 7, "port": 0, "holder": "screen", "based": True,
                 "spawned_at": 99, "holder_ok": False}
        self.assertFalse(self.visible(fresh))
        self.assertFalse(self.visible({**fresh, "holder": "tmux", "based": False}))


class TestTerminalRecovery(unittest.TestCase):
    def test_explicit_adapter_refresh_rebuilds_only_the_view(self):
        handler = object.__new__(serve.Handler)
        handler._reply = lambda status, payload: (status, payload)
        old = serve._TERMINALS
        entry = {
            "pid": 7, "port": 456, "holder": "tmux", "name": "stray-token",
            "based": True, "spawned_at": 1, "terminal_id": "terminal::one",
            "holder_observed_alive": True, "adapter_status": "interactive",
        }
        recovered = {**entry, "pid": 99, "port": 789, "adapter_status": "starting"}
        observation = mock.Mock(holder_alive=True)
        serve._TERMINALS = {"sid": entry}
        try:
            with mock.patch.dict(
                    os.environ, {"STRAY_TTYD_RENDERER": "canvas"}), \
                 mock.patch.object(serve.shutil, "which", return_value="/opt/ttyd"), \
                 mock.patch.object(serve, "_rekey_captured_terminals"), \
                 mock.patch.object(serve, "_observe_terminal_chain",
                                   return_value=observation), \
                 mock.patch.object(serve, "_stop_terminal_adapter",
                                   return_value=True) as stopped, \
                 mock.patch.object(serve, "_spawn_holder_adapter",
                                   return_value=recovered) as spawn, \
                 mock.patch.object(serve, "_persist_terminal_registry"), \
                 mock.patch.object(serve, "_control_terminal_observed") as observed, \
                 mock.patch.object(serve.time, "sleep"):
                status, payload = handler._handle_terminal_adapter_refresh(
                    {"sid": "sid"})
                retained = serve._TERMINALS["sid"]
        finally:
            serve._TERMINALS = old
        self.assertEqual(status, 200)
        self.assertTrue(payload["adapter_refreshed"])
        self.assertEqual(payload["renderer"], "canvas")
        self.assertEqual(retained, recovered)
        stopped.assert_called_once_with(
            "sid", entry, reason="explicit adapter refresh")
        spawn.assert_called_once_with("/opt/ttyd", "sid", entry)
        observed.assert_called_once_with(
            "sid", recovered, transport_phase="connecting",
            holder_phase="alive")

    def test_explicit_adapter_refresh_rejects_dead_holder(self):
        handler = object.__new__(serve.Handler)
        handler._reply = lambda status, payload: (status, payload)
        old = serve._TERMINALS
        entry = {
            "pid": 7, "port": 456, "holder": "tmux", "name": "stray-token",
            "based": True, "spawned_at": 1, "terminal_id": "terminal::one",
        }
        serve._TERMINALS = {"sid": entry}
        try:
            with mock.patch.object(serve.shutil, "which", return_value="/opt/ttyd"), \
                 mock.patch.object(serve, "_rekey_captured_terminals"), \
                 mock.patch.object(
                     serve, "_observe_terminal_chain",
                     return_value=mock.Mock(holder_alive=False)), \
                 mock.patch.object(serve, "_stop_terminal_adapter") as stopped, \
                 mock.patch.object(serve, "_spawn_holder_adapter") as spawn:
                status, payload = handler._handle_terminal_adapter_refresh(
                    {"sid": "sid"})
        finally:
            serve._TERMINALS = old
        self.assertEqual(status, 409)
        self.assertTrue(payload["retryable"])
        stopped.assert_not_called()
        spawn.assert_not_called()

    def test_periodic_reaper_never_demotes_live_adapter_on_tcp_probe_jitter(self):
        old = serve._TERMINALS
        entry = {
            "pid": 7, "port": 456, "holder": "tmux", "name": "stray-token",
            "based": True, "spawned_at": 1, "terminal_id": "terminal::one",
            "holder_observed_alive": True, "adapter_status": "interactive",
        }
        serve._TERMINALS = {"sid": entry}
        try:
            with mock.patch.object(serve, "_pid_alive", return_value=True), \
                 mock.patch.object(serve, "_port_listening",
                                   return_value=False) as port_probe, \
                 mock.patch.object(serve, "_holder_session_alive",
                                   return_value=True), \
                 mock.patch.object(serve, "_terminal_holder",
                                   return_value="tmux"), \
                 mock.patch.object(serve, "_persist_terminal_registry") as save, \
                 mock.patch.object(serve, "_control_terminal_observed") as observed:
                self.assertEqual(serve._reap_dead_terminals(), 0)
                retained = serve._TERMINALS["sid"]
        finally:
            serve._TERMINALS = old
        self.assertEqual(retained["pid"], 7)
        self.assertEqual(retained["port"], 456)
        port_probe.assert_not_called()
        save.assert_not_called()
        observed.assert_not_called()

    def test_explicit_open_retries_port_and_reattaches_unreachable_adapter(self):
        handler = object.__new__(serve.Handler)
        handler._reply = lambda status, payload: (status, payload)
        old = serve._TERMINALS
        entry = {
            "pid": 7, "port": 456, "holder": "tmux", "name": "stray-token",
            "based": True, "spawned_at": 1, "terminal_id": "terminal::one",
            "holder_observed_alive": True,
        }
        recovered = {**entry, "pid": 99, "port": 789, "reattached": True}
        serve._TERMINALS = {"sid": entry}
        try:
            with mock.patch.object(serve, "_pid_alive", return_value=True), \
                 mock.patch.object(serve, "_port_listening",
                                   return_value=False) as port_probe, \
                 mock.patch.object(serve, "_holder_session_alive",
                                   return_value=True), \
                 mock.patch.object(serve, "_terminal_holder",
                                   return_value="tmux"), \
                 mock.patch.object(serve, "_stop_terminal_adapter",
                                   return_value=True) as stopped, \
                 mock.patch.object(serve, "_spawn_holder_adapter",
                                   return_value=recovered) as spawn, \
                 mock.patch.object(serve, "_persist_terminal_registry"), \
                 mock.patch.object(serve, "_control_terminal_observed"):
                status, payload = handler._open_terminal(
                    "sid", {"sid": "sid"}, "/opt/ttyd",
                )
        finally:
            serve._TERMINALS = old
        self.assertEqual(status, 200)
        self.assertTrue(payload["reattached"])
        port_probe.assert_called_once_with(456)
        stopped.assert_called_once_with(
            "sid", entry, reason="holder adapter reattach")
        spawn.assert_called_once_with("/opt/ttyd", "sid", entry)

    def test_dead_adapter_with_live_holder_is_reattached_without_resume(self):
        handler = object.__new__(serve.Handler)
        handler._reply = lambda status, payload: (status, payload)
        old = serve._TERMINALS
        entry = {
            "pid": 0, "port": 456, "holder": "tmux", "name": "stray-token",
            "based": True, "spawned_at": 1, "terminal_id": "terminal::one",
        }
        recovered = {**entry, "pid": 99, "port": 789, "reattached": True}
        serve._TERMINALS = {"sid": entry}
        try:
            with mock.patch.object(serve, "_pid_alive", return_value=False), \
                 mock.patch.object(serve, "_holder_session_alive", return_value=True), \
                 mock.patch.object(serve, "_terminal_holder", return_value="tmux"), \
                 mock.patch.object(serve, "_spawn_holder_adapter",
                                   return_value=recovered) as spawn, \
                 mock.patch.object(serve, "_persist_terminal_registry"), \
                 mock.patch.object(serve, "_control_terminal_observed"):
                status, payload = handler._open_terminal(
                    "sid", {"sid": "sid"}, "/opt/ttyd",
                )
        finally:
            serve._TERMINALS = old
        assert status == 200
        assert payload["reattached"] is True
        spawn.assert_called_once_with("/opt/ttyd", "sid", entry)

    def test_reaper_retains_holder_identity_when_only_ttyd_dies(self):
        old = serve._TERMINALS
        entry = {
            "adapter_id": "adapter::dead",
            "pid": 7, "port": 456, "holder": "tmux", "name": "stray-token",
            "based": True, "spawned_at": 1, "terminal_id": "terminal::one",
        }
        serve._TERMINALS = {"sid": entry}
        try:
            with mock.patch.object(serve, "_pid_alive", return_value=False), \
                 mock.patch.object(serve, "_holder_session_alive", return_value=True), \
                 mock.patch.object(serve, "_terminal_holder", return_value="tmux"), \
                 mock.patch.object(serve, "_persist_terminal_registry"), \
                 mock.patch.object(serve, "_control_terminal_observed") as observed:
                assert serve._reap_dead_terminals() == 0
                retained = serve._TERMINALS["sid"]
        finally:
            serve._TERMINALS = old
        assert retained["name"] == "stray-token"
        assert retained["pid"] is None
        assert retained["port"] is None
        assert retained["adapter_id"] is None
        assert retained["last_adapter_id"] == "adapter::dead"
        assert retained["adapter_status"] == "disconnected"
        observed.assert_called_once()


class TestStableCardTerminalAdoption(unittest.TestCase):
    def test_session_alias_adopts_the_only_live_card_holder(self):
        old = serve._TERMINALS
        entry = {
            "card_id": "card::one", "holder_id": "holder::one",
            "holder": "tmux", "holder_namespace": "stray",
            "name": "stray-origin", "pid": 17, "port": 4321,
            "adapter_id": "adapter::one", "spawned_at": 1,
            "session_id": "sid-origin", "route_key": "sid-origin",
        }
        store = mock.Mock()
        store.resolve_card_id.return_value = "card::one"
        serve._TERMINALS = {"sid-origin": entry}
        try:
            with mock.patch.object(
                    serve, "_holder_session_alive", return_value=True), \
                 mock.patch.object(
                    serve, "_persist_terminal_registry", return_value=True) as save, \
                 mock.patch.object(serve, "_replace_terminal_tab_identity") as replace:
                adopted, conflict = serve._adopt_live_card_terminal(
                    "sid-resumed", store,
                )
        finally:
            result = dict(serve._TERMINALS)
            serve._TERMINALS = old

        self.assertIsNone(conflict)
        self.assertIs(adopted, entry)
        self.assertEqual(set(result), {"sid-resumed"})
        self.assertEqual(result["sid-resumed"]["session_id"], "sid-resumed")
        self.assertEqual(result["sid-resumed"]["route_key"], "sid-origin")
        save.assert_called_once()
        replace.assert_called_once_with("sid-origin", "sid-resumed")

    def test_two_live_card_holders_fail_closed_without_switching(self):
        old = serve._TERMINALS
        first = {
            "card_id": "card::one", "holder_id": "holder::one",
            "holder": "tmux", "name": "stray-first", "pid": 17,
        }
        second = {
            "card_id": "card::one", "holder_id": "holder::two",
            "holder": "tmux", "name": "stray-second", "pid": 18,
        }
        store = mock.Mock()
        store.resolve_card_id.return_value = "card::one"
        serve._TERMINALS = {"sid-first": first, "sid-second": second}
        try:
            with mock.patch.object(
                    serve, "_holder_session_alive", return_value=True), \
                 mock.patch.object(serve, "_persist_terminal_registry") as save:
                adopted, conflict = serve._adopt_live_card_terminal(
                    "sid-current", store,
                )
                result = dict(serve._TERMINALS)
        finally:
            serve._TERMINALS = old

        self.assertIsNone(adopted)
        self.assertEqual(conflict["error"], "duplicate_live_card_holders")
        self.assertEqual(set(result), {"sid-first", "sid-second"})
        save.assert_not_called()


class TestStableCardPhysicalResume(unittest.TestCase):
    def test_logical_route_resumes_the_physical_codex_rollout(self):
        handler = object.__new__(serve.Handler)
        handler._reply = lambda status, payload: (status, payload)
        captured = {}
        fake_agent = mock.Mock()
        fake_agent.name = "codex"
        fake_agent.launcher.return_value = "codex"
        fake_agent.resume_flags.side_effect = lambda sid: ["resume", sid]
        published = {
            "pid": 99, "port": 9001, "holder": None,
            "route_key": "sid-logical", "agent": "codex",
        }
        old = serve._TERMINALS
        serve._TERMINALS = {}
        try:
            with mock.patch.object(
                    serve, "_adopt_live_card_terminal",
                    return_value=(None, None)), \
                 mock.patch.object(serve, "_created", None), \
                 mock.patch.object(
                     serve, "_observe_terminal_chain",
                     return_value=serve._terminal_supervisor.Observation(
                         status=serve._terminal_supervisor.DEAD_ADAPTER,
                         adapter_alive=False, holder_alive=False, fresh=False,
                         adapter_compatible=False,
                     )), \
                 mock.patch.object(
                     serve, "_session_resume_target", return_value={
                         "sid": "sid-physical", "agent": "codex",
                         "path": "/tmp/physical-rollout.jsonl",
                     }), \
                 mock.patch.object(serve, "_resume_cwd_for", return_value="/repo") \
                         as cwd, \
                 mock.patch.object(
                     serve._agent, "agent_for_identity", return_value=fake_agent), \
                 mock.patch.object(serve, "_codex_config_provider", return_value="openai"), \
                 mock.patch.object(serve, "_terminal_card_identity", return_value={}), \
                 mock.patch.object(
                     serve, "_wrap_in_holder",
                     side_effect=lambda sid, inner: (
                         captured.update(route_sid=sid, inner=inner) or inner,
                         None,
                     )), \
                 mock.patch.object(serve, "_ttyd_patched_index", return_value=None), \
                 mock.patch.object(
                     serve, "_reserve_terminal_adapter", return_value={}), \
                 mock.patch.object(serve.subprocess, "Popen", return_value=mock.Mock()), \
                 mock.patch.object(
                     serve, "_publish_terminal_adapter", return_value=published), \
                 mock.patch.object(serve, "_control_terminal_observed"), \
                 mock.patch.object(serve, "_persist_terminal_registry"), \
                 mock.patch.object(serve.time, "sleep"):
                status, payload = handler._open_terminal(
                    "sid-logical", {"sid": "sid-logical"}, "/opt/ttyd",
                )
        finally:
            serve._TERMINALS = old

        self.assertEqual(status, 200)
        self.assertEqual(payload["mode"], "resume")
        self.assertEqual(captured["route_sid"], "sid-logical")
        self.assertIn("codex -c model_provider=openai resume sid-physical",
                      captured["inner"])
        self.assertNotIn("resume sid-logical", captured["inner"])
        cwd.assert_called_once_with("sid-physical")


class TestUnboundAttemptFailure(unittest.TestCase):
    def test_captured_codex_session_defers_false_failure_during_schema_mismatch(self):
        store = mock.Mock()
        store.bind_session.side_effect = RuntimeError("schema version mismatch")
        created = mock.Mock()
        created.load.return_value = {
            "new-card": {
                "sid": "real-codex-sid",
                "card_id": "card::one",
                "agent": "codex",
            },
        }
        with mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve, "_created", created), \
             mock.patch.object(serve, "_session_jsonl_exists") as transcript:
            serve._control_fail_unbound_attempt(
                "real-codex-sid",
                {"card_id": "card::one", "route_key": "new-card"},
                reason="dead_adapter",
            )

        store.bind_session.assert_called_once()
        store.advance_attempt.assert_not_called()
        transcript.assert_not_called()


class TestCapturedSessionInbox(unittest.TestCase):
    def test_historical_captured_sid_is_already_drained_after_rollover(self):
        store = mock.Mock()
        store.cards.return_value = [{
            "id": "card::one",
            "legacy_token": "new-card",
            "current_session_id": "sid-current",
        }]
        store.session_card_map.return_value = {
            "sid-origin": "card::one", "sid-current": "card::one",
        }
        created = mock.Mock()
        created.load.return_value = {
            "new-card": {
                "sid": "sid-origin", "card_id": "card::one",
                "agent": "codex",
            },
        }
        with mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve, "_created", created):
            assert serve._bind_captured_sessions() == []

        store.public_state.assert_not_called()
        store.bind_session.assert_not_called()

    def test_already_bound_session_skips_per_card_public_state(self):
        store = mock.Mock()
        store.cards.return_value = [{
            "id": "card::one",
            "legacy_token": "new-card",
            "current_session_id": "real-codex-sid",
        }]
        created = mock.Mock()
        created.load.return_value = {
            "new-card": {
                "sid": "real-codex-sid",
                "card_id": "card::one",
                "agent": "codex",
            },
        }
        with mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve, "_created", created), \
             mock.patch.object(serve, "_session_jsonl_exists") as transcript:
            assert serve._bind_captured_sessions() == []

        store.cards.assert_called_once_with(include_deleted=True)
        store.public_state.assert_not_called()
        store.bind_session.assert_not_called()
        transcript.assert_not_called()

    def test_running_server_binds_captured_codex_sid_with_its_own_store(self):
        store = mock.Mock()
        store.card_for_token.return_value = "card::one"
        store.public_state.return_value = {
            "card": {
                "id": "card::one", "agent": "codex",
                "current_session_id": None,
            },
            "attempt": {
                "token": "new-card", "generation": 4,
            },
        }
        created = mock.Mock()
        created.load.return_value = {
            "new-card": {
                "sid": "real-codex-sid",
                "card_id": "card::one",
                "agent": "codex",
            },
        }
        with mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve, "_created", created), \
             mock.patch.object(serve, "_session_jsonl_exists") as transcript:
            assert serve._bind_captured_sessions() == [
                ("new-card", "real-codex-sid"),
            ]

        store.bind_session.assert_called_once_with(
            sid="real-codex-sid",
            agent="codex",
            source="startup",
            card_id="card::one",
            launch_token="new-card",
            expected_generation=4,
            event_id="compat-created-session::new-card::real-codex-sid",
        )
        transcript.assert_not_called()

    def test_preminted_claude_sid_waits_for_real_transcript(self):
        store = mock.Mock()
        created = mock.Mock()
        created.load.return_value = {
            "new-card": {
                "sid": "preminted-claude-sid",
                "card_id": "card::one",
                "agent": "claude",
            },
        }
        with mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve, "_created", created), \
             mock.patch.object(serve, "_session_jsonl_exists", return_value=False):
            assert serve._bind_captured_sessions() == []
        store.bind_session.assert_not_called()


class TestPendingCardProjection(unittest.TestCase):
    def test_bound_session_reuses_control_plane_start_fact(self):
        store = mock.Mock()
        store.cards.return_value = [{
            "id": "card::one",
            "current_session_id": "real-session",
            "work_state": "active",
            "attention_phase": "working",
        }]
        created = mock.Mock()
        created.load.return_value = {
            "new-card": {
                "sid": "real-session",
                "card_id": "card::one",
                "agent": "claude",
            },
        }
        created.merge_into_mindmap.return_value = (0, [])
        with mock.patch.object(serve, "_control_store", return_value=store), \
             mock.patch.object(serve, "_created", created), \
             mock.patch.object(serve, "_archived_sids") as archive_lookup, \
             mock.patch.object(serve, "_session_jsonl_exists") as transcript:
            assert serve._merge_pending_cards(
                {"workspaces": []}, archived_sids={"archived-session"},
            ) == 0

        transcript.assert_not_called()
        archive_lookup.assert_not_called()
        store.cards.assert_called_once_with(include_deleted=True)
        kwargs = created.merge_into_mindmap.call_args.kwargs
        assert kwargs["started_sids"] == {"real-session"}
        assert kwargs["archived_sids"] == {"archived-session"}


class TestTerminalSend(unittest.TestCase):
    def test_new_card_without_holder_is_still_retryably_starting(self):
        handler = object.__new__(serve.Handler)
        handler._reply = lambda status, payload: (status, payload)
        old = serve._TERMINALS
        serve._TERMINALS = {
            "new-card": {
                "holder": "tmux", "name": "stray-new", "agent": "codex",
                "new_card": True, "input_started": False,
            },
        }
        no_session = mock.Mock(returncode=1)
        try:
            with tempfile.TemporaryDirectory() as directory, \
                 mock.patch.object(serve, "CACHE_DIR", Path(directory)):
                serve._control_store().create_card(
                    idempotency_key="terminal-send-no-holder",
                    launch_token="new-card",
                )
                with mock.patch.object(serve.shutil, "which", return_value="/opt/tmux"), \
                     mock.patch.object(serve.subprocess, "run",
                                       return_value=no_session):
                    status, payload = handler._handle_send({
                        "sid": "new-card", "text": "first prompt",
                    })
        finally:
            serve._TERMINALS = old
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "agent_starting")
        self.assertTrue(payload["retryable"])

    def test_starting_agent_returns_retryable_conflict_without_sending_keys(self):
        handler = object.__new__(serve.Handler)
        handler._reply = lambda status, payload: (status, payload)
        old = serve._TERMINALS
        serve._TERMINALS = {
            "new-card": {
                "holder": "tmux", "name": "stray-new", "agent": "codex",
            },
        }
        has_session = mock.Mock(returncode=0)
        try:
            with tempfile.TemporaryDirectory() as directory, \
                 mock.patch.object(serve, "CACHE_DIR", Path(directory)):
                serve._control_store().create_card(
                    idempotency_key="terminal-send-starting",
                    launch_token="new-card",
                )
                with mock.patch.object(serve.shutil, "which", return_value="/opt/tmux"), \
                     mock.patch.object(serve.subprocess, "run",
                                       return_value=has_session) as run, \
                     mock.patch.object(serve, "_holder_agent_input_ready",
                                       return_value=False):
                    status, payload = handler._handle_send({
                        "sid": "new-card", "text": "first prompt",
                    })
        finally:
            serve._TERMINALS = old
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "agent_starting")
        self.assertTrue(payload["retryable"])
        self.assertEqual(run.call_count, 1)


class TestTerminalTabIntent(unittest.TestCase):
    def setUp(self):
        with serve._TERMINAL_TAB_INTENTS_LOCK:
            serve._TERMINAL_TAB_INTENTS.clear()
        self.tempdir = tempfile.TemporaryDirectory()
        self.cache = Path(self.tempdir.name)
        self.cache_patch = mock.patch.object(serve, "CACHE_DIR", self.cache)
        self.cache_patch.start()
        self.store = serve._control_store()

    def tearDown(self):
        self.cache_patch.stop()
        self.tempdir.cleanup()

    def card(self, identity):
        return self.store.create_card(
            idempotency_key="tab-" + identity,
            launch_token=identity,
            open_tab=False,
        )

    def test_liveness_never_forgets_tabs_only_explicit_close_does(self):
        for identity in ("a", "b", "c"):
            self.card(identity)
        serve._remember_terminal_tabs(["a", "b"], "b")
        serve._remember_terminal_tabs(["c"], "c")
        doc = serve._control_terminal_tabs_doc()
        self.assertEqual(doc["sids"], ["a", "b", "c"])
        self.assertEqual(doc["active"], "c")
        serve._forget_terminal_tab("b")
        self.assertEqual(serve._control_terminal_tabs_doc()["sids"], ["a", "c"])
        serve._forget_terminal_tab("c")
        doc = serve._control_terminal_tabs_doc()
        self.assertEqual(doc["sids"], ["a"])
        self.assertEqual(doc["active"], "a")
        self.assertFalse((self.cache / "terminal-tabs.json").exists())

    def test_refresh_restarts_holder_and_preserves_tab_intent(self):
        h = object.__new__(serve.Handler)
        h._reply = lambda status, payload: (status, payload)
        h._close_terminal = mock.Mock()
        h._open_terminal = mock.Mock(return_value=(200, {"url": "/term/card"}))
        with mock.patch.object(serve.shutil, "which", return_value="/opt/ttyd"), \
             mock.patch.object(serve, "_rekey_captured_terminals"), \
             mock.patch.object(serve, "_remember_terminal_tabs") as remember:
            result = h._handle_terminal_refresh({"sid": "card"})
        self.assertEqual(result, (200, {"url": "/term/card"}))
        h._close_terminal.assert_called_once_with("card", kill_holder=True)
        remember.assert_called_once_with(["card"], "card")
        h._open_terminal.assert_called_once_with("card", {"sid": "card", "refreshed": True}, "/opt/ttyd")

    def test_refresh_refuses_to_interrupt_an_open_turn(self):
        h = object.__new__(serve.Handler)
        h._reply = lambda status, payload: (status, payload)
        h._close_terminal = mock.Mock()
        h._open_terminal = mock.Mock()
        store = mock.Mock()
        store.resolve_card_id.return_value = "card::one"
        store.card.return_value = {
            "id": "card::one", "work_state": "active",
            "agent_activity": "needs_user",
            "turns": [{"id": "turn::permission", "finished_at": None}],
        }
        with mock.patch.object(serve.shutil, "which", return_value="/opt/ttyd"), \
             mock.patch.object(serve, "_rekey_captured_terminals"), \
             mock.patch.object(serve, "_control_store", return_value=store):
            status, payload = h._handle_terminal_refresh({"sid": "card"})
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "turn_running")
        self.assertEqual(payload["turn_id"], "turn::permission")
        h._close_terminal.assert_not_called()
        h._open_terminal.assert_not_called()

    def test_api_accepts_actions_not_stale_full_snapshots(self):
        self.card("kept")
        h = object.__new__(serve.Handler)
        h._reply = lambda status, payload: (status, payload)
        h._handle_terminal_tabs({"action": "open", "sid": "kept"})
        # A stale work surface may still hold this old array. It is a read,
        # never a union/replace command, so closed tabs cannot resurrect.
        h._handle_terminal_tabs({"sids": ["kept", "ghost"]})
        self.assertEqual(serve._control_terminal_tabs_doc()["sids"], ["kept"])
        h._handle_terminal_tabs({"action": "close", "sid": "kept"})
        self.assertEqual(serve._control_terminal_tabs_doc()["sids"], [])

    def test_newer_close_cannot_be_resurrected_by_late_cross_window_open(self):
        self.card("cockpit")
        h = object.__new__(serve.Handler)
        h._reply = lambda status, payload: (status, payload)
        h._handle_terminal_tabs({"action": "open", "sid": "cockpit", "issuedAt": 100})
        h._handle_terminal_tabs({"action": "close", "sid": "cockpit", "issuedAt": 300})
        # This request was created in another window before the click on ×, but
        # reached the threaded server afterwards.
        h._handle_terminal_tabs({"action": "activate", "sid": "cockpit", "issuedAt": 200})
        self.assertEqual(serve._control_terminal_tabs_doc()["sids"], [])
        h._handle_terminal_tabs({"action": "open", "sid": "cockpit", "issuedAt": 400})
        doc = serve._control_terminal_tabs_doc()
        self.assertEqual(doc["sids"], ["cockpit"])
        self.assertEqual(doc["active"], "cockpit")

    def test_legacy_unversioned_window_cannot_cross_a_versioned_close(self):
        self.card("cockpit")
        h = object.__new__(serve.Handler)
        h._reply = lambda status, payload: (status, payload)
        h._handle_terminal_tabs({"action": "open", "sid": "cockpit", "issuedAt": 100})
        h._handle_terminal_tabs({"action": "close", "sid": "cockpit", "issuedAt": 200})
        h._handle_terminal_tabs({"action": "activate", "sid": "cockpit"})
        self.assertEqual(serve._control_terminal_tabs_doc()["sids"], [])
        h._handle_terminal_tabs({"action": "open", "sid": "cockpit", "issuedAt": 300})
        self.assertEqual(serve._control_terminal_tabs_doc()["sids"], ["cockpit"])

    def test_late_terminal_close_does_not_kill_a_newer_reopen(self):
        self.card("card")
        h = object.__new__(serve.Handler)
        h._reply = lambda status, payload: (status, payload)
        h._close_terminal = mock.Mock()
        h._handle_terminal_tabs({"action": "close", "sid": "card", "issuedAt": 200})
        h._handle_terminal_tabs({"action": "open", "sid": "card", "issuedAt": 300})
        status, payload = h._handle_terminal_close({"sid": "card", "issuedAt": 200})
        self.assertEqual(status, 200)
        self.assertTrue(payload["stale"])
        h._close_terminal.assert_not_called()
        self.assertEqual(serve._control_terminal_tabs_doc()["sids"], ["card"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
