"""DD-035 S2 — live status refresh for external resources.

A collected MR/CR/issue/deployment carries only the status the AI read off the
*transcript*. The session ends, the status freezes, and the cockpit then shows
a stale `pending` for something that merged/closed days ago. This module refreshes
that status on demand / at low frequency from the platform's own CLI.

ARCHITECTURE — provider adapters, NOT a hard-wired a1 dependency
---------------------------------------------------------------
The engine (`collect_due` / `run_sweep`) is platform-agnostic: it knows nothing
about a1 or gh. It just asks each registered Provider "do you recognize this
resource's identity? then give me an argv to run and parse the output back to a
normalized status." Differences between platforms (a1's `state` vs gh's
`--json state` vs a 变更单's `CLOSED`) live entirely inside each Provider.

Providers self-disable when their CLI is absent (`shutil.which`), so a machine
without `a1` degrades gracefully — Aone resources just keep their session-text
status; nothing breaks. `gh` covers GitHub PR/issue for open-source users. New
platforms = a new ~50-line Provider, no engine change.

Pure + injectable: `run_sweep` takes an injected `run(argv)->stdout` and a
`which(cli)->bool`, so the whole thing unit-tests with zero subprocess / disk.

Resource `identity` (set by _resources.canonicalize, DD-035 S1) drives dispatch:
  codereview:<id>  change:<id>  workitem:<id>   (Aone, via a1)
  gh-pr:<id>       gh-issue:<id>                (GitHub, via gh)
"""
from __future__ import annotations

import json
import re

import _resources

# Statuses we never re-query: a merged/closed/released/etc. resource is settled.
# (Superset of classify.ARTIFACT_TERMINAL + 'live' — a successful deploy is done.)
REFRESH_TERMINAL = frozenset({
    "merged", "closed", "wontfix", "stale", "released",
    "rolled-back", "pushed", "live",
})


# --------------------------------------------------------------------------- #
# status normalization — platform-raw → the enums in summarize Rule 10
# --------------------------------------------------------------------------- #

def _norm_mr(raw: str) -> str:
    r = (raw or "").strip().lower()
    if r == "merged":
        return "merged"
    if r in ("closed", "abandoned"):
        return "closed"
    if r in ("opened", "open", "reopened", "under_review", "reviewing"):
        return "pending"
    if r in ("approved", "passed", "accepted"):
        return "approved"
    return "unknown"


def _norm_change(raw: str) -> str:
    """变更单 (a1 app cr) status → cr enum. Raw values are upper-case codes.
    NOTE: a1 returns terminal-done as `FINISH` (实测 2026-06-24,statusLabel 已完成),
    NOT `FINISHED` — an earlier off-by-the-ED gap defaulted completed CRs back to
    `pending`('待评审'). Keep both spellings + the obvious done/closed synonyms."""
    r = (raw or "").strip().upper()
    if not r:
        return "unknown"
    if r in ("CLOSED", "CLOSE", "CANCEL", "CANCELED", "CANCELLED", "ABANDONED", "INVALID"):
        return "closed"
    if r in ("PUBLISHED", "PUBLISH", "FINISH", "FINISHED", "DONE", "COMPLETE",
             "COMPLETED", "ONLINE", "RELEASED", "SUCCESS", "SUCCEED", "SUCCEEDED"):
        return "merged"
    if r in ("APPROVED", "PASS", "PASSED"):
        return "approved"
    return "pending"


def _norm_workitem(raw: str) -> str:
    """Work-item (req/bug/task) status → issue enum. Raw is a display label
    (often Chinese): 待处理/进行中/已完成/已关闭/不修复…"""
    r = (raw or "").strip()
    if not r:
        return "unknown"
    rl = r.lower()
    if any(k in r for k in ("不修复", "挂起", "暂不")) or "wontfix" in rl or "won't fix" in rl:
        return "wontfix"
    if any(k in r for k in ("完成", "关闭", "已解决", "解决", "上线")) \
            or any(k in rl for k in ("done", "closed", "resolved", "fixed")):
        return "closed"
    return "open"


def _norm_gh_pr(raw: str) -> str:
    return {"MERGED": "merged", "CLOSED": "closed", "OPEN": "pending"}.get(
        (raw or "").strip().upper(), "unknown")


