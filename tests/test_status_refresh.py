"""DD-035 S2 test: live status refresh engine + providers (pure, injected run).
Run: python3 tests/test_status_refresh.py
JSON shapes below are REAL a1 / gh outputs captured 2026-06-12 and 2026-08-31.
"""
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
import _status_refresh as S  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

NOW = "2026-06-12T00:00:00Z"


def iso_at(ts: float) -> str:
    """epoch seconds → the Z-suffixed ISO that _parse_iso round-trips."""
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

# --- real platform JSON shapes ----------------------------------------------
MR_JSON = json.dumps({"mergeRequest": {
    "id": 27800001, "state": "merged", "title": "feat: FQCN 查询",
    "detailUrl": "https://code.example.com/group/repo/codereview/27800001"}})
AONE_MR_VIEW_CI_JSON = json.dumps({
    "mergeRequest": {
        "id": 29641397, "state": "opened", "title": "fix: cleanup handlers",
        "detailUrl": "https://code.example.com/group/repo/codereview/29641397",
    },
    "ciTasks": [
        {"id": 899332049, "name": "端到端测试", "state": "success"},
        {"id": 899298718, "name": "Java单元测试", "state": "success"},
        {"id": 899295858, "name": "config-client Java单元测试", "state": "skipped"},
    ],
})
AONE_MR_STATUS_JSON = json.dumps({
    "mrId": 29641397,
    "checks": [
        {"checkType": "changed_file", "checkResult": True},
        {"checkType": "test", "checkResult": True},
        {"checkType": "discussion", "checkResult": True},
        {"checkType": "approver_number", "checkResult": False},
        {"checkType": "code_owner", "checkResult": False},
    ],
    "readyToMerge": False,
})
CR_JSON = json.dumps({"crId": 34600001, "status": "CLOSED", "creator": "x"})
WORKITEM_JSON = json.dumps({"id": "83100001", "title": "预发域名绑定",
    "url": "https://project.example.com/v2/project/1/task/83100001",
    "fields": [{"identifier": "workitemType", "value": "任务"},
               {"identifier": "status", "value": "待处理"}]})
GH_PR_JSON = json.dumps({"state": "OPEN", "title": "fix x",
    "url": "https://github.com/o/r/pull/42", "reviewDecision": "APPROVED",
    "statusCheckRollup": [
        {"status": "COMPLETED", "conclusion": "SUCCESS"},
        {"status": "COMPLETED", "conclusion": "SUCCESS"},
    ]})


def _art(identity, type_, status="pending", ctx=None, **kw):
    a = {"identity": identity, "type": type_, "status": status}
    if ctx:
        a["res_ctx"] = ctx
    a.update(kw)
    return a


# --- normalization ----------------------------------------------------------

def test_normalizers():
    assert S._norm_mr("merged") == "merged"
    assert S._norm_mr("opened") == "pending"
    assert S._norm_mr("closed") == "closed"
    assert S._norm_change("CLOSED") == "closed"
    assert S._norm_change("DEV") == "pending"
    assert S._norm_change("PUBLISHED") == "merged"
    assert S._norm_workitem("待处理") == "open"
    assert S._norm_workitem("已完成") == "closed"
    assert S._norm_workitem("不修复") == "wontfix"
    assert S._norm_gh_pr("MERGED") == "merged" and S._norm_gh_pr("OPEN") == "pending"
    assert S._norm_gh_issue("CLOSED") == "closed" and S._norm_gh_issue("OPEN") == "open"
    assert S._norm_deploy("SUCCESS") == "live" and S._norm_deploy("RUNNING") == "pending"
    assert S._norm_deploy("ROLLBACK") == "rolled-back" and S._norm_deploy("FAILED") == "unknown"


DEPLOY_JSON = json.dumps({"deployOrderId": 155000003, "status": "SUCCESS",
    "description": "hsfops 日常发布单", "pipelineName": "日常",
    "realDeployUrl": "https://cd.example.com/ec/app/12345/deploy/order?id=155000003&envId=1111111"})


