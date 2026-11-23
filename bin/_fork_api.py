"""Commands for lightweight auxiliary sessions, hosted by the sole serve owner."""
from __future__ import annotations

import os
import shlex
import shutil
import socket
import subprocess
import time

from _fork_sessions import Repository, ForkError, user_ended
import _fork_launcher

S = None
CHANGE_SEQ = 0

def changed():
    global CHANGE_SEQ
    CHANGE_SEQ += 1
    S._publish_live_status_change()


def observe_exit(identity, ent):
    """The existing exact-holder reaper owns unexpected auxiliary exits too."""
    repo = repository()
    row = repo.get(identity)
    if row and not row['ended'] and row['holder_id'] == ent.get('holder_id'):
        repo.update(identity, expected_revision=row['revision'], phase='needs_user', reason='agent_exited')
        changed()



def install(serve):
    global S
    S = serve


def repository():
    store = S._control_store()
    if not store:
        raise ForkError('会话存储暂不可用', 503)
    return Repository(store)


def _reconcile(row, repo):
    """Read one exact holder at command boundaries; time is never completion."""
    ent = S._TERMINALS.get(row['id'])
    if row['phase'] not in ('ended', 'failed') and ent:
        if not row['session_id'] and S._holder_session_alive(ent, force=True):
            _recover_binding(row, ent, repo)
            row = repo.get(row['id'])
        if not S._holder_session_alive(ent, force=True) and row['session_id']:
            repo.update(row['id'], expected_revision=row['revision'], phase='needs_user', reason='agent_exited')
        elif row['phase'] == 'running' and row['turn_id'] and row['transcript_path']:
            from _attention import codex_task_state
            state = codex_task_state(row['transcript_path'], row['turn_id'])
            if state in ('complete', 'failed', 'aborted'):
                repo.update(row['id'], expected_revision=row['revision'], phase='done_unread' if state == 'complete' else 'needs_user',
                            reason=None if state == 'complete' else state)
    return repo.get(row['id'])


def _recover_binding(row, ent, repo):
    """A missing fork Hook needs exact holder proof plus one new child rollout."""
    from _fork_sessions import transcript_identity
    from _session_recovery import unique_codex_candidate
    from _session_recovery import _epoch
    holder = next((h for h in repo.store.terminal_holders(card_id=row['card_id'], states=('active',))
                   if h['id'] == ent.get('holder_id')), None)
    if not holder:
        return
    launched = _epoch(holder['created_at'])
    result = subprocess.run([shutil.which('tmux'), '-L', S._TMUX_SOCKET,
        'list-panes', '-t', ent['name'], '-F', '#{pane_id}\t#{pane_pid}'],
        capture_output=True, text=True, timeout=3)
    panes = result.stdout.strip().splitlines()
    if result.returncode or len(panes) != 1:
        return
    pane, pid = panes[0].split('\t')
    processes = S._process_rows()
    descendants = {int(pid)}
    while True:
        expanded = descendants | {p for p, (parent, _) in processes.items() if parent in descendants}
        if expanded == descendants:
            break
        descendants = expanded
    drivers = [p for p in descendants if p in processes and S._argv_is_agent(processes[p][1], 'codex')]
    # Node launch wrappers may also match; the leaf Agent owns the rollout.
    drivers = [p for p in drivers if not any(processes[q][0] == p for q in drivers)]
    if len(drivers) != 1:
        return
    identity = S._attention_holder_identity_resolver(repo.store)({
        'agent': 'codex', 'holder_pane': pane, 'driver_pid': drivers[0]})
    if not identity or identity.get('identity_key') != row['id']:
        return
    paths = []
    for path in S._agent.CodexAgent().transcript.iter_sessions():
        if path.stat().st_mtime < launched - 2:
            continue
        proof = transcript_identity(path)
        if proof and proof['meta'].get('forked_from_id') == row['source_session_id']:
            paths.append(path)
    with repo.store.connection() as con:
        claimed = {r[0] for r in con.execute('SELECT sid FROM sessions UNION SELECT sid FROM fork_aliases')}
    from datetime import datetime, timezone
    match = unique_codex_candidate(paths, cwd=row['cwd'],
        launch_started_at=datetime.fromtimestamp(launched, timezone.utc).isoformat(),
        claimed_sids=claimed)
    if match.candidate:
        repo.hook({'agent':'codex', 'event':'SessionStart', 'phase':'unknown',
                   'sid':match.candidate.sid, 'transcript_path':match.candidate.transcript_path}, identity)
        ent['session_id'] = match.candidate.sid
        S._persist_terminal_registry()