def _norm_gh_issue(raw: str) -> str:
    return {"CLOSED": "closed", "OPEN": "open"}.get(
        (raw or "").strip().upper(), "unknown")


def _norm_deploy(raw: str) -> str:
    """发布单 / deploy-order status → deployment enum."""
    r = (raw or "").strip().upper()
    if r in ("SUCCESS", "SUCCEED", "SUCCEEDED", "FINISHED", "DONE", "PASS"):
        return "live"
    if r in ("ROLLBACK", "ROLLEDBACK", "ROLLED_BACK", "ROLLED-BACK"):
        return "rolled-back"
    if r in ("RUNNING", "DEPLOYING", "INIT", "WAITING", "PENDING", "EXECUTING"):
        return "pending"
    return "unknown"      # FAILED/ERROR/CANCELED → don't fake live or rolled-back


def _identity_class(artifact: dict) -> str:
    return ((artifact.get("identity") or "").split(":", 1)[0]).strip()


# --------------------------------------------------------------------------- #
# providers
# --------------------------------------------------------------------------- #

class AoneProvider:
    """Aone resources via the `a1` CLI. Verified paths (2026-06-12):
       codereview → a1 repo mr view · change → a1 app cr get ·
       workitem   → a1 project workitem get.
    publish/deploy-order status is deferred (no clean single-id query)."""
    name = "aone"
    cli = "a1"
    optional_followups = True
    # `publish` (发布单, identity publish:<app>:<flow>) is also queryable: its
    # deploy-order id is the artifact ref_id, app from the identity — verified
    # 2026-06-24 `a1 app deploy-order get <ref_id> --app <app>` → SUCCESS. Without
    # this it was never live-checked → stuck at session-text 'pending' → mislabeled.
    CLASSES = frozenset({"codereview", "change", "workitem", "deploy", "publish"})

    def match(self, artifact: dict) -> bool:
        return _identity_class(artifact) in self.CLASSES

    def plan(self, artifact: dict):
        cls = _identity_class(artifact)
        cid = (artifact.get("identity") or "").split(":", 1)[1] if ":" in (artifact.get("identity") or "") else ""
        if not cid:
            return None
        ctx = artifact.get("res_ctx") or {}
        if cls == "codereview":
            repo = ctx.get("repo")
            if not repo:
                return None                       # need group/repo for the MR view
            # `mr status` is the platform-owned merge-readiness summary for CI,
            # unresolved comments and approval.  Keep `view` beside it because
            # status is not the authority for title/url/lifecycle state.
            return [
                ["a1", "repo", "mr", "view", cid, "--ci",
                 "--repo", repo, "-f", "json"],
                ["a1", "repo", "mr", "status", cid,
                 "--repo", repo, "-f", "json"],
            ]
        if cls == "change":
            return ["a1", "app", "cr", "get", cid, "--format", "json"]
        if cls == "workitem":
            return ["a1", "project", "workitem", "get", cid, "--format", "json"]
        if cls == "deploy":
            app = ctx.get("app_id")
            if not app:
                return None               # no app_id → can't query; chip unchanged
            return ["a1", "app", "deploy-order", "get", cid,
                    "--app", str(app), "--format", "json"]
        if cls == "publish":
            # identity = publish:<app>:<flow>; the deploy-order id is the ref_id.
            parts = (artifact.get("identity") or "").split(":")
            app = (parts[1] if len(parts) > 1 else "") or ctx.get("app_id")
            order = str(artifact.get("ref_id") or "").strip()
            if not (app and order.isdigit()):
                return None
            return ["a1", "app", "deploy-order", "get", order,
                    "--app", str(app), "--format", "json"]
        return None

    def parse(self, artifact: dict, stdout: str) -> dict:
        cls = _identity_class(artifact)
        outputs = stdout if isinstance(stdout, list) else [stdout]
        data = json.loads(outputs[0])
        if cls == "codereview":
            mr = data.get("mergeRequest") if isinstance(data.get("mergeRequest"), dict) else data
            raw = mr.get("state") or ""
            status_data = {}
            if len(outputs) > 1:
                try:
                    parsed_status = json.loads(outputs[1])
                    status_data = parsed_status if isinstance(parsed_status, dict) else {}
                except (TypeError, json.JSONDecodeError):
                    # `view` remains the lifecycle authority when an older a1
                    # cannot return the optional merge-gate summary.
                    status_data = {}
            gates = _aone_mr_gates(status_data or data)
            task_ci = _aone_ci_tasks_gate(data)
            if task_ci is not None:
                gates["ci"] = task_ci
            return _result(
                _norm_mr(raw), raw,
                url=mr.get("detailUrl") or mr.get("webUrl"),
                title=mr.get("title"), gates=gates,
            )
        if cls == "change":
            raw = data.get("status") or ""
            label = data.get("statusLabel") or ""
            norm = _norm_change(raw)
            # belt-and-suspenders: an unknown CODE still maps right off the human
            # 中文 statusLabel (a1's CR status codes aren't fully enumerable).
            if norm == "pending" and label:
                if any(k in label for k in ("已完成", "完成", "已上线", "上线", "已发布", "发布成功")):
                    norm = "merged"
                elif any(k in label for k in ("已关闭", "关闭", "已取消", "取消", "作废", "失效")):
                    norm = "closed"
            return _result(norm, label or raw)
        if cls == "workitem":
            raw = _workitem_status_field(data)
            return _result(_norm_workitem(raw), raw,
                           url=data.get("url"), title=data.get("title"))
        if cls in ("deploy", "publish"):
            raw = data.get("status") or data.get("finalStatus") or data.get("briefStatus") or ""
            # a1 hands back a ready clickable deploy-order URL — store it verbatim,
            # so the dead grey chip becomes a real link (no hard-coded host in our code).
            return _result(_norm_deploy(raw), raw,
                           url=data.get("realDeployUrl"),
                           title=data.get("description") or data.get("pipelineName"))
        return {}