def test_deploy_provider_plan_and_parse_fills_url():
    p = S.AoneProvider()
    a = _art("deploy:155000003", "deployment", ctx={"app_id": "12345"})
    assert p.match(a)
    assert p.plan(a) == ["a1", "app", "deploy-order", "get", "155000003",
                         "--app", "12345", "--format", "json"]
    r = p.parse(a, DEPLOY_JSON)
    assert r["status"] == "live"                       # SUCCESS → live (terminal)
    assert r["url"].startswith("https://") and "deploy/order" in r["url"]
    # no app_id → can't query → None (degrade, chip stays as-is)
    assert p.plan(_art("deploy:155000003", "deployment")) is None


# --- AoneProvider -----------------------------------------------------------

def test_aone_plan_codereview_needs_repo():
    p = S.AoneProvider()
    a = _art("codereview:27800001", "mr", ctx={"repo": "group/repo"})
    assert p.match(a)
    assert p.plan(a) == [
        ["a1", "repo", "mr", "view", "27800001", "--ci",
         "--repo", "group/repo", "-f", "json"],
        ["a1", "repo", "mr", "status", "27800001",
         "--repo", "group/repo", "-f", "json"],
    ]
    # no repo ctx → can't build the MR view → None (degrade, don't guess)
    assert p.plan(_art("codereview:27800001", "mr")) is None


def test_aone_plan_change_and_workitem():
    p = S.AoneProvider()
    assert p.plan(_art("change:34600001", "cr")) == \
        ["a1", "app", "cr", "get", "34600001", "--format", "json"]
    assert p.plan(_art("workitem:83100001", "issue")) == \
        ["a1", "project", "workitem", "get", "83100001", "--format", "json"]
    # publish IS handled now (用户 2026-06-24): live-checked via its ref_id as a
    # deploy-order. It matches, but needs a ref_id to build the query.
    assert p.match(_art("publish:12345:1", "deployment")) is True
    assert p.plan(_art("publish:12345:1", "deployment")) is None   # no ref_id → skip


def test_aone_parse_real_shapes():
    p = S.AoneProvider()
    r = p.parse(_art("codereview:27800001", "mr"), MR_JSON)
    assert r["status"] == "merged" and r["title"] == "feat: FQCN 查询"
    assert r["url"].endswith("/codereview/27800001")
    r = p.parse(_art("change:34600001", "cr"), CR_JSON)
    assert r["status"] == "closed" and r["raw"] == "CLOSED"
    r = p.parse(_art("workitem:83100001", "issue"), WORKITEM_JSON)
    assert r["status"] == "open" and r["raw"] == "待处理"
    assert r["url"].endswith("/task/83100001")


# --- GithubProvider ---------------------------------------------------------

def test_github_provider():
    p = S.GithubProvider()
    a = _art("gh-pr:42", "pr", ctx={"repo": "o/r"})
    assert p.match(a)
    assert p.plan(a) == ["gh", "pr", "view", "42", "--repo", "o/r",
                         "--json", "state,url,title,statusCheckRollup,reviewDecision"]
    r = p.parse(a, GH_PR_JSON)
    assert r["status"] == "pending" and r["url"].endswith("/pull/42")
    assert r["gates"] == {
        "ci": {"state": "passed", "summary": "2 / 2 通过"},
        "review": {"state": "approved"},
        "comments": {"state": "unknown"},
    }
    assert p.plan(_art("gh-pr:42", "pr")) is None        # needs repo


def test_aone_status_projects_only_explicit_gate_fields():
    provider = S.AoneProvider()
    status_json = json.dumps({
        "ci": {"status": "RUNNING", "summary": "2 / 3 通过"},
        "approval": {"status": "APPROVED", "summary": "已批准"},
        "comments": {
            "status": "UNRESOLVED", "resolvedCount": 4, "totalCount": 5,
        },
    })
    result = provider.parse(
        _art("codereview:27800001", "mr"), [MR_JSON, status_json])
    assert result["gates"] == {
        "ci": {"state": "running", "summary": "2 / 3 通过"},
        "review": {"state": "approved", "summary": "已批准"},
        "comments": {
            "state": "open", "resolved": 4, "total": 5,
            "summary": "4 / 5 已处理",
        },
    }


def test_aone_projects_real_ci_tasks_despite_boolean_status_shape():
    result = S.AoneProvider().parse(
        _art("codereview:29641397", "mr"),
        [AONE_MR_VIEW_CI_JSON, AONE_MR_STATUS_JSON],
    )
    assert result["gates"] == {
        "ci": {"state": "passed", "summary": "2 通过 · 1 跳过"},
        "review": {"state": "unknown"},
        "comments": {"state": "unknown"},
    }