def _start(row, repo):
    """Attach or explicitly resume one auxiliary holder under the registry lock."""
    repo.card(row['card_id'], active=True)
    ttyd, tmux = (shutil.which(x) for x in ('ttyd', 'tmux'))
    if not (ttyd and tmux):
        raise ForkError('fork 需要已安装 tmux 和 ttyd', 503)
    fid = row['id']
    _restore_retained_holder(row, repo)
    ent = S._TERMINALS.get(fid)
    if ent:
        observation = S._observe_terminal_chain(ent, force_holder_probe=True, force_adapter_probe=True)
        if observation.holder_alive:
            if row['ended']:
                raise ForkError('会话仍在结束，请重试')
            if row['phase'] == 'failed':
                repo.update(fid, phase='needs_user' if row['session_id'] else 'starting', reason=None)
            if not observation.adapter_alive:
                if ent.get('pid') and not S._stop_terminal_adapter(fid, ent, reason='fork reattach'):
                    raise ForkError('终端身份已变化，请重试')
                S._TERMINALS[fid] = S._spawn_holder_adapter(ttyd, fid, ent)
                S._persist_terminal_registry()
            return S._TERMINALS[fid]
        if ent.get('pid') and not S._stop_terminal_adapter(fid, ent, reason='fork resume'):
            raise ForkError('终端身份已变化，请重试')
        if ent.get('holder_id') and not S._finish_absent_terminal_holder(fid, ent, reason='fork resume'):
            raise ForkError('会话进程刚刚恢复，请重试')
        S._TERMINALS.pop(fid, None)
        S._persist_terminal_registry()
    # A failed first launch has no conversation to resume; replay only the exact
    # fork request, never silently start a blank Codex or resume the main thread.
    # Pre-change unbound forks may carry the old machine-wide launcher. Only
    # after their exact holder is gone can they adopt their Card's command.
    row = repo.align_unbound_launcher(fid)
    agent = S._agent.CodexAgent()
    try:
        argv = _fork_launcher.command(row, agent, S._codex_config_provider())
    except FileNotFoundError as error:
        raise ForkError(str(error), 503) from error
    inner = S._clear_terminal_identity('export STRAY_FORK_ID=' + shlex.quote(fid) + '; cd ' + shlex.quote(row['cwd']) + ' && exec ' +
             ' '.join(shlex.quote(x) for x in argv))
    name = 'stray-fork-' + fid[-16:]
    S._ensure_tmux_conf()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    card = repo.card(row['card_id'], active=True)
    reserved = S._reserve_terminal_adapter(fid, {
        'kind': 'fork', 'card_id': row['card_id'], 'generation': card['generation'],
        'route_key': fid, 'session_id': row['session_id'], 'agent': 'codex',
        'holder': 'tmux', 'name': name, 'based': True,
        'new_card': True, 'input_started': False,
    }, port)
    env = S._terminal_child_env({k: v for k, v in os.environ.items() if not k.startswith('ZELLIJ')})
    try:
        repo.update(fid, ended=0, phase='starting', reason=None, holder_id=reserved['holder_id'],
                    driver_pid=None, driver_started_at=None)
        subprocess.run([tmux, '-L', S._TMUX_SOCKET, '-f', str(S._TMUX_CONF),
                        'new-session', '-d', '-x', '220', '-y', '50', '-s', name,
                        'bash', '-lc', inner], env=env, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=20)
        attach = S._holder_attach_command(reserved)
        args = [*S._ttyd_server_args(ttyd, port), '-b', '/term/' + fid,
                *S._ttyd_terminal_options(row['name']), *S._ttyd_look()]
        index = S._ttyd_patched_index()
        if index:
            args += ['-I', index]
        args += ['bash', '-lc', attach]
        proc = subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
        S._TERMINALS[fid] = S._publish_terminal_adapter(fid, reserved, proc)
    except Exception as error:
        S._discard_terminal_reservation(fid, reserved, keep_holder=True)
        repo.update(fid, phase='failed', reason=str(error)[:300])
        raise ForkError('fork 启动失败，可在标签中重试：' + str(error), 503)
    return S._TERMINALS[fid]


