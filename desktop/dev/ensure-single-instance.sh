#!/usr/bin/env bash
# Source from every desktop launcher before building or starting anything.
# The Rust binary owns the race-proof flock; this is the friendly early error
# that tells a human which existing shell would otherwise make a second island.

_stray_desktop_namespace="${STRAY_DESKTOP_INSTANCE:-prod}"
if [ "${STRAY_DESKTOP_ALLOW_MULTIPLE:-0}" != "1" ] \
  && [ "$_stray_desktop_namespace" = "prod" ]; then
  _stray_desktop_pids="$(pgrep -x stray-desktop 2>/dev/null || true)"
  if [ -n "$_stray_desktop_pids" ]; then
    echo "✗ 已有 claude-stray 桌面壳在运行(PID: $(echo "$_stray_desktop_pids" | tr '\n' ' ' | sed 's/ $//'))。" >&2
    echo "  为避免多个子卡各起一份,本次启动已取消。请使用现有实例。" >&2
    echo "  隔离 UI 调试请设置独立 STRAY_DESKTOP_INSTANCE；不要绕过生产角色锁。" >&2
    exit 1
  fi
fi
