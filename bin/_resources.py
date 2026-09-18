"""DD-026: mechanical URL resolution for collected resources.

An internal MR/CR/issue is identified by a `ref_id` whose full URL is structurally
derivable. Layer-1 (summarize) often captures the ref_id but NOT the url — the url
only appears in earlier turns or in bash *output*, both outside summarize's
last-N-turns / no-tool-result window. So a real MR shows as a dead grey chip.

We resolve it mechanically, two layers (exact wins, reconstruct is fallback):
  1. backfill    — the exact url DID appear somewhere in the session jsonl → harvest it
  2. reconstruct — build it from the session repo's git remote + the ref_id grammar
                   (this is the 内网生态 moat: Agent View can't build an Aone link
                   from repo+id; we can).

Pure + injectable so it unit-tests without serve.py / git / disk.
"""
import re
from urllib.parse import parse_qs, urlsplit

# URL shapes whose trailing numeric id IS the resource ref_id. Order = priority
# within one mention; finditer order means a LATER (more recent) mention wins.
_URL_REF_PATTERNS = [
    re.compile(r"https?://[^\s\"'<>)\]]+/codereview/(\d+)"),
    re.compile(r"https?://[^\s\"'<>)\]]+/bug/(\d+)"),
    re.compile(r"https?://[^\s\"'<>)\]]+/req/(\d+)"),
    re.compile(r"https?://[^\s\"'<>)\]]+/issues?/(\d+)"),
]

# 代码评审/codereview = mr/pr. NOT `cr`: "CR" is ambiguous — Code Review (git) vs
# 变更单/Change Request (Aone). Here `cr` ALWAYS means 变更单 (a1 app cr), so it must
# NOT get a reconstructed /codereview/ URL (that mis-typed a finished 变更单 as an
# mw-cli code review → queried wrong → stuck '待评审'). 用户 2026-06-24.
_CODEREVIEW_TYPES = {"mr", "pr"}

_HTTP_URL_RE = re.compile(r"https?://[^\s\"'<>)\]]+")
_TYPE_TITLES = {"mr": "MR", "pr": "PR", "cr": "CR", "issue": "ISSUE",
                "deployment": "DEPLOY"}


def build_url_index(text):
    """Scan transcript text once → {ref_id: full_url}, last mention wins. {} if empty."""
    idx = {}
    if not text:
        return idx
    for pat in _URL_REF_PATTERNS:
        for m in pat.finditer(text):
            idx[m.group(1)] = m.group(0)
    return idx


def web_base_from_remote(remote):
    """git remote url → https web base, '' if unrecognized.
        git@host:group/repo.git        → https://host/group/repo
        https://[user@]host/grp/repo.git → https://host/grp/repo
    """
    if not remote:
        return ""
    remote = remote.strip()
    m = re.match(r"git@([^:]+):(.+?)(?:\.git)?/?$", remote)
    if m:
        return f"https://{m.group(1)}/{m.group(2)}"
    m = re.match(r"https?://(?:[^@/]+@)?([^/]+)/(.+?)(?:\.git)?/?$", remote)
    if m:
        return f"https://{m.group(1)}/{m.group(2)}"
    return ""


def reconstruct_url(art_type, ref_id, remote):
    """Build a codereview URL from the repo remote + ref_id, for mr/cr/pr only.
    '' for types whose grammar needs info we lack (aone issue needs a project id).
    A reconstructed url CAN 404 for a cross-repo MR — callers prefer backfill first."""
    t = (art_type or "").strip().lower()
    ref = str(ref_id or "").strip()
    if t not in _CODEREVIEW_TYPES or not ref.isdigit():
        return ""
    # 可疑小号不反向重构:真实全局 codereview/CR 号是大数(实测均 8 位)。仓库内
    # MR iid(如 `!289`)是小号,拼成 `/codereview/289` 必 404、且常与真 CR 重复
    # (用户实测)。只信任 transcript 直接出现的完整 URL(harvest);小号宁可无链接,
    # 不瞎拼。阈值 7 位(≥100万)——真号远超,小 iid 远低。
    if len(ref) < 7:
        return ""
    base = web_base_from_remote(remote)
    return f"{base}/codereview/{ref}" if base else ""