def test_aone_ci_task_aggregate_preserves_failure_and_running_states():
    assert S._aone_ci_tasks_gate({"ciTasks": [
        {"state": "success"}, {"state": "running"},
    ]}) == {"state": "running", "summary": "1 进行中 · 1 通过"}
    assert S._aone_ci_tasks_gate({"ciTasks": [
        {"state": "success"}, {"state": "running"}, {"state": "failed"},
    ]}) == {
        "state": "failed", "summary": "1 失败 · 1 进行中 · 1 通过",
    }


def test_gate_list_does_not_treat_substring_as_explicit_identity():
    assert S._named_gate({
        "checks": [{"name": "mergeDecision", "status": "SUCCESS"}],
    }, "ci", ("ci", "ciStatus")) == {"state": "unknown"}


def test_aone_gate_followup_failure_keeps_view_status():
    artifact = _art(
        "codereview:27800001", "mr", ctx={"repo": "group/repo"})

    def run(argv):
        if "view" in argv:
            return MR_JSON
        raise RuntimeError("older a1 has no status command")

    sidecar = {}
    events = S.run_sweep(
        [artifact], [S.AoneProvider()], run, NOW, sidecar, budget=4)

    assert len(events) == 1 and events[0]["status"] == "merged"
    assert sidecar["codereview:27800001"]["status"] == "merged"
    assert sidecar["codereview:27800001"]["gates"] == {
        "ci": {"state": "unknown"},
        "review": {"state": "unknown"},
        "comments": {"state": "unknown"},
    }


# --- effective_status precedence: a1 CLI is the single source of truth ------
# (用户 2026-07-01:有了 a1 CLI 就完全以 CLI 为准,不要 AI 猜测 MR 状态。)

def test_cli_reading_always_wins_over_session_text():
    # The live CLI reading wins over the AI-inferred session text, ALWAYS — even
    # when the CLI says non-terminal and the session guessed 'merged'. An MR can't
    # un-merge, so a live 'pending' means the session guess was wrong; a stale CLI
    # reading self-corrects on the next refresh (never overridden by AI text).
    art = {"identity": "codereview:1", "status": "merged"}
    side = {"codereview:1": {"status": "pending", "provider": "aone"}}
    assert S.effective_status(art, side) == "pending"


def test_live_still_wins_when_it_advances_the_status():
    # session-text stale 'pending', live caught the merge → live (merged) wins.
    art = {"identity": "codereview:1", "status": "pending"}
    side = {"codereview:1": {"status": "merged"}}
    assert S.effective_status(art, side) == "merged"


def test_terminal_regression_is_respected():
    # a deploy that was 'live' then rolled back: live sidecar terminal wins.
    art = {"identity": "deploy:1", "status": "live"}
    side = {"deploy:1": {"status": "rolled-back"}}
    assert S.effective_status(art, side) == "rolled-back"


def test_apply_status_uses_cli_not_session_text():
    # 用户 2026-07-01: session-text guessed 'merged' but the CLI says 'pending';
    # apply_status must render the CLI value with a non-session source.
    art = {"identity": "codereview:2", "status": "merged"}
    side = {"codereview:2": {"status": "pending", "provider": "aone",
                             "fetched_at": "2026-07-01T07:02:24Z"}}
    mm = {"workspaces": [{"initiatives": [{"artifacts": [dict(art)]}]}]}
    S.apply_status(mm, side)
    a = mm["workspaces"][0]["initiatives"][0]["artifacts"][0]
    assert a["status"] == "pending"
    assert a["status_source"] == "aone"


# --- due logic --------------------------------------------------------------

def test_artifact_due_terminal_and_ttl():
    now = 1_000_000.0
    # terminal effective status WITH a url → settled, never query
    assert S.artifact_due(_art("change:1", "cr", status="closed",
                               url="https://x/cr/1"), {}, now) is False
    # non-terminal, never fetched → due
    assert S.artifact_due(_art("change:2", "cr"), {}, now) is True
    # no identity → can't dispatch → not due
    assert S.artifact_due({"type": "cr", "ref_id": "9"}, {}, now) is False
    # fetched recently (within ttl) → not due
    sc = {"change:3": {"status": "pending", "fetched_at": iso_at(now)}}
    assert S.artifact_due(_art("change:3", "cr"), sc, now + 60, ttl_sec=1800) is False
    assert S.artifact_due(_art("change:3", "cr"), sc, now + 3600, ttl_sec=1800) is True