def _restore_retained_holder(row, repo):
    """A missing current projection does not authorize a second holder."""
    fid = row['id']
    if fid in S._TERMINALS:
        return
    holders = [h for h in repo.store.terminal_holders(card_id=row['card_id'], states=('reserved', 'active'))
               if h['identity_key'] == fid]
    if len(holders) > 1:
        raise ForkError('会话有多个进程记录，请先结束会话')
    if holders:
        holder = holders[0]
        S._TERMINALS[fid] = dict(kind='fork', card_id=row['card_id'], generation=holder['generation'],
            holder_id=holder['id'], holder=holder['holder_kind'], name=holder['holder_name'],
            holder_namespace=holder['holder_namespace'], route_key=fid, session_id=row['session_id'],
            agent='codex', based=True, pid=None, port=None, spawned_at=time.time())


def _end(row, repo):
    fid = row['id']
    if not row['session_id']:
        row = _reconcile(row, repo)
    # Keep a retryable row visible until every exact holder/adapter has closed.
    # Only the final user_ended marker removes this fork from the card's list.
    repo.update(fid, ended=1, phase='ended', reason='user_ending')
    _restore_retained_holder(row, repo)
    if not S._close_terminal_runtime(fid, kill_holder=True, reason='end auxiliary session'):
        raise ForkError('会话尚未结束，请重试')
    # Adapter history survives the current view. Clean exact retained instances
    # too, including a crash between spawn and publication.
    for adapter in repo.store.terminal_adapters(states=('reserved', 'active', 'retiring')):
        if adapter['identity_key'] != fid:
            continue
        if adapter['pid'] is None:
            repo.store.finish_terminal_adapter(adapter['id'], state='failed', reason='auxiliary session ended')
        elif not S._stop_terminal_adapter(fid, {'adapter_id':adapter['id'], 'route_key':adapter['route_key'],
                                               'pid':adapter['pid'], 'port':adapter['port']}, reason='end auxiliary session'):
            raise ForkError('会话显示进程尚未结束，请重试')
    repo.update(fid, reason='user_ended')


def apply_hook(envelope, identity):
    # Some CLI versions omit transcript_path from SessionStart. Resolve only
    # the exact reported SID; never guess from the shared working directory.
    if not envelope.get('transcript_path'):
        path = S._agent.CodexAgent().transcript.find_session(str(envelope.get('sid') or ''))
        if path:
            envelope = {**envelope, 'transcript_path': str(path)}
    result = repository().hook(envelope, identity)
    row = repository().get(identity['identity_key'])
    ent = S._TERMINALS.get(identity['identity_key'])
    if ent and row and ent.get('session_id') != row['session_id']:
        ent['session_id'] = row['session_id']
        S._persist_terminal_registry()
    if result['action'] != 'defer':
        changed()
    return result