# ---------------------------------------------------------------------------
# DD-035 S1 — canonical type + identity from URL grammar.
#
# Problem: the AI overloads `type`. A code-review URL (`/codereview/<id>`) and a
# 变更单 URL (`/cr/app/<app>/<id>`) both arrive as `cr`; the SAME 变更单 shows up
# once as `cr` and once as `deployment` — so the (type, ref_id) dedup key splits
# them. But the resource's real KIND is uniquely determined by its URL path, not
# by the AI's guess. So we derive it mechanically (DD-033: what grammar can decide,
# don't ask the AI).
#
# Vocabulary matches the platform's own CLI (a1): a "代码评审 / codereview" IS a
# merge request (`a1 repo mr`), a "变更单" is a change request (`a1 app cr`).
#   codereview  →  type `mr`     (a1 repo mr view)
#   变更单/cr    →  type `cr`     (a1 app cr get)
#   publish      →  type `deployment`
#   workitem     →  type `issue`  (req/bug/task/story/workitem)
#   github pull  →  type `pr`     ·  github issue → `issue`
#
# HOST-AGNOSTIC by rule (DD-035 desensitization): we match on PATH/QUERY grammar
# only — no internal domains in code. github.com is the one public host we name.
#
# Each artifact gets a stable `identity` = "<platform_class>:<id>" used as the
# dedup key (collapses the cr/deployment split), plus `res_ctx` (repo / app_id /
# project_id / subkind) so S2's status-refresh provider knows what to query.


def canonical_from_url(url):
    """URL → (platform_class, canonical_type, canonical_id, ctx) or None.

    Pure, host-agnostic: only the path/query shape is matched. Order = most
    specific first. `ctx` carries the bits S2 needs to query live status.
    """
    if not isinstance(url, str):
        return None
    u = url.strip()
    if not (u.startswith("http://") or u.startswith("https://")):
        return None
    # CI runs share the code host with MRs, but are independent resources.
    # Parse the path/query separately so a nested URL cannot supply the shape.
    try:
        parts = urlsplit(u)
    except ValueError:
        return None
    m = re.fullmatch(r"/([^/\s]+(?:/[^/\s]+)+)/ci/jobs/?", parts.path)
    if m and parts.netloc:
        query = parse_qs(parts.query, keep_blank_values=True)
        runs = query.get("pipelineRunId", [])
        if len(runs) == 1 and re.fullmatch(r"[0-9]+", runs[0]):
            repo, run = m.group(1), runs[0]
            ctx = {"repo": repo, "run_id": run}
            pipelines = query.get("pipelineId", [])
            if len(pipelines) == 1 and re.fullmatch(r"[0-9]+", pipelines[0]):
                ctx["pipeline_id"] = pipelines[0]
            return ("ci-run", "ci", f"{parts.netloc.lower()}/{repo}/{run}", ctx)
        return None
    # GitHub (public host, named explicitly) ----------------------------------
    m = re.search(r"github\.com/([^/\s]+/[^/\s]+?)(?:\.git)?/pull/(\d+)", u)
    if m:
        return ("gh-pr", "pr", m.group(2), {"repo": m.group(1)})
    m = re.search(r"github\.com/([^/\s]+/[^/\s]+?)(?:\.git)?/issues/(\d+)", u)
    if m:
        return ("gh-issue", "issue", m.group(2), {"repo": m.group(1)})
    # 代码评审 / codereview = merge request ------------------------------------
    m = re.search(r"/([^/\s]+/[^/\s]+)/codereview/(\d+)", u)
    if m:
        return ("codereview", "mr", m.group(2), {"repo": m.group(1)})
    # GitLab-style merge request ----------------------------------------------
    m = re.search(r"/([^\s?#]+?)/-/merge_requests/(\d+)", u)
    if m:
        return ("gl-mr", "mr", m.group(2), {"repo": m.group(1)})
    # 变更单 / change request --------------------------------------------------
    m = re.search(r"/cr/app/(\d+)/(\d+)", u)
    if m:
        return ("change", "cr", m.group(2), {"app_id": m.group(1)})
    # publish flow = deployment ------------------------------------------------
    m = re.search(r"/publish/app/(\d+)", u)
    if m:
        app = m.group(1)
        fm = re.search(r"[?&]flowId=(\d+)", u)
        flow = fm.group(1) if fm else ""
        cid = f"{app}:{flow}" if flow else app
        ctx = {"app_id": app}
        if flow:
            ctx["flow_id"] = flow
        return ("publish", "deployment", cid, ctx)
    # work item: 需求/缺陷/任务 (req/bug/task/story/workitem) + the generic
    # `/issue/<id>` short link. The SAME work item is often linked both ways
    # (`…/issue/<id>` and `…/bug/<id>`) — mapping both onto identity
    # `workitem:<id>` is what collapses the duplicate chip. (github issues are
    # `/issues/<id>` plural + matched earlier, so no collision with `/issue/`.)
    m = re.search(r"/(req|bug|task|story|workitem|issue)/(\d+)", u)
    if m:
        ctx = {"subkind": m.group(1)}
        pm = re.search(r"/project/(\d+)", u)
        if pm:
            ctx["project_id"] = pm.group(1)
        return ("workitem", "issue", m.group(2), ctx)
    return None