class GithubProvider:
    """GitHub PR/issue via the `gh` CLI — open-source users get live status with
    zero extra setup; same engine, different adapter."""
    name = "github"
    cli = "gh"
    CLASSES = frozenset({"gh-pr", "gh-issue"})

    def match(self, artifact: dict) -> bool:
        return _identity_class(artifact) in self.CLASSES

    def plan(self, artifact: dict):
        cls = _identity_class(artifact)
        cid = (artifact.get("identity") or "").split(":", 1)[1] if ":" in (artifact.get("identity") or "") else ""
        repo = (artifact.get("res_ctx") or {}).get("repo")
        if not cid or not repo:
            return None
        kind = "pr" if cls == "gh-pr" else "issue"
        fields = "state,url,title"
        if cls == "gh-pr":
            fields += ",statusCheckRollup,reviewDecision"
        return ["gh", kind, "view", cid, "--repo", repo,
                "--json", fields]

    def parse(self, artifact: dict, stdout: str) -> dict:
        cls = _identity_class(artifact)
        data = json.loads(stdout)
        raw = data.get("state") or ""
        norm = _norm_gh_pr(raw) if cls == "gh-pr" else _norm_gh_issue(raw)
        gates = _github_pr_gates(data) if cls == "gh-pr" else None
        return _result(
            norm, raw, url=data.get("url"), title=data.get("title"), gates=gates)


def default_providers() -> list:
    return [AoneProvider(), GithubProvider()]


def _result(status: str, raw: str, url: str = None, title: str = None,
            gates: dict | None = None) -> dict:
    out = {"status": status, "raw": raw}
    if url:
        out["url"] = url
    if title:
        out["title"] = title
    if gates:
        out["gates"] = gates
    return out


def _gate_state(raw, kind: str) -> str:
    value = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    if kind == "ci":
        if value in {"success", "succeeded", "passed", "pass", "completed", "green"}:
            return "passed"
        if value in {"failed", "failure", "error", "errored", "red", "blocked"}:
            return "failed"
        if value in {"running", "pending", "queued", "created", "in_progress", "waiting"}:
            return "running"
        if value in {"skipped", "waived", "ignored", "not_required"}:
            return "waived"
    elif kind == "review":
        if value in {"approved", "passed", "pass", "accepted", "satisfied"}:
            return "approved"
        if value in {"changes_requested", "rejected", "failed", "blocked"}:
            return "changes_requested"
        if value in {"pending", "waiting", "required", "review_required"}:
            return "pending"
        if value in {"waived", "not_required"}:
            return "waived"
    elif kind == "comments":
        if value in {"resolved", "closed", "passed", "pass", "satisfied"}:
            return "closed"
        if value in {"unresolved", "open", "failed", "blocked", "pending"}:
            return "open"
        if value in {"waived", "not_required"}:
            return "waived"
    return "unknown"


