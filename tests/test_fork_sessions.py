"""Auxiliary forks never become Card Sessions or a second main Runtime."""
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bin'))
from _control_plane import Store, ControlPlaneError, managed_session_card_map
from _fork_sessions import Repository, ForkError
from _agent import CodexAgent


def rollout(root, sid=None, source=None):
    sid = sid or str(uuid.uuid4())
    path = root / f'rollout-test-{sid}.jsonl'
    path.write_text(json.dumps({'type': 'session_meta', 'payload': {'id': sid, 'cwd': str(root), 'forked_from_id': source}}) + '\n')
    return sid, path


@pytest.fixture
def setup(tmp_path):
    store = Store(tmp_path / 'control-plane.sqlite')
    card = store.create_card(agent='codex', cwd=str(tmp_path), idempotency_key='main')
    sid, path = rollout(tmp_path)
    store.bind_session(sid=sid, card_id=card['card_id'], agent='codex', transcript_path=str(path))
    repo = Repository(store)
    card = store.card(card['card_id'])
    return store, repo, card


def create(repo, card, request='one', source=''):
    return repo.create(card['id'], source, request, conversation_id=card['current_conversation_id'], generation=card['generation'])


def test_fork_is_idempotent_auxiliary_record_not_a_card(setup):
    store, repo, card = setup
    row = create(repo, card)
    assert create(repo, card)['id'] == row['id']
    assert len(store.cards()) == 1
    assert store.card(card['id']) == card
    assert row['cwd'] == card['cwd']
    assert row['session_id'] is None
    repo.select(card['id'], row['id'])
    assert repo.selection(card['id']) == row['id']
    assert store.workbench()['open_card_ids'] == [card['id']]


def test_fork_binds_new_history_without_rebinding_main(setup, tmp_path):
    store, repo, card = setup
    row = create(repo, card)
    sid, path = rollout(tmp_path, source=row['source_session_id'])
    proof = dict(kind='fork', proof='current_holder', identity_key=row['id'], card_id=card['id'],
                 holder_id='holder-fork', driver_pid=100, driver_started_at='start')
    event = dict(agent='codex', event='SessionStart', phase='unknown', sid=sid, transcript_path=str(path))
    repo.hook(event, proof)
    assert repo.get(row['id'])['session_id'] == sid
    assert repo.get(sid)['id'] == row['id']
    assert sid not in managed_session_card_map(tmp_path)
    assert store.card(card['id']) == card
    nested = create(repo, card, 'nested', row['id'])
    assert nested['source_session_id'] == sid
    assert len(store.cards()) == 1
    assert store.audit()['ok']
    with pytest.raises(ForkError):
        repo.hook({**event, 'transcript_path': row['source_path']}, proof)


def test_live_fork_recovers_rollout_before_prompt_is_ready(setup, tmp_path, monkeypatch):
    import _fork_api
    store, repo, card = setup
    row = create(repo, card)
    ledger = store.sync_terminal_runtime({row['id']: dict(
        kind='fork', card_id=card['id'], generation=card['generation'],
        holder='tmux', holder_namespace='test', name='fork-holder', port=1234, pid=5678)})
    holder_id = ledger[row['id']]['holder_id']
    child_sid = str(uuid.uuid4())
    path = tmp_path / f'rollout-{child_sid}.jsonl'
    path.write_text(json.dumps({'type': 'session_meta', 'payload': {
        'id': child_sid, 'cwd': str(tmp_path),
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'forked_from_id': row['source_session_id'],
    }}) + '\n')
    ent = {'holder_id': holder_id, 'name': 'fork-holder'}
    proof = dict(kind='fork', proof='current_holder', identity_key=row['id'],
                 card_id=card['id'], holder_id=holder_id,
                 driver_pid=200, driver_started_at='now')
    fake = SimpleNamespace(
        _TERMINALS={row['id']: ent}, _TMUX_SOCKET='test',
        _holder_session_alive=lambda _ent, force=False: True,
        _process_rows=lambda: {100: (1, 'tmux'), 200: (100, 'codex')},
        _argv_is_agent=lambda argv, agent: argv == agent,
        _attention_holder_identity_resolver=lambda _store: lambda _raw: proof,
        _agent=SimpleNamespace(CodexAgent=lambda: SimpleNamespace(
            transcript=SimpleNamespace(iter_sessions=lambda: [path]))),
        _persist_terminal_registry=lambda: None,
    )
    monkeypatch.setattr(_fork_api, 'S', fake)
    monkeypatch.setattr(_fork_api.shutil, 'which', lambda _name: '/usr/bin/tmux')
    monkeypatch.setattr(_fork_api.subprocess, 'run', lambda *_args, **_kw:
                        SimpleNamespace(returncode=0, stdout='pane\t100\n'))
    assert _fork_api._reconcile(row, repo)['session_id'] == child_sid
    assert repo.get(row['id'])['transcript_path'] == str(path.resolve())