def harvest_artifacts(text, mentioned_at=""):
    """Collect recognized resource URLs from caller-selected message text."""
    found = {}
    for m in _HTTP_URL_RE.finditer(text or ""):
        url = m.group(0).rstrip(".,;:!?，。；：！？")
        parsed = canonical_from_url(url)
        if not parsed:
            continue
        pclass, typ, cid, ctx = parsed
        ref = ctx.get("run_id", cid)
        art = {
            "type": typ,
            "ref_id": ref,
            "title": f"{_TYPE_TITLES.get(typ, typ.upper())} {ref}",
            "url": url,
            "identity": f"{pclass}:{cid}",
            "res_ctx": ctx,
            "url_source": "harvested",
        }
        if mentioned_at:
            art["last_mentioned_at"] = mentioned_at
        found[art["identity"]] = art
    return list(found.values())


def is_placeholder_title(artifact):
    """True for the mechanical fallback title (for example ``MR 123``)."""
    typ = (artifact.get("type") or "").strip().lower()
    ref = str(artifact.get("ref_id") or "").strip()
    title = (artifact.get("title") or "").strip()
    return bool(ref and title == f"{_TYPE_TITLES.get(typ, typ.upper())} {ref}")


def canonicalize(artifact):
    """Mutate one artifact in place: set canonical `type`, `identity`, `res_ctx`
    from its URL grammar. Returns True if anything changed.

    No-op when there's no http url to anchor on — we keep the AI's `type` and
    set no identity (the (type, ref_id) fallback key still applies). Idempotent:
    safe to call at both assemble time and render time.
    """
    if not isinstance(artifact, dict):
        return False
    parsed = canonical_from_url(artifact.get("url") or "")
    if not parsed:
        # Fallback: a bare 发布单 / deploy-order — the AI caught the deploy-order
        # id (type=deployment) but no URL (it only ever appeared in bash output).
        # Give it a stable identity so S2 can fetch BOTH its status AND its real
        # clickable URL via `a1 app deploy-order get` (app_id added by
        # link_deploy_app_ids from a sibling on the same card).
        t = (artifact.get("type") or "").strip().lower()
        ref = str(artifact.get("ref_id") or "").strip()
        if t == "deployment" and ref.isdigit() and len(ref) >= 5:
            if artifact.get("identity") != f"deploy:{ref}":
                artifact["identity"] = f"deploy:{ref}"
                return True
        # a bare 变更单 (type `cr`, no URL): identity `change:<ref>` so S2 queries
        # `a1 app cr get <ref>` (needs no URL / app_id). Without this it fell through
        # to a reconstructed /codereview/ URL and was queried as a code review.
        # 8-digit global CR ids; guard ≥7 to skip small in-repo iids.
        if t == "cr" and ref.isdigit() and len(ref) >= 7:
            if artifact.get("identity") != f"change:{ref}":
                artifact["identity"] = f"change:{ref}"
                return True
        return False
    pclass, ctype, cid, ctx = parsed
    changed = False
    identity = f"{pclass}:{cid}"
    if artifact.get("identity") != identity:
        artifact["identity"] = identity
        changed = True
    if ctype and artifact.get("type") != ctype:
        artifact["type"] = ctype
        changed = True
    cur_ctx = artifact.get("res_ctx") if isinstance(artifact.get("res_ctx"), dict) else {}
    merged_ctx = dict(cur_ctx)
    for k, v in ctx.items():
        if v and merged_ctx.get(k) != v:
            merged_ctx[k] = v
    if merged_ctx != cur_ctx:
        artifact["res_ctx"] = merged_ctx
        changed = True
    return changed


