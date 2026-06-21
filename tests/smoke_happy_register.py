"""DD-041 slice 4 — READ-ONLY real-happy smoke. Validates the riskiest new piece
(parse `happy daemon list` + map claude-sid → happySessionId via the live
process's `--resume <sid>` cmdline) against the ACTUAL running Happy daemon.

Read-only: it never spawns or stops anything — so it can't disturb your real
sessions. The full spawn→register→stop→cleanup lifecycle (`_happy_register_one`)
uses only primitives already confirmed end-to-end; exercise it by pressing
「📲 注册活跃卡片到 Happy」 in the cockpit on a machine with Happy installed.

Run:  python3 tests/smoke_happy_register.py
Needs: Happy installed + at least one live happy session started with --resume
(otherwise it just reports 0 mapped, which is still a pass for the parser).
"""
import importlib.util
import os
import re
import shutil
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
_spec = importlib.util.spec_from_file_location("serve", os.path.join(REPO, "bin", "serve.py"))
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


def _ensure_happy_on_path():
    """serve._happy_cli runs `bash -lc happy`; if a non-login shell can't see
    nvm-managed happy, fall back to invoking the resolved binary directly so the
    smoke still runs locally."""
    rc, _, _ = serve._happy_cli(["--version"], timeout=10)
    if rc == 0:
        return
    cand = shutil.which("happy")
    if not cand:
        for v in sorted((os.path.expanduser("~/.nvm/versions/node"),)):
            import glob
            hits = glob.glob(os.path.join(v, "*/bin/happy"))
            if hits:
                cand = hits[-1]
                break
    if not cand:
        print("SKIP: happy not found on PATH"); sys.exit(0)
    real = os.path.realpath(cand)
    node = shutil.which("node") or os.path.join(os.path.dirname(cand), "node")

    def _cli(args, timeout=20.0):
        try:
            p = subprocess.run([node, real, *args], capture_output=True, text=True, timeout=timeout)
            return p.returncode, p.stdout, p.stderr
        except Exception as e:
            return 1, "", str(e)
    serve._happy_cli = _cli


def main():
    _ensure_happy_on_path()
    sess = serve._happy_daemon_sessions()
    print(f"parsed {len(sess)} live sessions from `happy daemon list`")
    mapped = ok = 0
    for s in sess:
        cl = serve._pid_cmdline(s.get("pid"))
        m = re.search(r"--(?:resume|session-id)\s+(\S+)", cl)
        if not m:
            continue
        mapped += 1
        sid = m.group(1)
        hid = serve._happy_hid_for_sid(sid)
        good = hid == s.get("happySessionId")
        ok += good
        print(f"  sid {sid[:20]}… -> hid {hid}  {'MATCH' if good else 'MISMATCH'}")
    assert serve._happy_hid_for_sid("00000000-dead-beef-0000-000000000000") is None
    if mapped and ok != mapped:
        print(f"FAIL: {ok}/{mapped} mapped correctly"); sys.exit(1)
    print(f"OK: parser fine; {ok}/{mapped} --resume sessions round-tripped; "
          f"unmatched sid -> None")


if __name__ == "__main__":
    main()