def test_artifact_due_terminal_urlless_fetches_once_for_link():
    now = 1_000_000.0
    # terminal status BUT no clickable url (a bare 发布单) → query once for the URL
    a = _art("deploy:155000003", "deployment", status="rolled-back", ctx={"app_id": "12345"})
    assert S.artifact_due(a, {}, now) is True
    # terminal WITH a url → settled, don't query
    b = _art("deploy:1", "deployment", status="live", url="https://x/deploy/order?id=1")
    assert S.artifact_due(b, {}, now) is False
    # once fetched (sidecar entry exists), a terminal one is never re-queried
    sc = {"deploy:155000003": {"status": "live", "url": "https://x/order?id=9",
                               "fetched_at": iso_at(now)}}
    a2 = _art("deploy:155000003", "deployment", status="live", ctx={"app_id": "12345"})
    assert S.artifact_due(a2, sc, now + 99999) is False


def test_artifact_due_error_backoff():
    now = 1_000_000.0
    artifact = _art("change:4", "cr")

    # Transient provider/transport failures recover quickly enough for the
    # foreground or board poll to repair an Unknown gate without user action.
    for error in ("404", "timeout"):
        sc = {"change:4": {
            "status": None, "error": error, "fetched_at": iso_at(now),
        }}
        assert S.artifact_due(artifact, sc, now + 299) is False
        assert S.artifact_due(artifact, sc, now + 300) is True

    sc = {"change:4": {
        "status": None, "error": "error", "fetched_at": iso_at(now),
    }}
    assert S.artifact_due(artifact, sc, now + 899) is False
    assert S.artifact_due(artifact, sc, now + 900) is True

    # Credentials need user repair, so auth failures remain a long-backoff
    # condition instead of invoking a1 on every resource sweep.
    sc = {"change:4": {
        "status": None, "error": "auth", "fetched_at": iso_at(now),
    }}
    assert S.artifact_due(artifact, sc, now + 3600) is False
    assert S.artifact_due(artifact, sc, now + 86400) is True

    # Callers/tests may still impose one explicit policy for every error.
    sc["change:4"]["error"] = "404"
    assert S.artifact_due(
        artifact, sc, now + 3600, error_backoff_sec=86400) is False
    assert S.artifact_due(
        artifact, sc, now + 90000, error_backoff_sec=86400) is True


def test_effective_status_live_wins():
    a = _art("change:5", "cr", status="pending")
    assert S.effective_status(a, {}) == "pending"
    assert S.effective_status(a, {"change:5": {"status": "closed"}}) == "closed"
    # an errored sidecar entry falls back to the artifact's own status
    assert S.effective_status(a, {"change:5": {"status": None, "error": "auth"}}) == "pending"


# --- sweep ------------------------------------------------------------------

def test_run_sweep_records_and_emits_transition():
    arts = [_art("codereview:1", "mr", ctx={"repo": "g/r"}, title="MR one")]
    sidecar = {"codereview:1": {"status": "pending", "fetched_at": "2026-06-01T00:00:00Z"}}
    events = S.run_sweep(
        arts, S.default_providers(),
        run=lambda argv: MR_JSON if "view" in argv else json.dumps({}),
        now_iso=NOW, sidecar=sidecar)
    assert sidecar["codereview:1"]["status"] == "merged"
    assert sidecar["codereview:1"]["provider"] == "aone"
    assert len(events) == 1 and events[0]["prev"] == "pending" and events[0]["status"] == "merged"


def test_run_sweep_no_transition_when_unchanged():
    arts = [_art("change:1", "cr")]
    sidecar = {"change:1": {"status": "closed"}}   # but it's terminal so won't even run...
    # use a fresh non-terminal prior to force a run that lands on same value
    sidecar = {"change:1": {"status": "pending"}}
    events = S.run_sweep(arts, S.default_providers(),
                         run=lambda argv: json.dumps({"status": "DEV"}),
                         now_iso=NOW, sidecar=sidecar)
    assert sidecar["change:1"]["status"] == "pending"
    assert events == []        # pending → pending is not a transition


