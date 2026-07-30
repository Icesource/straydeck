import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "cost_alarm_test", REPO / "bin" / "_cost_alarm.py",
)
cost_alarm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cost_alarm)


def _entry(at, cost, layer="summary"):
    return json.dumps({
        "at": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cost_usd": cost,
        "layer": layer,
    })


def test_snapshot_reuses_parse_until_ledger_revision_changes(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    ledger = tmp_path / "cost_log.jsonl"
    ledger.write_text("\n".join([
        _entry(now - timedelta(seconds=10), 0.25),
        _entry(now - timedelta(days=1), 9.00),
    ]) + "\n")
    monkeypatch.setattr(cost_alarm, "COST_LOG", ledger)
    cost_alarm._LOG_CACHE.update(signature=None, day=None)
    original_parse = cost_alarm._read_today_costs
    parse_calls = []

    def counting_parse(day):
        parse_calls.append(day)
        return original_parse(day)

    monkeypatch.setattr(cost_alarm, "_read_today_costs", counting_parse)
    first = cost_alarm.snapshot()
    assert first["today"]["calls"] == 1
    assert first["today"]["cost"] == 0.25
    assert first["window"]["calls"] == 1
    assert len(parse_calls) == 1

    second = cost_alarm.snapshot()
    assert second["today"] == first["today"]
    assert len(parse_calls) == 1

    with ledger.open("a") as target:
        target.write(_entry(now, 0.50, "resource") + "\n")
    third = cost_alarm.snapshot()
    assert third["today"]["calls"] == 2
    assert third["today"]["cost"] == 0.75
    assert len(parse_calls) == 2


def test_window_cutoff_is_recomputed_from_cached_entries(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    ledger = tmp_path / "cost_log.jsonl"
    ledger.write_text(_entry(now - timedelta(seconds=2), 0.25) + "\n")
    monkeypatch.setattr(cost_alarm, "COST_LOG", ledger)
    monkeypatch.setenv("CLAUDE_WORKTREE_RATE_WINDOW_S", "1")
    cost_alarm._LOG_CACHE.update(signature=None, day=None)

    snapshot = cost_alarm.snapshot()
    assert snapshot["today"]["calls"] == 1
    assert snapshot["window"]["calls"] == 0