def test_fork_rejects_stale_or_foreign_source(setup):
    store, repo, card = setup
    with pytest.raises(ForkError):
        repo.create(card['id'], '', 'stale', conversation_id='stale', generation=card['generation'])
    with pytest.raises(ForkError):
        create(repo, card, source='unknown')
    assert repo.list(card['id']) == []


def test_fork_terminal_ledger_is_distinct_but_owned_for_cleanup(setup):
    store, repo, card = setup
    row = create(repo, card)
    store.sync_terminal_runtime({row['id']: dict(kind='fork', card_id=card['id'], generation=1,
        holder='tmux', name='fork-holder', holder_namespace='test', port=1234, pid=5678)})
    holder = store.terminal_holders(card_id=card['id'])[0]
    assert holder['kind'] == 'fork'
    assert store.card(card['id'])['runtimes'] == []
    assert store.audit()['ok']


def test_fork_flags_use_exact_history_and_shared_cwd():
    flags = CodexAgent().fork_flags('source-id', cwd='/shared worktree')
    assert flags[-4:] == ['fork', 'source-id', '--cd', '/shared worktree']
    assert '--worktree' not in flags
    assert 'resume' not in flags


def test_fork_copies_card_launcher_for_later_resume(setup):
    store, repo, card = setup
    with store.transaction() as con:
        con.execute("UPDATE cards SET launcher='codex-home' WHERE id=?", (card['id'],))
    row = repo.create(card['id'], '', 'home-launch',
                      conversation_id=card['current_conversation_id'],
                      generation=card['generation'])
    assert row['launcher'] == 'codex-home'
    assert repo.get(row['id'])['launcher'] == 'codex-home'
    with store.transaction() as con:
        con.execute("UPDATE cards SET launcher='codex' WHERE id=?", (card['id'],))
    assert repo.get(row['id'])['launcher'] == 'codex-home'
    assert create(repo, card, request='standard')['launcher'] == 'codex'


def test_only_unbound_old_fork_can_align_with_card_command(setup, tmp_path):
    store, repo, card = setup
    stale = create(repo, card)
    with store.transaction() as con:
        con.execute("UPDATE fork_sessions SET launcher='codex-home' WHERE id=?", (stale['id'],))
    assert repo.align_unbound_launcher(stale['id'])['launcher'] == 'codex'
    sid, path = rollout(tmp_path, source=stale['source_session_id'])
    repo.hook(dict(agent='codex', event='SessionStart', sid=sid, transcript_path=str(path)),
              dict(kind='fork', proof='current_holder', identity_key=stale['id'], card_id=card['id'],
                   holder_id='holder-fork', driver_pid=100, driver_started_at='now'))
    with store.transaction() as con:
        con.execute("UPDATE cards SET launcher='codex-home' WHERE id=?", (card['id'],))
    assert repo.align_unbound_launcher(stale['id'])['launcher'] == 'codex'


def test_v18_migration_pins_old_forks_to_codex(setup):
    store, repo, card = setup
    old = create(repo, card)
    with store.transaction() as con:
        con.execute('ALTER TABLE fork_sessions DROP COLUMN launcher')
        con.execute('PRAGMA user_version=17')
    with pytest.raises(ControlPlaneError):
        Store(store.path).initialize()
    Store(store.path).initialize(allow_migrate=True)
    assert Repository(Store(store.path)).get(old['id'])['launcher'] == 'codex'