def _named_gate(data: dict, kind: str, aliases: tuple[str, ...]) -> dict:
    """Read only a Provider field explicitly named for this gate."""
    normalized_aliases = {
        re.sub(r"[^a-z0-9]", "", alias.lower()) for alias in aliases
    }
    raw = None
    for key in aliases:
        value = data.get(key)
        if value not in (None, ""):
            raw = value
            break
    if raw is None:
        for row in data.get("checks") or data.get("gates") or []:
            if not isinstance(row, dict):
                continue
            name = re.sub(
                r"[^a-z0-9]", "",
                str(row.get("name") or row.get("type") or "").lower(),
            )
            # A short alias such as `ci` must not accidentally match an
            # unrelated check named `mergeDecision`.  Gate projection accepts
            # an explicit Provider name only; unknown is safer than inference.
            if name not in normalized_aliases:
                continue
            raw = row
            break
    if raw is None:
        return {"state": "unknown"}
    if not isinstance(raw, dict):
        return {"state": _gate_state(raw, kind)}
    state_raw = next((
        raw.get(key) for key in ("state", "status", "result", "conclusion")
        if raw.get(key) not in (None, "")
    ), None)
    resolved = next((raw.get(key) for key in (
        "resolved", "resolvedCount", "resolved_count", "handled", "handledCount",
    ) if raw.get(key) is not None), None)
    total = next((raw.get(key) for key in (
        "total", "totalCount", "total_count", "count",
    ) if raw.get(key) is not None), None)
    unresolved = next((raw.get(key) for key in (
        "unresolved", "unresolvedCount", "unresolved_count", "openCount",
    ) if raw.get(key) is not None), None)
    state = _gate_state(state_raw, kind)
    try:
        unresolved_number = int(unresolved) if unresolved is not None else None
    except (TypeError, ValueError):
        unresolved_number = None
    if kind == "comments" and unresolved_number is not None:
        state = "open" if unresolved_number > 0 else "closed"
    out = {"state": state}
    for target, value in (("resolved", resolved), ("total", total)):
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number >= 0:
            out[target] = number
    summary = next((
        raw.get(key) for key in ("summary", "message", "label", "display")
        if raw.get(key) not in (None, "")
    ), None)
    if summary:
        out["summary"] = re.sub(r"\s+", " ", str(summary)).strip()[:80]
    elif "resolved" in out and "total" in out:
        out["summary"] = f"{out['resolved']} / {out['total']} 已处理"
    return out


def _aone_ci_tasks_gate(data: dict) -> dict | None:
    """Aggregate the real `a1 repo mr view --ci -f json` task rows.

    Aone returns CI details under `ciTasks[].state`, while `mr status` returns
    merge-readiness checks under a different boolean schema.  Prefer the task
    rows whenever they exist because they distinguish running from failed.
    """
    tasks = data.get("ciTasks") if isinstance(data, dict) else None
    if not isinstance(tasks, list) or not tasks:
        return None
    states = [
        _gate_state(row.get("state"), "ci")
        for row in tasks if isinstance(row, dict)
    ]
    if not states:
        return None
    counts = {state: states.count(state) for state in (
        "failed", "running", "passed", "waived", "unknown")}
    if counts["failed"]:
        state = "failed"
    elif counts["running"]:
        state = "running"
    elif counts["unknown"]:
        state = "unknown"
    elif counts["passed"]:
        state = "passed"
    else:
        state = "waived"
    labels = (
        ("failed", "失败"), ("running", "进行中"),
        ("passed", "通过"), ("waived", "跳过"), ("unknown", "未知"),
    )
    summary = " · ".join(
        f"{counts[key]} {label}" for key, label in labels if counts[key]
    )
    return {"state": state, "summary": summary}


def _aone_mr_gates(data: dict) -> dict:
    if not isinstance(data, dict):
        return {}
    return {
        "ci": _named_gate(data, "ci", (
            "ci", "ciStatus", "pipeline", "pipelineStatus", "buildStatus")),
        "review": _named_gate(data, "review", (
            "approval", "approvalStatus", "review", "reviewStatus")),
        "comments": _named_gate(data, "comments", (
            "comments", "commentStatus", "commentResolution")),
    }


