"""Read-only Aone MR observations for the resource inbox.

Reuse the existing Provider's lifecycle/gates. Additional reads retain exact
comment/check identities; none of these observations changes a Card's Turn.
"""
from __future__ import annotations
import json
import hashlib
import re
from _status_refresh import AoneProvider


def _json(run, args):
    return json.loads(run(args + ['-f', 'json']))


def _head(run, repo, branch):
    rows = _json(run, ['a1', 'repo', 'branch', 'commits', branch,
                       '--repo', repo, '--per-page', '1'])
    if not isinstance(rows, list) or not rows:
        raise ValueError('无法读取 MR 源分支提交')
    sha = str(rows[0].get('id') or rows[0].get('sha') or '')
    if not re.fullmatch(r'[0-9a-fA-F]{40,64}', sha):
        raise ValueError('源分支提交身份不完整')
    return sha


def observe(artifact, run, previous=None):
    """Join current MR checks to exact-commit checks under a stable source tip.

    The installed CLI omits source SHA from MR view. Bracket the view with
    source-branch reads and validate check identities against commit status;
    a changed tip produces a retryable error, never success for another
    revision. Fork MRs without a confirmed source repo
    leave CI unknown rather than query the target repo's same-named branch.
    """
    provider = AoneProvider()
    plans = provider.plan(artifact)
    if not plans:
        raise ValueError('缺少 MR 仓库信息')
    repo = artifact['res_ctx']['repo']
    raw = json.loads(run(plans[0]))
    mr = raw.get('mergeRequest') or raw
    if not isinstance(mr, dict) or not mr.get('state'):
        raise ValueError('MR 返回缺少状态')
    errors = {}
    try:
        status_raw = run(plans[1])
    except Exception as exc:
        status_raw = '{}'
        errors['gates'] = str(exc)[:200]
    result = provider.parse(artifact, [json.dumps(raw), status_raw])
    status = json.loads(status_raw)
    approval = [c for c in status.get('checks') or []
                if c.get('checkType') in {'approver_number','code_owner'}]
    if approval and all(type(c.get('checkResult')) is bool for c in approval):
        result['gates']['review'] = {'state':'approved' if all(c['checkResult'] for c in approval) else 'pending'}
    result['errors'] = errors
    result['source_branch'] = mr.get('sourceBranch') or ''
    result['ci'] = None
    if result['status'] not in {'merged', 'closed'} and result['source_branch']:
        try:
            source_repo = mr.get('sourceProjectId')
            target_repo = mr.get('targetProjectId')
            if source_repo and target_repo and str(source_repo) != str(target_repo):
                raise ValueError('跨仓库 MR 的 CI 提交身份尚未确认')
            before = _head(run, repo, result['source_branch'])
            raw = json.loads(run(plans[0]))
            current_mr = raw.get('mergeRequest') or raw
            exact = _json(run, ['a1', 'repo', 'commit', 'status', before, '--repo', repo])
            after = _head(run, repo, result['source_branch'])
            if before != after or current_mr.get('sourceBranch') != result['source_branch']:
                raise ValueError('查询期间源提交发生变化，稍后重试')
            tasks = raw.get('ciTasks')
            if isinstance(tasks, list) and tasks and len(tasks) < 100:
                statuses = exact.get('statuses')
                if (exact.get('commitSha') != before or not isinstance(statuses, list)
                        or exact.get('page') != 1 or exact.get('totalCount') != len(statuses)):
                    raise ValueError('提交检查窗口不完整或版本不匹配')
                by_id = {str(c.get('id')):c for c in statuses if c.get('id')}
                if any(str(c.get('id')) not in by_id for c in tasks):
                    raise ValueError('MR 检查尚未对应当前源提交，稍后重试')
                # Retain terminal-check evidence, not a synthetic run id.
                checks = []
                verified = [by_id[str(c['id'])] for c in tasks]
                for row in verified:
                    checks.append({
                        'id': str(row['id']), 'state': str(row.get('state') or '').lower(),
                        'name': str(row.get('name') or ''), 'url': row.get('targetUrl') or '',
                        'description': str(row.get('description') or '')[:1000],
                    })
                result['ci'] = {'commit': before, 'checks': sorted(checks, key=lambda c:c['id'])}
                result['gates']['ci'] = provider.parse(artifact, [json.dumps({**raw, 'ciTasks':verified}), status_raw])['gates']['ci']
            else:
                raise ValueError('CI 检查尚未返回或达到 100 条上限，无法确认完整结果')
        except Exception as exc:
            errors['ci'] = str(exc)[:200]
            result.setdefault('gates', {})['ci'] = {'state':'unknown', 'summary':'CI 版本或完整性待确认'}
    result['comments'] = None
    try:
        rows = _json(run, ['a1', 'repo', 'mr', 'comment', 'list', '--mr',
                          str(artifact['ref_id']), '--repo', repo])
        if not isinstance(rows, list):
            raise ValueError('评论返回格式无法识别')
        comments = {}
        for row in rows:
            if row.get('isDraft') or row.get('system'):
                continue
            if not row.get('id'):
                raise ValueError('评论缺少身份')
            closed = row.get('closed')
            resolved = row.get('resolved') if closed is None else closed in (1, True, '1')
            comments[str(row['id'])] = {
                'text': str(row.get('note') or row.get('body') or '')[:4000],
                'digest': hashlib.sha256(str(row.get('note') or row.get('body') or '').encode()).hexdigest(),
                'resolved': resolved if isinstance(resolved, bool) else None,
                'author': (row.get('author') or {}).get('name') or '',
                'updated_at': row.get('updatedAt') or '',
                'url': row.get('url') or row.get('webUrl') or '',
            }
        unresolved = _json(run, ['a1', 'repo', 'mr', 'comment', 'list', '--mr',
                                  str(artifact['ref_id']), '--repo', repo, '--unresolved'])
        if not isinstance(unresolved, list) or any(not r.get('id') for r in unresolved):
            raise ValueError('未解决讨论返回格式无法识别')
        result['gates']['comments'] = {'state':'open' if unresolved else 'closed',
                                      'summary':f'{len(unresolved)} 条未解决讨论'}
        result['comments'] = comments
    except Exception as exc:
        errors['comments'] = str(exc)[:200]
    return result