def test_v19_migration_records_legacy_card_commands(tmp_path):
    store = Store(tmp_path / 'control-plane.sqlite')
    claude = store.create_card(agent='claude', idempotency_key='claude')
    codex = store.create_card(agent='codex', idempotency_key='codex')
    with store.transaction() as con:
        con.execute('ALTER TABLE cards DROP COLUMN launcher')
        con.execute('PRAGMA user_version=18')
    migrated = Store(store.path)
    migrated.initialize(allow_migrate=True)
    assert migrated.card(claude['card_id'])['launcher'] == 'claude'
    assert migrated.card(codex['card_id'])['launcher'] == 'codex'


def test_v16_migration_preserves_terminal_ledgers(tmp_path):
    old = Store(tmp_path / 'control-plane.sqlite')
    old.create_card(idempotency_key='old')
    old.sync_terminal_runtime({'chat-old': dict(kind='chat', holder='tmux', name='old',
                                              holder_namespace='test', port=1234, pid=5678)})
    before = old.terminal_runtimes()
    # Build the v16 boundary: identical ledger columns, Card/chat-only CHECK,
    # no auxiliary tables or Workbench selection. No Git history dependency.
    with old.connection() as con:
        con.execute('PRAGMA foreign_keys=OFF')
        con.execute('BEGIN IMMEDIATE')
        indexes = []
        tables = ('terminal_adapter_instances', 'terminal_holder_instances', 'terminal_runtime')
        for table in tables:
            sql = con.execute('SELECT sql FROM sqlite_master WHERE name=?', (table,)).fetchone()[0]
            con.execute(sql.replace('CREATE TABLE ' + table, 'CREATE TABLE old_' + table, 1)
                        .replace("('card','chat','fork')", "('card','chat')"))
            con.execute(f'INSERT INTO old_{table} SELECT * FROM {table}')
            indexes.extend(r[0] for r in con.execute("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (table,)))
        for table in reversed(tables):
            con.execute(f'DROP TABLE {table}')
        for table in tables:
            con.execute(f'ALTER TABLE old_{table} RENAME TO {table}')
        for sql in indexes:
            con.execute(sql)
        con.execute('DROP TABLE fork_aliases')
        con.execute('DROP TABLE fork_sessions')
        con.execute('ALTER TABLE workbench_state DROP COLUMN fork_selection_json')
        con.execute('PRAGMA user_version=16')
        con.commit()
    current = Store(old.path)
    with pytest.raises(ControlPlaneError):
        current.initialize()
    current.initialize(allow_migrate=True)
    assert current.terminal_runtimes() == before
    assert current.audit()['ok']


def test_stale_holder_and_completion_cannot_overwrite_auxiliary_state(setup, tmp_path):
    store, repo, card = setup
    row = create(repo, card)
    repo.update(row['id'], holder_id='holder-current')
    sid, path = rollout(tmp_path, source=row['source_session_id'])
    identity = dict(proof='current_holder', identity_key=row['id'], card_id=card['id'],
                    holder_id='holder-old', driver_pid=100, driver_started_at='start')
    event = dict(agent='codex', event='SessionStart', sid=sid, transcript_path=str(path))
    with pytest.raises(ForkError):
        repo.hook(event, identity)
    assert repo.get(row['id'])['session_id'] is None
    repo.hook(event, {**identity, 'holder_id':'holder-current'})
    revision = repo.get(row['id'])['revision']
    repo.update(row['id'], ended=1, phase='ended')
    repo.update(row['id'], expected_revision=revision, phase='done_unread')
    assert repo.get(row['id'])['phase'] == 'ended'
    assert store.card(card['id']) == card


def test_unconfirmed_helper_turn_cannot_change_fork_attention(setup, tmp_path):
    _, repo, card = setup
    row = create(repo, card)
    sid, path = rollout(tmp_path, source=row['source_session_id'])
    identity = dict(proof='current_holder', identity_key=row['id'], card_id=card['id'],
                    holder_id='holder', driver_pid=100, driver_started_at='start')
    repo.hook(dict(agent='codex', event='SessionStart', sid=sid, transcript_path=str(path)), identity)
    before = repo.get(row['id'])
    repo.hook(dict(agent='codex', event='UserPromptSubmit', phase='running',
                   sid=str(uuid.uuid4()), turn_id='helper-turn'), identity)
    assert repo.get(row['id']) == before


def test_clear_resets_only_auxiliary_conversation(setup, tmp_path):
    store, repo, card = setup
    row = create(repo, card)
    sid, path = rollout(tmp_path, source=row['source_session_id'])
    identity = dict(proof='current_holder', identity_key=row['id'], card_id=card['id'],
                    holder_id='holder', driver_pid=100, driver_started_at='start')
    repo.hook(dict(agent='codex', event='SessionStart', sid=sid, transcript_path=str(path)), identity)
    repo.update(row['id'], phase='running', turn_id='old-turn')
    new_sid, new_path = rollout(tmp_path)
    repo.hook(dict(agent='codex', event='SessionStart', sid=new_sid, transcript_path=str(new_path), session_source='clear'), identity)
    current = repo.get(row['id'])
    assert (current['session_id'], current['phase'], current['turn_id']) == (new_sid, 'needs_user', None)
    assert repo.get(sid)['id'] == row['id']
    assert store.card(card['id']) == card


def test_end_cleans_retained_holder_even_without_current_view(setup, monkeypatch):
    import _fork_api
    from types import SimpleNamespace
    store, repo, card = setup
    row = create(repo, card)
    store.sync_terminal_runtime({row['id']: dict(kind='fork', card_id=card['id'], generation=1,
        holder='tmux', name='detached-fork', holder_namespace='test', port=1234, pid=5678)})
    holder = store.terminal_holders(card_id=card['id'])[0]
    closed = []
    runtime = {}
    def close(fid, **kwargs):
        closed.append((fid, dict(runtime[fid]), kwargs))
        return True
    monkeypatch.setattr(_fork_api, 'S', SimpleNamespace(_TERMINALS=runtime,
        _close_terminal_runtime=close, _stop_terminal_adapter=lambda *a, **kw: True))
    _fork_api._end(row, repo)
    assert closed[0][1]['holder_id'] == holder['id']
    assert closed[0][2]['kill_holder'] is True
    assert repo.get(row['id'])['ended'] == 1
    assert repo.get(row['id'])['reason'] == 'user_ended'
    assert repo.list(card['id']) == []
    with pytest.raises(ForkError):
        create(repo, card, source=row['id'])
    with pytest.raises(ForkError):
        create(repo, card, request='one')


def test_failed_end_stays_visible_for_exact_cleanup_retry(setup, monkeypatch):
    import _fork_api
    from types import SimpleNamespace
    _, repo, card = setup
    row = create(repo, card)
    closed = []
    def close(fid, **kwargs):
        closed.append(fid)
        return len(closed) > 1
    monkeypatch.setattr(_fork_api, 'S', SimpleNamespace(_TERMINALS={},
        _close_terminal_runtime=close, _stop_terminal_adapter=lambda *a, **kw: True))
    with pytest.raises(ForkError):
        _fork_api._end(row, repo)
    assert repo.list(card['id'])[0]['reason'] == 'user_ending'
    _fork_api._end(repo.get(row['id']), repo)
    assert repo.list(card['id']) == []


def test_older_ended_fork_without_reason_stays_removed(setup):
    _, repo, card = setup
    row = create(repo, card)
    repo.update(row['id'], ended=1, phase='ended', reason=None)
    assert repo.list(card['id']) == []
    with pytest.raises(ForkError):
        repo.select(card['id'], row['id'])
    with pytest.raises(ForkError):
        create(repo, card, source=row['id'])


def test_ending_one_fork_keeps_other_forks_in_the_card(setup):
    _, repo, card = setup
    first = create(repo, card)
    second = create(repo, card, request='two')
    repo.update(first['id'], ended=1, phase='ended', reason='user_ended')
    assert [row['id'] for row in repo.list(card['id'])] == [second['id']]
    repo.select(card['id'], second['id'])
    assert repo.selection(card['id']) == second['id']


def test_card_display_aggregates_forks_without_changing_main_turn(setup, tmp_path):
    from _attention import read_statuses
    store, repo, card = setup
    first = create(repo, card)
    second = create(repo, card, request='two')
    # A separate child Card's activity must not enter this Card's aggregate.
    store.create_card(agent='codex', parent_id=card['id'], idempotency_key='child')

    def display():
        item = next(c for c in store.cards() if c['id'] == card['id'])
        live = read_statuses(tmp_path, [card['current_session_id']])[card['current_session_id']]
        assert live['display_activity'] == item['display_activity']
        assert live['activity_revision'] == item['activity_revision']
        assert live['main_activity'] == card['agent_activity']
        assert store.card(card['id']) == card
        return live

    repo.update(first['id'], phase='running')
    repo.update(second['id'], phase='done_unread')
    running = display()
    assert running['status'] == 'running'
    repo.update(first['id'], phase='done_unread')
    unread = display()
    assert unread['status'] == 'done_unread'
    assert unread['activity_revision'] > running['activity_revision']
    repo.select(card['id'], first['id'])
    assert display()['status'] == 'done_unread'  # the other fork is still unread
    repo.update(second['id'], ended=1, phase='ended', reason='user_ended')
    final = display()
    assert final['status'] == 'needs_you'
    assert final['activity_revision'] > unread['activity_revision']
    assert read_statuses(tmp_path, ['unrelated']) == {}


@pytest.mark.parametrize('main,fork,ended,work,expected', [
    ('running', 'done_unread', False, 'active', 'running'),
    ('done_unread', 'running', False, 'active', 'running'),
    ('idle', 'needs_user', False, 'active', 'needs_user'),
    ('idle', 'running', True, 'active', 'idle'),
    ('idle', 'starting', False, 'active', 'running'),
    ('idle', 'failed', False, 'active', 'needs_user'),
    (None, 'running', False, 'snoozed', None),
    (None, 'done_unread', False, 'archived', None),
])
def test_card_display_priority_and_work_state(main, fork, ended, work, expected):
    from _card_activity import project
    card = dict(agent_activity=main, work_state=work, revision=4)
    result = project(card, [dict(phase=fork, ended=ended, reason=None, updated_at='now', revision=7)])
    assert result['display_activity'] == expected
    assert result['activity_revision'] == 11


def test_foreground_ack_only_clears_observed_fork_revision(setup, monkeypatch):
    import contextlib
    import _fork_api as api
    store, repo, card = setup
    row = create(repo, card)
    other = create(repo, card, 'other')
    repo.select(card['id'], other['id'])
    repo.update(row['id'], phase='done_unread', turn_id='one')
    observed = repo.get(row['id'])
    monkeypatch.setattr(api, 'repository', lambda: repo)
    monkeypatch.setattr(api, 'S', SimpleNamespace(_term_lock=lambda _: contextlib.nullcontext(), _TERMINALS={}))
    monkeypatch.setattr(api, 'changed', lambda: None)
    class Handler(api.ForkAPI):
        def _reply(self, status, payload):
            return status, payload
    body = dict(action='acknowledge', card_id=card['id'], fork_id=row['id'], expected_revision=observed['revision'])
    repo.update(row['id'], turn_id='two')
    assert Handler()._handle_fork_sessions(body)[0] == 200
    assert repo.get(row['id'])['phase'] == 'done_unread'
    body['expected_revision'] = repo.get(row['id'])['revision']
    assert Handler()._handle_fork_sessions(body)[0] == 200
    assert repo.get(row['id'])['phase'] == 'needs_user'
    assert repo.selection(card['id']) == other['id']
    assert store.card(card['id']) == card
    assert Handler()._handle_fork_sessions({**body, 'expected_revision':None})[0] == 400