def _github_pr_gates(data: dict) -> dict:
    checks = data.get("statusCheckRollup") or []
    states = []
    for row in checks:
        if not isinstance(row, dict):
            continue
        conclusion = row.get("conclusion")
        status = row.get("status")
        states.append(_gate_state(conclusion or status, "ci"))
    if not states:
        ci = {"state": "unknown"}
    elif "failed" in states:
        ci = {"state": "failed"}
    elif "running" in states or "unknown" in states:
        ci = {"state": "running"}
    elif all(state in {"passed", "waived"} for state in states):
        ci = {"state": "passed", "summary": f"{len(states)} / {len(states)} 通过"}
    else:
        ci = {"state": "unknown"}
    return {
        "ci": ci,
        "review": {"state": _gate_state(data.get("reviewDecision"), "review")},
        "comments": {"state": "unknown"},
    }


def _workitem_status_field(data: dict) -> str:
    """Pull the status value out of a1's workitem `fields` list."""
    for f in (data.get("fields") or []):
        if isinstance(f, dict) and f.get("identifier") == "status":
            return f.get("value") or ""
    return data.get("status") or ""


# --------------------------------------------------------------------------- #
# engine — what's due, and a sweep that runs the providers
# --------------------------------------------------------------------------- #

def _parse_iso(s: str) -> float:
    """Best-effort ISO8601 → epoch seconds; 0.0 if unparseable."""
    if not s or not isinstance(s, str):
        return 0.0
    t = s.strip().replace("Z", "+00:00")
    try:
        from datetime import datetime
        return datetime.fromisoformat(t).timestamp()
    except Exception:
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})", t)
        if m:
            try:
                from datetime import datetime
                return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).timestamp()
            except Exception:
                return 0.0
    return 0.0


def effective_status(artifact: dict, sidecar: dict) -> str:
    """The status we'd SHOW. The a1/gh CLI is the SINGLE SOURCE OF TRUTH for a
    resource's status — it queries the real MR/CR/发布单. So whenever we have a live
    CLI reading (no error), it wins, full stop; the artifact's own (session-text)
    status is ONLY a fallback for resources the CLI hasn't/can't check. We never let
    an AI-inferred session status override a real CLI reading — even a terminal one:
    if the session guessed 'merged' but the CLI says 'opened', the CLI is right (an
    MR can't un-merge). A stale CLI reading self-corrects on the next refresh (a
    non-terminal effective status keeps it in the refresh rotation). (用户 2026-07-01:
    有了 a1 CLI 就完全以 CLI 为准,不要 AI 猜测 MR 状态。)"""
    ident = artifact.get("identity") or ""
    ent = sidecar.get(ident) if ident else None
    live = ent.get("status") if (ent and not ent.get("error") and ent.get("status")) else None
    return live or (artifact.get("status") or "").strip().lower()


def _has_http_url(artifact: dict) -> bool:
    return (artifact.get("url") or "").strip().lower().startswith(("http://", "https://"))


ERROR_BACKOFF_SECONDS = {
    # Aone may briefly return 404 while its Code endpoint or repository binding
    # is converging.  Treat that like a transport failure, not a day-long
    # negative cache: an observed MR can become queryable again within minutes.
    "404": 300.0,
    "timeout": 300.0,
    "error": 900.0,
    # Re-running an unauthenticated CLI every poll cannot heal credentials and
    # only adds noise, so authentication failures retain the long backoff.
    "auth": 86400.0,
}


def artifact_due(artifact: dict, sidecar: dict, now_ts: float,
                 ttl_sec: float = 1800.0,
                 error_backoff_sec: float | None = None) -> bool:
    """Is this artifact worth a live query right now?
      · must have a canonical identity (else no provider can dispatch),
      · a NON-terminal status → refresh on TTL (status may have moved),
      · a terminal status → settled, but still query ONCE if it has no clickable
        URL yet (e.g. a 发布单 captured as a bare id) — the query backfills the URL
        so the dead grey chip becomes a link. After that one fetch, never again.
    """
    ident = (artifact.get("identity") or "").strip()
    if not ident:
        return False
    terminal = effective_status(artifact, sidecar) in REFRESH_TERMINAL
    ent = sidecar.get(ident)
    if not ent:
        # first fetch: do it if status could still move, OR we lack a URL to link to.
        return (not terminal) or (not _has_http_url(artifact))
    age = now_ts - _parse_iso(ent.get("fetched_at") or "")
    if ent.get("error"):
        backoff = error_backoff_sec
        if backoff is None:
            backoff = ERROR_BACKOFF_SECONDS.get(
                str(ent.get("error") or "").strip().lower(),
                ERROR_BACKOFF_SECONDS["error"],
            )
        return age >= backoff
    if terminal:
        return False               # settled and already fetched once → done
    return age >= ttl_sec