class ForkAPI:
    def _handle_card_command_get(self):
        return self._reply(200, _fork_launcher.settings(S.CACHE_DIR))

    def _handle_card_command(self, body):
        try:
            value = _fork_launcher.save(S.CACHE_DIR, str(body.get('command') or ''), S._cache_lock)
        except ValueError as error:
            return self._reply(400, {'error': 'invalid_card_command', 'hint': str(error)})
        except FileNotFoundError as error:
            return self._reply(409, {'error': 'card_command_unavailable', 'hint': str(error)})
        return self._reply(200, value)

    def _handle_fork_sessions(self, body):
        try:
            repo = repository()
            card_id = str(body.get('card_id') or '')
            action = str(body.get('action') or 'list')
            fid = str(body.get('fork_id') or '')
            row = repo.get(fid) if fid else None
            if fid and (not row or row['card_id'] != card_id):
                raise ForkError('会话不属于这张卡片', 404)
            if row and user_ended(row) and action != 'end':
                raise ForkError('fork 已结束', 404)
            repo.card(card_id)
            payload = {}
            with S._term_lock('fork-card::' + card_id):
                if action == 'create':
                    row = repo.create(card_id, fid, str(body.get('request_id') or ''),
                        conversation_id=body.get('conversation_id'), generation=body.get('generation'))
                    fid = row['id']
                    repo.select(card_id, fid)
                    if not row['ended']:
                        with S._TERMINAL_REGISTRY_LOCK:
                            _start(row, repo)
                        payload['url'] = self._term_url(fid)
                elif action == 'attach':
                    ent = S._TERMINALS.get(fid)
                    if not ent or row['ended'] or not S._holder_session_alive(ent, force=True):
                        raise ForkError('fork 未运行，请点击继续会话')
                    with S._TERMINAL_REGISTRY_LOCK:
                        _start(row, repo)
                    payload['url'] = self._term_url(fid)
                elif action in ('refresh', 'interrupt'):
                    if not row:
                        raise ForkError('请选择 fork', 400)
                    latest = _reconcile(row, repo)
                    if action == 'interrupt':
                        deadline = time.monotonic() + 2
                        while (latest['phase'] == 'running' and latest['turn_id'] == row['turn_id']
                               and time.monotonic() < deadline):
                            time.sleep(.1)
                            latest = _reconcile(repo.get(fid), repo)
                elif action == 'open':
                    if fid:
                        with S._TERMINAL_REGISTRY_LOCK:
                            _start(row, repo)
                        payload['url'] = self._term_url(fid)
                    repo.select(card_id, fid)
                elif action == 'acknowledge':
                    revision = body.get('expected_revision')
                    if not row or type(revision) is not int:
                        raise ForkError('缺少 fork 结果版本', 400)
                    if row['phase'] == 'done_unread' and not row['ended']:
                        repo.update(fid, expected_revision=revision, phase='needs_user')
                elif action == 'select':
                    repo.select(card_id, fid)
                elif action == 'rename':
                    if not fid or not str(body.get('name') or '').strip():
                        raise ForkError('请输入会话名称', 400)
                    repo.update(fid, name=str(body['name']).strip()[:80])
                elif action == 'end':
                    if not fid:
                        raise ForkError('请选择 fork', 400)
                    with S._TERMINAL_REGISTRY_LOCK:
                        _end(row, repo)
                    repo.select(card_id, '')
                elif action != 'list':
                    raise ForkError('未知会话操作', 400)
                rows = repo.list(card_id)
                for value in rows:
                    ent = S._TERMINALS.get(value['id'])
                    value['connected'] = bool(ent) and not value['ended']
                    if value['phase'] in ('starting', 'running') and not ent:
                        value['phase'] = 'needs_user'
                        value['reason'] = 'Agent 已退出，点击继续会话'
                selected = repo.selection(card_id)
                payload.update(ok=True, card_id=card_id, fork_id=fid,
                               sessions=rows, selected=selected)
            if action not in ('list', 'attach'):
                changed()
            return self._reply(200, payload)
        except ForkError as error:
            return self._reply(error.status, {'error': 'fork_session_error', 'hint': str(error)})
        except (ValueError, TypeError) as error:
            return self._reply(400, {'error': 'invalid_fork_request', 'hint': str(error)})