def test_run_sweep_error_recorded_not_raised():
    def boom(argv):
        raise RuntimeError("a1-server error 404 Not Found")
    arts = [_art("change:1", "cr")]
    sidecar = {}
    events = S.run_sweep(arts, S.default_providers(), run=boom, now_iso=NOW, sidecar=sidecar)
    assert events == []
    assert sidecar["change:1"]["error"] == "404"
    assert sidecar["change:1"]["fetched_at"] == NOW


def test_run_sweep_budget_and_which_gating():
    arts = [_art(f"change:{i}", "cr") for i in range(5)]
    sidecar = {}
    calls = []
    def run(argv):
        calls.append(argv); return json.dumps({"status": "DEV"})
    S.run_sweep(arts, S.default_providers(), run=run, now_iso=NOW,
                sidecar=sidecar, budget=2)
    assert len(calls) == 2               # budget cap respected
    # gh disabled → gh resources are skipped entirely
    calls.clear()
    gh_arts = [_art("gh-pr:1", "pr", ctx={"repo": "o/r"})]
    S.run_sweep(gh_arts, S.default_providers(), run=run, now_iso=NOW,
                sidecar={}, which=lambda cli: cli != "gh")
    assert calls == []


def test_collect_due_skips_dead_cards():
    now = 2_000_000_000.0
    fresh = iso_at(now - 3600)          # an hour ago
    old = iso_at(now - 40 * 86400)      # 40 days ago
    mm = {"workspaces": [{"initiatives": [
        {"last_activity_at": fresh, "artifacts": [_art("change:1", "cr")]},
        {"last_activity_at": old, "artifacts": [_art("change:2", "cr")]},
    ]}]}
    due = S.collect_due(mm, {}, now, active_days=7)
    idents = [a.get("identity") for _, a in due]
    assert idents == ["change:1"]    # the ancient card's resource is skipped


def test_apply_status_overlay():
    mm = {"workspaces": [{"initiatives": [{"artifacts": [
        _art("codereview:1", "mr", status="pending", title="keep me"),
        _art("change:2", "cr", status="pending"),
    ]}]}]}
    sidecar = {
        "codereview:1": {"status": "merged", "provider": "aone",
                         "fetched_at": NOW, "prev_status": "pending",
                         "title": "ignored because artifact has one"},
        "change:2": {"status": None, "error": "auth"},
    }
    n = S.apply_status(mm, sidecar)
    arts = mm["workspaces"][0]["initiatives"][0]["artifacts"]
    assert n == 1
    assert arts[0]["status"] == "merged" and arts[0]["status_source"] == "aone"
    assert arts[0]["status_prev"] == "pending" and arts[0]["title"] == "keep me"
    assert arts[1]["status"] == "pending" and arts[1]["status_source"] == "session"
    assert arts[1]["status_error"] == "auth"


def test_apply_status_replaces_only_mechanical_resource_title():
    generic = _art("codereview:1", "mr", status="pending", title="MR 1")
    generic["ref_id"] = "1"
    human = _art("codereview:2", "mr", status="pending", title="Layer-1 概述")
    human["ref_id"] = "2"
    mm = {"workspaces": [{"initiatives": [{"artifacts": [generic, human]}]}]}
    sidecar = {
        "codereview:1": {"status": "pending", "provider": "aone", "title": "真实 MR 标题"},
        "codereview:2": {"status": "pending", "provider": "aone", "title": "平台标题"},
    }
    S.apply_status(mm, sidecar)
    arts = mm["workspaces"][0]["initiatives"][0]["artifacts"]
    assert arts[0]["title"] == "真实 MR 标题"
    assert arts[1]["title"] == "Layer-1 概述"


# --- S4: transition events + attention coupling -----------------------------

def test_transition_kind_and_attention():
    assert S.transition_kind("approved") == "action"
    assert S.transition_kind("rolled-back") == "action"
    assert S.transition_kind("merged") == "info"
    assert S.transition_kind("closed") == "info"
    assert S.is_attention_transition({"status": "approved"}) is True
    assert S.is_attention_transition({"status": "merged"}) is False
    assert S.is_attention_transition({"status": "approved", "acked": True}) is False