def card_active(init: dict, now_ts: float, active_days: float = 7.0) -> bool:
    """Skip dead cards — only refresh resources on cards touched recently."""
    la = _parse_iso(init.get("last_activity_at") or "")
    if not la:
        return True                                # unknown → don't exclude
    return (now_ts - la) <= active_days * 86400.0


def collect_due(mindmap: dict, sidecar: dict, now_ts: float,
                ttl_sec: float = 1800.0, active_days: float = 7.0) -> list:
    """Walk the dashboard → [(init, artifact)] due for a live refresh."""
    out = []
    for w in (mindmap.get("workspaces") or []):
        for init in (w.get("initiatives") or []):
            if not card_active(init, now_ts, active_days):
                continue
            for a in (init.get("artifacts") or []):
                if artifact_due(a, sidecar, now_ts, ttl_sec):
                    out.append((init, a))
    return out


def run_sweep(artifacts: list, providers: list, run, now_iso: str,
              sidecar: dict, which=None, budget: int = 12) -> list:
    """Refresh up to `budget` artifacts. Mutates `sidecar` in place; returns a
    list of transition events {identity, type, title, prev, status, raw} for the
    ones whose status actually CHANGED (feeds S4's attention events).

    Injected seams (so this is pure-testable):
      run(argv)   -> stdout str (raises on failure)
      which(cli)  -> bool (provider availability); default: all available
    """
    if which is None:
        which = lambda _cli: True
    avail = {p.name: which(p.cli) for p in providers}
    events = []
    done = 0
    for art in artifacts:
        if done >= budget:
            break
        prov = next((p for p in providers if p.match(art) and avail.get(p.name)), None)
        if prov is None:
            continue
        argv = prov.plan(art)
        if not argv:
            continue
        ident = art.get("identity") or ""
        # baseline for "did it change": the last live value if we have one, else
        # the artifact's session-text status — so a first sweep that finds the
        # session was stale (pending → merged/closed) still emits a transition.
        prev = ((sidecar.get(ident) or {}).get("status")
                or (art.get("status") or "").strip().lower() or None)
        done += 1
        try:
            if argv and isinstance(argv[0], (list, tuple)):
                outputs = []
                for index, command in enumerate(argv):
                    try:
                        outputs.append(run(command))
                    except Exception:
                        if index == 0 or not getattr(
                                prov, "optional_followups", False):
                            raise
                        outputs.append("{}")
            else:
                outputs = run(argv)
            out = prov.parse(art, outputs)
        except Exception as e:                      # noqa: BLE001 — record, don't crash sweep
            ent = dict(sidecar.get(ident) or {})
            ent["error"] = _classify_error(e)
            ent["fetched_at"] = now_iso
            sidecar[ident] = ent
            continue
        if not out.get("status"):
            continue
        ent = {"status": out["status"], "raw": out.get("raw") or "",
               "fetched_at": now_iso, "error": None, "provider": prov.name}
        if out.get("url"):
            ent["url"] = out["url"]
        if out.get("title"):
            ent["title"] = out["title"]
        if out.get("gates"):
            ent["gates"] = out["gates"]
        if prev:
            ent["prev_status"] = prev
        sidecar[ident] = ent
        if prev and prev != out["status"]:
            events.append({
                "identity": ident, "type": (art.get("type") or ""),
                "ref_id": str(art.get("ref_id") or ""),
                "title": (art.get("title") or art.get("ref_id") or ""),
                "prev": prev, "status": out["status"], "raw": ent["raw"],
                "at": now_iso,
            })
    return events


# --------------------------------------------------------------------------- #
# DD-035 S4 — attention coupling
# --------------------------------------------------------------------------- #

