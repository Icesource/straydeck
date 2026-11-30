#!/usr/bin/env python3
"""Timed PTY output independent of browser visibility/timer throttling."""
import sys
import threading
import time


def stream():
    for index in range(120):
        text = '开发验证中文排版 example/path/code.java ' * 6
        sys.stdout.write(f'\r\n{text} BG_{index}')
        sys.stdout.flush()
        time.sleep(0.035)
    sys.stdout.write('\r\nBACKGROUND_END\r\n')
    sys.stdout.flush()


print('STRAY_BENCH_READY', flush=True)
for line in sys.stdin:
    command = line.strip()
    if command == 'STREAM':
        threading.Thread(target=stream, daemon=True).start()
    else:
        print(f'\r\nSTRAY_BENCH_UNKNOWN {command}', flush=True)