def test_sweep_emits_event_on_first_fetch_when_session_was_stale():
    # sidecar empty → baseline is the artifact's session status (pending). Live
    # says merged → that's a real transition the user should see.
    arts = [_art("codereview:9", "mr", status="pending", ctx={"repo": "g/r"})]
    sidecar = {}
    events = S.run_sweep(
        arts, S.default_providers(),
        run=lambda argv: MR_JSON if "view" in argv else json.dumps({}),
        now_iso=NOW, sidecar=sidecar)
    assert len(events) == 1 and events[0]["prev"] == "pending" and events[0]["status"] == "merged"


def test_merge_events_and_attach():
    ledger = {}
    ledger = S.merge_events(ledger, [
        {"identity": "codereview:1", "type": "mr", "ref_id": "1",
         "prev": "pending", "status": "approved", "at": NOW},
        {"identity": "change:2", "type": "cr", "ref_id": "2",
         "prev": "pending", "status": "merged", "at": NOW},
    ])
    assert ledger["codereview:1"]["kind"] == "action"   # approved raises attention
    assert ledger["change:2"]["kind"] == "info"
    mm = {"workspaces": [{"initiatives": [
        {"id": "c1", "artifacts": [_art("codereview:1", "mr"), _art("change:2", "cr")]},
        {"id": "c2", "artifacts": [_art("codereview:99", "mr")]},
    ]}]}
    n = S.attach_events(mm, ledger)
    inits = mm["workspaces"][0]["initiatives"]
    assert n == 2
    # action event sorts before info within the card
    assert inits[0]["resource_events"][0]["status"] == "approved"
    assert "resource_events" not in inits[1]            # no matching identity


def test_attach_events_skips_acked():
    ledger = {"codereview:1": {"status": "approved", "kind": "action", "acked": True}}
    mm = {"workspaces": [{"initiatives": [
        {"id": "c1", "artifacts": [_art("codereview:1", "mr")]}]}]}
    assert S.attach_events(mm, ledger) == 0


# --- 用户 2026-06-24: CR/DP status bugs -------------------------------------

def test_norm_change_finish_is_done():
    # a1 returns terminal-done as FINISH (NOT FINISHED). The off-by-the-ED gap
    # defaulted completed CRs to 'pending' → mislabeled '待评审'.
    assert S._norm_change("FINISH") == "merged"
    assert S._norm_change("FINISHED") == "merged"
    assert S._norm_change("PUBLISHED") == "merged"
    assert S._norm_change("CLOSED") == "closed"
    assert S._norm_change("CANCEL") == "closed"
    assert S._norm_change("APPROVED") == "approved"
    assert S._norm_change("REVIEWING") == "pending"      # genuinely still pending


def test_change_parse_falls_back_to_chinese_label():
    # an unrecognised CODE must still resolve off the 中文 statusLabel
    out = S.AoneProvider().parse(_art("change:34600099", "cr"),
                                 json.dumps({"status": "WEIRD", "statusLabel": "已完成"}))
    assert out["status"] == "merged"


def test_publish_class_is_live_checkable():
    # publish:<app>:<flow> deploys were never live-checked (class not in CLASSES)
    # → stuck 'pending' → mislabeled '待评审'. Now queried via ref_id as a
    # deploy-order; SUCCESS → 'live' (已发布).
    p = S.AoneProvider()
    art = {"type": "deployment", "ref_id": "34533466",
           "identity": "publish:23182:53131", "res_ctx": {"app_id": "23182"}}
    assert p.match(art) is True
    assert p.plan(art) == ["a1", "app", "deploy-order", "get", "34533466",
                           "--app", "23182", "--format", "json"]
    assert p.parse(art, json.dumps({"status": "SUCCESS"}))["status"] == "live"


def test_publish_without_ref_id_is_skipped():
    art = {"type": "deployment", "ref_id": "", "identity": "publish:23182:53131"}
    assert S.AoneProvider().plan(art) is None


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in fns:
        try:
            fn(); print(f"  ok   {fn.__name__}")
        except Exception as e:
            failed += 1; print(f"  FAIL {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
