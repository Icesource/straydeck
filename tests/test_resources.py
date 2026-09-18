"""DD-026 test: mechanical url resolution (backfill + reconstruct).
Run: python3 tests/test_resources.py   (or via bin/test / pytest)
"""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
import _resources  # noqa: E402


def test_build_url_index():
    text = ("see https://code.example.com/grp/repo/codereview/27810004 and\n"
            "bug https://project.example.com/v2/project/1000001/bug/82910002\n"
            "req https://project.example.com/x/req/55 noise 99999")
    idx = _resources.build_url_index(text)
    assert idx["27810004"].endswith("/codereview/27810004"), idx
    assert idx["82910002"].endswith("/bug/82910002"), idx
    assert idx["55"].endswith("/req/55"), idx
    assert "99999" not in idx          # a bare number with no url is not indexed
    assert _resources.build_url_index("") == {}


def test_build_url_index_last_mention_wins():
    text = ("https://h/a/codereview/100\n... later re-mentioned ...\n"
            "https://h/b/codereview/100")
    assert _resources.build_url_index(text)["100"] == "https://h/b/codereview/100"


def test_harvest_artifacts_recognizes_resources_and_ignores_ordinary_urls():
    text = ("tool output https://code.example.com/g/r/codereview/28591661\n"
            "docs https://example.com/guide\n"
            "again https://code.example.com/g/r/codereview/28591661")
    got = _resources.harvest_artifacts(text, "2026-07-15T07:00:00Z")
    assert len(got) == 1
    assert got[0]["identity"] == "codereview:28591661"
    assert got[0]["type"] == "mr"
    assert got[0]["res_ctx"] == {"repo": "g/r"}
    assert got[0]["last_mentioned_at"] == "2026-07-15T07:00:00Z"


def test_web_base_from_remote():
    f = _resources.web_base_from_remote
    assert f("git@code.example.com:acme/runtime-sar.git") \
        == "https://code.example.com/acme/runtime-sar"
    assert f("https://code.example.com/grp/repo.git") \
        == "https://code.example.com/grp/repo"
    assert f("https://user@host/grp/repo") == "https://host/grp/repo"
    assert f("") == "" and f("file:///local/thing") == ""


def test_reconstruct_url():
    r = _resources.reconstruct_url
    remote = "git@code.example.com:grp/repo.git"
    assert r("mr", "27810004", remote) == "https://code.example.com/grp/repo/codereview/27810004"
    # 可疑小号不反向重构(真 codereview 号是 8 位大数;小 iid 拼 /codereview/N 必 404)
    assert r("cr", "5", remote) == ""           # 小号 → 不瞎拼
    assert r("mr", "289", remote) == ""         # 仓库内 MR iid 误当 codereview 号(用户实测 bug)
    assert r("mr", "1000000", remote).endswith("/codereview/1000000")  # 7 位起视为真号
    assert r("issue", "5", remote) == ""        # aone issue grammar needs a project id
    assert r("mr", "not-a-number", remote) == ""
    assert r("mr", "27810004", "") == ""        # no remote → can't build


def test_resolve_urls_backfill_beats_reconstruct():
    arts = [{"type": "mr", "ref_id": "27810004", "title": "x"}]          # no url
    text = "ran a1 ... https://code.example.com/REALrepo/codereview/27810004 ..."
    remote = "git@code.example.com:OTHERrepo/repo.git"
    n = _resources.resolve_urls(arts, jsonl_text=text, remote=remote)
    assert n == 1
    assert arts[0]["url"] == "https://code.example.com/REALrepo/codereview/27810004"
    assert arts[0]["url_source"] == "harvested"   # exact transcript url, NOT the remote guess


def test_resolve_urls_reconstruct_fallback():
    arts = [{"type": "mr", "ref_id": "27819999"}]                         # 真号(大),url nowhere in text
    n = _resources.resolve_urls(arts, jsonl_text="no url here", remote="git@h:g/r.git")
    assert n == 1 and arts[0]["url"] == "https://h/g/r/codereview/27819999"
    assert arts[0]["url_source"] == "reconstructed"


def test_cr_is_change_not_codereview():
    # 用户 2026-06-24: `cr` = 变更单 (a1 app cr), NOT a code review. A bare cr must
    # NOT get a reconstructed /codereview/ URL; canonicalize gives it change:<ref>
    # so it's live-checked via `a1 app cr get` (no URL/app_id needed).
    arts = [{"type": "cr", "ref_id": "34619972"}]
    assert _resources.resolve_urls(arts, jsonl_text="no url", remote="git@h:g/r.git") == 0
    assert not arts[0].get("url")
    _resources.canonicalize(arts[0])
    assert arts[0]["identity"] == "change:34619972"