# Transitions that should RAISE the card's attention band to needs_you:
#   approved   → a reviewer passed your CR/MR; it's now on you to merge.
#   rolled-back → a deploy reverted; something's wrong, look now.
# Everything else (merged/closed/live/…) is informational — show, don't promote.
ATTENTION_TRANSITIONS = frozenset({"approved", "rolled-back"})


def transition_kind(status: str) -> str:
    """'action' (raise band) | 'info' (just surface). Drives S4's band promotion
    and the cockpit event-row colour."""
    return "action" if (status or "").strip().lower() in ATTENTION_TRANSITIONS else "info"


def is_attention_transition(ev: dict) -> bool:
    return bool(ev) and not ev.get("acked") and \
        (ev.get("status") or "").strip().lower() in ATTENTION_TRANSITIONS


def merge_events(ledger: dict, events: list) -> dict:
    """Fold freshly-swept transition events into the persistent ledger (keyed by
    identity, latest transition wins, unacked). Returns the ledger (mutated)."""
    if not isinstance(ledger, dict):
        ledger = {}
    for ev in (events or []):
        ident = ev.get("identity")
        if not ident:
            continue
        ledger[ident] = {
            "type": ev.get("type") or "", "ref_id": ev.get("ref_id") or "",
            "title": ev.get("title") or "",
            "prev": ev.get("prev") or "", "status": ev.get("status") or "",
            "at": ev.get("at") or "", "acked": False,
            "kind": transition_kind(ev.get("status")),
        }
    return ledger


def attach_events(mindmap: dict, ledger: dict) -> int:
    """Hang each card's UNACKED transition events off init['resource_events'],
    matched by the identities of that card's artifacts. Returns count attached."""
    if not mindmap or not ledger:
        return 0
    n = 0
    for w in (mindmap.get("workspaces") or []):
        for init in (w.get("initiatives") or []):
            idents = {a.get("identity") for a in (init.get("artifacts") or [])
                      if a.get("identity")}
            evs = [dict(ledger[i], identity=i) for i in idents
                   if i in ledger and not ledger[i].get("acked")]
            if evs:
                evs.sort(key=lambda e: (0 if e.get("kind") == "action" else 1,
                                        _neg_at(e.get("at"))))
                init["resource_events"] = evs
                n += len(evs)
    return n


def _neg_at(at: str):
    return -_parse_iso(at)


def _classify_error(e: Exception) -> str:
    s = str(e).lower()
    if "404" in s or "not_found" in s or "not found" in s:
        return "404"
    if "auth" in s or "login" in s or "401" in s or "403" in s or "credential" in s:
        return "auth"
    if "timeout" in s or "timed out" in s:
        return "timeout"
    return "error"


def apply_status(mindmap: dict, sidecar: dict) -> int:
    """Overlay sidecar live status onto artifacts (render time). Sets
    `status` (live wins over session text), `status_source`, `status_fetched_at`,
    and fills `url`/`title` when missing. A provider's real title also replaces
    the mechanical ``MR 123`` fallback, but never a Layer-1/user title. Returns
    count overlaid."""
    n = 0
    for w in (mindmap.get("workspaces") or []):
        for init in (w.get("initiatives") or []):
            for a in (init.get("artifacts") or []):
                ident = a.get("identity") or ""
                ent = sidecar.get(ident) if ident else None
                if not ent:
                    continue
                if ent.get("error") and not ent.get("status"):
                    a["status_source"] = "session"
                    a["status_error"] = ent["error"]
                    continue
                if ent.get("status"):
                    # a1/gh CLI is the single source of truth — the live reading
                    # always wins over AI-inferred session text (mirror
                    # effective_status). (用户 2026-07-01:完全以 CLI 为准。)
                    a["status"] = ent["status"]
                    a["status_source"] = ent.get("provider") or "live"
                    if ent.get("fetched_at"):
                        a["status_fetched_at"] = ent["fetched_at"]
                    if ent.get("prev_status"):
                        a["status_prev"] = ent["prev_status"]
                    if ent.get("error"):
                        a["status_error"] = ent["error"]
                    if ent.get("url") and not (a.get("url") or "").startswith("http"):
                        a["url"] = ent["url"]
                    if ent.get("title") and (not (a.get("title") or "").strip()
                                               or _resources.is_placeholder_title(a)):
                        a["title"] = ent["title"]
                    if isinstance(ent.get("gates"), dict):
                        a["gates"] = ent["gates"]
                    n += 1
    return n