def canonicalize_all(artifacts):
    """Canonicalize every artifact in a list (in place). Returns count changed."""
    if not artifacts:
        return 0
    n = sum(1 for a in artifacts if canonicalize(a))
    link_deploy_app_ids(artifacts)
    return n


def link_deploy_app_ids(artifacts):
    """Per-card pass: give bare deploy-order artifacts (identity `deploy:<id>`,
    no app_id) the card's app_id, borrowed from a sibling artifact's res_ctx
    (a publish/change link carries it) — so S2 can run
    `a1 app deploy-order get <id> --app <appId>`. Only when the card has a single
    unambiguous app_id; otherwise leave them (graceful: provider returns None →
    chip stays as-is, no wrong guess). Returns count linked."""
    app_ids = {(a.get("res_ctx") or {}).get("app_id")
               for a in artifacts
               if isinstance(a, dict) and (a.get("res_ctx") or {}).get("app_id")}
    app_ids.discard(None)
    if len(app_ids) != 1:
        return 0
    app = next(iter(app_ids))
    n = 0
    for a in artifacts:
        if not isinstance(a, dict) or not (a.get("identity") or "").startswith("deploy:"):
            continue
        ctx = a.get("res_ctx") if isinstance(a.get("res_ctx"), dict) else {}
        if not ctx.get("app_id"):
            ctx = dict(ctx)
            ctx["app_id"] = app
            a["res_ctx"] = ctx
            n += 1
    return n


def identity_key(artifact):
    """The dedup identity for an artifact: canonical `identity` if grammar gave
    one, else the legacy (type, ref_id) / url / (type, title) fallback. Keeps
    no-url artifacts behaving exactly as before."""
    if not isinstance(artifact, dict):
        return None
    ident = (artifact.get("identity") or "").strip()
    if ident:
        return "id::" + ident
    typ = (artifact.get("type") or "").strip().lower()
    ref = str(artifact.get("ref_id") or "").strip()
    if typ and ref:
        return f"tid::{typ}::{ref}"
    url = (artifact.get("url") or "").strip()
    if url.startswith("http://") or url.startswith("https://"):
        return "url::" + url
    title = (artifact.get("title") or "").strip()
    if typ and title:
        return f"tid::{typ}::{title}"
    return None


def resolve_urls(artifacts, jsonl_text="", remote="", reconstruct=True):
    """Fill missing http urls on artifacts IN PLACE. Returns count filled.
    Tags each with url_source = 'harvested' (exact) | 'reconstructed' (from repo)."""
    if not artifacts:
        return 0
    idx = build_url_index(jsonl_text)
    n = 0
    for a in artifacts:
        if not isinstance(a, dict):
            continue
        u = (a.get("url") or "").strip()
        if u.startswith("http://") or u.startswith("https://"):
            continue
        ref = str(a.get("ref_id") or "").strip()
        if not ref:
            continue
        url, src = idx.get(ref), "harvested"
        if not url and reconstruct:
            url, src = reconstruct_url(a.get("type"), ref, remote) or None, "reconstructed"
        if url:
            a["url"] = url
            a["url_source"] = src
            n += 1
    return n