def test_resolve_urls_skips_small_iid():
    # 小号(仓库内 MR iid)既不 harvest 也不重构 → 保持无 url,展示层会丢弃
    arts = [{"type": "mr", "ref_id": "289"}]
    n = _resources.resolve_urls(arts, jsonl_text="no url here", remote="git@h:g/r.git")
    assert n == 0 and not arts[0].get("url")


def test_resolve_urls_leaves_existing_and_urlless():
    arts = [
        {"type": "mr", "ref_id": "1", "url": "https://keep/codereview/1"},  # already has url
        {"type": "issue", "ref_id": "2"},                                   # no grammar, no text
        {"type": "branch", "ref_id": "feat/x"},                             # not a ref number
    ]
    n = _resources.resolve_urls(arts, jsonl_text="", remote="git@h:g/r.git")
    assert n == 0
    assert arts[0]["url"] == "https://keep/codereview/1"
    assert "url" not in arts[1] and "url" not in arts[2]


# --- DD-035 S1: canonical type + identity from URL grammar -------------------

def test_canonical_from_url_table():
    f = _resources.canonical_from_url
    # codereview = 代码评审 = merge request
    pc, t, cid, ctx = f("https://code.example.com/group/repo/codereview/27800001")
    assert (pc, t, cid) == ("codereview", "mr", "27800001") and ctx["repo"] == "group/repo"
    # 变更单 / change request
    pc, t, cid, ctx = f("https://cd.example.com/unite/micro/cr/app/12345/34600001")
    assert (pc, t, cid) == ("change", "cr", "34600001") and ctx["app_id"] == "12345"
    # publish flow = deployment (id = app:flow)
    pc, t, cid, ctx = f("https://cd.example.com/unite/micro/publish/app/12345?flowId=50001")
    assert (pc, t, cid) == ("publish", "deployment", "12345:50001")
    assert ctx["app_id"] == "12345" and ctx["flow_id"] == "50001"
    # work item (req/bug/task) → issue, with project ctx + subkind
    pc, t, cid, ctx = f("https://project.example.com/v2/project/1000001/req/82900001")
    assert (pc, t, cid) == ("workitem", "issue", "82900001")
    assert ctx["subkind"] == "req" and ctx["project_id"] == "1000001"
    # github pull / issue (public host named explicitly)
    assert f("https://github.com/o/r/pull/42")[:3] == ("gh-pr", "pr", "42")
    assert f("https://github.com/o/r/issues/7")[:3] == ("gh-issue", "issue", "7")
    # gitlab-style MR
    assert f("https://gitlab.example.com/grp/sub/repo/-/merge_requests/9")[:3] \
        == ("gl-mr", "mr", "9")
    # no url / no grammar → None
    assert f("") is None and f("https://example.com/whatever") is None
    assert f("not a url") is None


def test_canonicalize_overrides_type_and_stamps_identity():
    # AI mislabeled a 变更单 URL as 'deployment' — grammar corrects it to 'cr'
    a = {"type": "deployment", "ref_id": "34600001",
         "url": "https://cd.example.com/unite/micro/cr/app/12345/34600001"}
    assert _resources.canonicalize(a) is True
    assert a["type"] == "cr"
    assert a["identity"] == "change:34600001"
    assert a["res_ctx"]["app_id"] == "12345"
    # idempotent — second call changes nothing
    assert _resources.canonicalize(a) is False


def test_ci_run_url_corrects_mr_type_and_harvests_one_run():
    url = "https://code.example.com/g/r/ci/jobs?pipelineId=56310&pipelineRunId=72775361&createType=yaml"
    reordered = "https://code.example.com/g/r/ci/jobs?pipelineRunId=72775361&pipelineId=56310#jobs"
    artifact = {"type": "mr", "title": "JDK25 CI 结果", "url": url}
    assert _resources.canonicalize(artifact)
    assert artifact["type"] == "ci"
    assert artifact["res_ctx"] == {"repo": "g/r", "run_id": "72775361", "pipeline_id": "56310"}
    assert not _resources.canonicalize(artifact)
    harvested = _resources.harvest_artifacts(url + "\n" + reordered)
    assert len(harvested) == 1
    assert harvested[0]["identity"] == artifact["identity"]
    assert harvested[0]["ref_id"] == "72775361"
    assert harvested[0]["title"] == "CI 72775361"
    for distinct in (url.replace("g/r/", "g/other/"),
                     url.replace("code.example.com", "other.example.com"),
                     url.replace("72775361", "72775362")):
        assert _resources.harvest_artifacts(distinct)[0]["identity"] != artifact["identity"]


def test_ci_run_recognition_requires_an_unambiguous_run_on_the_ci_path():
    base = "https://code.example.com/g/r/ci/jobs"
    for suffix in ("", "?pipelineId=56310", "?pipelineRunId=", "?pipelineRunId=123abc",
                   "?pipelineRunId=123&pipelineRunId=456", "#pipelineRunId=123"):
        assert _resources.canonical_from_url(base + suffix) is None
    assert _resources.canonical_from_url("https://example.com/?next=" + base + "?pipelineRunId=123") is None
    # A real MR can mention or fix CI; its title/query does not change its type.
    artifact = {"type": "ci", "title": "JDK25 CI 修复", "url":
                "https://code.example.com/g/r/codereview/123?pipelineRunId=456"}
    _resources.canonicalize(artifact)
    assert artifact["type"] == "mr"


def test_workitem_issue_shortlink_dedups_with_bug_link():
    # same work item, linked two ways: generic /issue/<id> short link and the
    # full /bug/<id> path. Both must collapse onto identity workitem:<id>.
    f = _resources.canonical_from_url
    assert f("https://devops.example.com/issue/83110001")[:3] == ("workitem", "issue", "83110001")
    assert f("https://project.example.com/v2/project/1/bug/83110001")[:3] == ("workitem", "issue", "83110001")
    a = {"type": "issue", "ref_id": "83110001", "url": "https://devops.example.com/issue/83110001"}
    b = {"type": "issue", "ref_id": "83110001", "url": "https://project.example.com/v2/project/1/bug/83110001"}
    _resources.canonicalize(a); _resources.canonicalize(b)
    assert _resources.identity_key(a) == _resources.identity_key(b) == "id::workitem:83110001"
    # a github issue (plural /issues/) is a DIFFERENT thing, must NOT collapse here
    assert f("https://github.com/o/r/issues/83110001")[0] == "gh-issue"


def test_bare_deploy_order_gets_identity_and_app_id():
    # a 发布单 captured as a bare deploy-order id (no URL) still gets identity
    # deploy:<id>, and borrows the card's app_id from a sibling publish/change link.
    deploy = {"type": "deployment", "ref_id": "155000003"}          # no url
    assert _resources.canonicalize(deploy) is True
    assert deploy["identity"] == "deploy:155000003"
    # a sibling on the same card carries app_id (e.g. a change/变更单 link)
    sibling = {"type": "cr", "ref_id": "34600001",
               "url": "https://cd.example.com/unite/micro/cr/app/12345/34600001"}
    arts = [sibling, deploy]
    _resources.canonicalize_all(arts)   # canonicalizes + links app_id
    assert deploy["res_ctx"]["app_id"] == "12345"
    # too-short / non-numeric deployment refs are left alone (no false identity)
    short = {"type": "deployment", "ref_id": "12"}
    assert _resources.canonicalize(short) is False and "identity" not in short


def test_link_deploy_app_ids_ambiguous_app_left_alone():
    arts = [
        {"type": "deployment", "ref_id": "155000003", "identity": "deploy:155000003"},
        {"type": "cr", "res_ctx": {"app_id": "111"}},
        {"type": "cr", "res_ctx": {"app_id": "222"}},     # two distinct apps → ambiguous
    ]
    assert _resources.link_deploy_app_ids(arts) == 0
    assert "res_ctx" not in arts[0] or not arts[0].get("res_ctx", {}).get("app_id")


def test_canonicalize_noop_without_url():
    a = {"type": "issue", "ref_id": "5"}            # no url to anchor on
    assert _resources.canonicalize(a) is False
    assert "identity" not in a and a["type"] == "issue"


def test_identity_key_collapses_cr_deployment_split():
    # SAME 变更单, once labeled cr, once deployment, BOTH carry the url → one key
    url = "https://cd.example.com/unite/micro/cr/app/12345/34600001"
    a = {"type": "cr", "ref_id": "34600001", "url": url}
    b = {"type": "deployment", "ref_id": "34600001", "url": url}
    _resources.canonicalize(a); _resources.canonicalize(b)
    assert _resources.identity_key(a) == _resources.identity_key(b) == "id::change:34600001"


def test_identity_key_falls_back_when_no_identity():
    assert _resources.identity_key({"type": "mr", "ref_id": "7"}) == "tid::mr::7"
    assert _resources.identity_key({"type": "doc", "url": "https://x/y"}) == "url::https://x/y"
    assert _resources.identity_key({"type": "branch", "title": "feat/x"}) == "tid::branch::feat/x"
    assert _resources.identity_key({}) is None


def test_canonicalize_all_counts_changes():
    arts = [
        {"type": "cr", "url": "https://code.example.com/g/r/codereview/1"},  # → mr
        {"type": "issue", "ref_id": "no-url"},                              # no-op
    ]
    assert _resources.canonicalize_all(arts) == 1
    assert arts[0]["type"] == "mr" and arts[0]["identity"] == "codereview:1"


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
