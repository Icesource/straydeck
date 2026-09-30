"""SQLite-owned auxiliary Codex conversations; never Card Drivers or content inputs."""
from __future__ import annotations

import json
from pathlib import Path
import uuid

SCHEMA = """
CREATE TABLE IF NOT EXISTS fork_sessions (
    id TEXT PRIMARY KEY,
    card_id TEXT NOT NULL REFERENCES cards(id),
    request_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    source_session_id TEXT NOT NULL,
    source_path TEXT NOT NULL,
    cwd TEXT NOT NULL,
    launcher TEXT NOT NULL DEFAULT 'codex' CHECK(launcher IN ('codex','codex-home')),
    session_id TEXT,
    transcript_path TEXT,
    phase TEXT NOT NULL DEFAULT 'starting',
    reason TEXT,
    turn_id TEXT,
    holder_id TEXT,
    driver_pid INTEGER,
    driver_started_at TEXT,
    ended INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 1,
    observed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS fork_card_idx ON fork_sessions(card_id,created_at,id);
CREATE TABLE IF NOT EXISTS fork_aliases (
    sid TEXT PRIMARY KEY,
    fork_id TEXT NOT NULL REFERENCES fork_sessions(id)
);
"""


def install_schema(con):
    for sql in SCHEMA.split(';'):
        if sql.strip():
            con.execute(sql)
    columns = {r['name'] for r in con.execute('PRAGMA table_info(workbench_state)')}
    if 'fork_selection_json' not in columns:
        con.execute("ALTER TABLE workbench_state ADD COLUMN fork_selection_json TEXT NOT NULL DEFAULT '{}'")


def migrate_launcher(con):
    columns = {r['name'] for r in con.execute('PRAGMA table_info(fork_sessions)')}
    if 'launcher' not in columns:
        con.execute("ALTER TABLE fork_sessions ADD COLUMN launcher TEXT NOT NULL DEFAULT 'codex' "
                    "CHECK(launcher IN ('codex','codex-home'))")


def migrate_terminal_kinds(con):
    """Rebuild the three terminal tables atomically with foreign keys disabled.

    Called only by explicit schema migration, with the cache owner's lease.
    Copy tables before dropping them, preserving every ledger id and index.
    """
    tables = ('terminal_adapter_instances', 'terminal_holder_instances', 'terminal_runtime')
    indexes = []
    for table in tables:
        sql = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
        sql = 'CREATE TABLE fork_migrate_' + table + ' ' + sql[sql.index('('):]
        sql = sql.replace("('card','chat')", "('card','chat','fork')")
        con.execute(sql)
        con.execute(f'INSERT INTO fork_migrate_{table} SELECT * FROM {table}')
        indexes.extend(r[0] for r in con.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL", (table,)))
    for table in reversed(tables):
        con.execute(f'DROP TABLE {table}')
    for table in tables:
        con.execute(f'ALTER TABLE fork_migrate_{table} RENAME TO {table}')
    for sql in indexes:
        con.execute(sql)
    install_schema(con)
    if con.execute('PRAGMA foreign_key_check').fetchone():
        raise RuntimeError('fork migration failed foreign-key validation')


class ForkError(ValueError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def user_ended(row):
    """Include rows ended before the explicit-dismissal marker was introduced."""
    return bool(row['ended']) and row['reason'] in (None, 'user_ending', 'user_ended')


def transcript_identity(path):
    """Accept only an actual Codex rollout's session_meta, never a raw Hook SID."""
    try:
        with Path(path).open() as handle:
            line = handle.readline(131072)
        item = json.loads(line)
        meta = item.get('payload') or {}
        if item.get('type') != 'session_meta':
            return None
        sid = str(uuid.UUID(str(meta.get('id') or '')))
        return {'sid': sid, 'path': str(Path(path).resolve()), **{'meta': meta}}
    except (OSError, ValueError, TypeError):
        return None


class Repository:
    """Own auxiliary state while sharing the control plane's connection owner."""
    def __init__(self, store):
        self.store = store

    def get(self, identity):
        with self.store.connection() as con:
            row = con.execute('SELECT * FROM fork_sessions WHERE id=? OR id=('
                'SELECT fork_id FROM fork_aliases WHERE sid=?)', (identity, identity)).fetchone()
            return dict(row) if row else None

    def card(self, card_id, *, active=False):
        card = self.store.card(card_id)
        if not card or card.get('deleted_at'):
            raise ForkError('卡片不存在或已删除', 404)
        if active and card['work_state'] != 'active':
            raise ForkError('请先继续这张卡片，再使用 fork')
        if card['agent'] != 'codex':
            raise ForkError('目前仅支持 Codex fork', 400)
        return card

    def list(self, card_id):
        self.card(card_id)
        with self.store.connection() as con:
            return [dict(r) for r in con.execute(
                "SELECT * FROM fork_sessions WHERE card_id=? AND (ended=0 OR (reason IS NOT NULL AND reason!='user_ended')) "
                'ORDER BY created_at,id', (card_id,))]

    def selection(self, card_id):
        with self.store.connection() as con:
            row = con.execute("SELECT fork_selection_json FROM workbench_state WHERE profile='default'").fetchone()
            return (json.loads(row[0]) if row else {}).get(card_id, '')

    def select(self, card_id, fork_id):
        from _control_plane import _now, _json
        self.card(card_id)
        with self.store.transaction() as con:
            if fork_id:
                target = con.execute('SELECT * FROM fork_sessions WHERE id=? AND card_id=?',
                                     (fork_id, card_id)).fetchone()
                if not target or user_ended(target):
                    raise ForkError('fork 不属于这张卡片或已结束', 404)
            row = con.execute("SELECT fork_selection_json FROM workbench_state WHERE profile='default'").fetchone()
            selected = json.loads(row[0])
            if selected.get(card_id, '') != (fork_id or ''):
                selected[card_id] = fork_id or ''
                con.execute("UPDATE workbench_state SET fork_selection_json=?,revision=revision+1,updated_at=? WHERE profile='default'",
                            (_json(selected), _now()))
            if fork_id:
                con.execute("UPDATE fork_sessions SET phase='needs_user',revision=revision+1 WHERE id=? AND phase='done_unread'", (fork_id,))

    def create(self, card_id, source_id, request_id, *, conversation_id, generation):
        from _control_plane import _now
        if not request_id or len(request_id) > 160:
            raise ForkError('缺少创建请求标识', 400)
        card = self.card(card_id, active=True)
        with self.store.connection() as con:
            old = con.execute('SELECT * FROM fork_sessions WHERE request_id=?', (request_id,)).fetchone()
            if old:
                if old['card_id'] != card_id:
                    raise ForkError('创建请求属于另一张卡片')
                if user_ended(old):
                    raise ForkError('fork 已结束', 409)
                return dict(old)
        if int(generation) != card['generation']:
            raise ForkError('卡片已变化，请刷新后重试')
        if source_id:
            source = self.get(source_id)
            if not source or source['card_id'] != card_id:
                raise ForkError('fork 来源不属于这张卡片', 404)
            if user_ended(source):
                raise ForkError('已结束的 fork 不能作为来源', 409)
            path = source['transcript_path']
        else:
            if not conversation_id or conversation_id != card['current_conversation_id']:
                raise ForkError('主会话已变化或尚未就绪，请刷新后重试')
            source = next((r for r in card['conversations'] if r['id'] == conversation_id), {})
            path = source.get('transcript_path')
        proof = transcript_identity(path or '')
        if not proof:
            raise ForkError('来源尚无可恢复的 Codex 对话历史')
        cwd = str(card.get('worktree') or card.get('cwd') or '')
        if not Path(cwd).is_dir():
            raise ForkError('当前工作区不可用')
        now = _now()
        fid = 'fork-' + uuid.uuid4().hex
        with self.store.transaction() as con:
            current = con.execute('SELECT * FROM cards WHERE id=?', (card_id,)).fetchone()
            if current['deleted_at'] or current['work_state'] != 'active' or current['generation'] != int(generation):
                raise ForkError('卡片已变化，请刷新后重试')
            if not source_id and current['current_conversation_id'] != conversation_id:
                raise ForkError('主会话已变化，请刷新后重试')
            # The Card, not a mutable machine preference, owns the executable.
            launcher = current['launcher'] or 'codex'
            if launcher not in ('codex', 'codex-home'):
                raise ForkError('卡片的 Codex 命令不可用', 409)
            count = con.execute('SELECT COUNT(*) FROM fork_sessions WHERE card_id=?', (card_id,)).fetchone()[0]
            con.execute('INSERT INTO fork_sessions(id,card_id,request_id,name,source_session_id,source_path,cwd,launcher,created_at,updated_at) '
                        'VALUES(?,?,?,?,?,?,?,?,?,?)', (fid, card_id, request_id, f'fork {count + 1}', proof['sid'], proof['path'], cwd, launcher, now, now))
            self.store._event(con, 'AuxiliaryForkCreated', card_id=card_id,
                              payload={'fork_id': fid, 'source_session_id': proof['sid']})
        return self.get(fid)

    def update(self, fid, *, expected_revision=None, **fields):
        from _control_plane import _now
        allowed = {'name', 'phase', 'reason', 'ended', 'holder_id', 'driver_pid', 'driver_started_at', 'turn_id', 'observed_at'}
        if not fields or not set(fields) <= allowed:
            raise ValueError('invalid fork update')
        with self.store.transaction() as con:
            sql = ','.join(k + '=?' for k in fields)
            guard = '' if expected_revision is None else ' AND revision=?'
            args = (*fields.values(), _now(), fid)
            con.execute(f'UPDATE fork_sessions SET {sql},revision=revision+1,updated_at=? WHERE id=?' + guard,
                        args if expected_revision is None else (*args, expected_revision))

    def align_unbound_launcher(self, fid):
        """Repair an old unbound fork only after its previous holder is gone.

        A bound SID must keep the executable which created its rollout. The
        caller owns the exact holder check before reaching this command.
        """
        from _control_plane import _now
        with self.store.transaction() as con:
            row = con.execute('SELECT * FROM fork_sessions WHERE id=?', (fid,)).fetchone()
            if not row or row['ended'] or row['session_id']:
                return dict(row) if row else None
            card = con.execute('SELECT launcher FROM cards WHERE id=?', (row['card_id'],)).fetchone()
            launcher = card['launcher'] if card else None
            if launcher not in ('codex', 'codex-home'):
                raise ForkError('卡片的 Codex 命令不可用', 409)
            if row['launcher'] != launcher:
                con.execute('UPDATE fork_sessions SET launcher=?,revision=revision+1,updated_at=? WHERE id=?',
                            (launcher, _now(), fid))
                row = con.execute('SELECT * FROM fork_sessions WHERE id=?', (fid,)).fetchone()
            return dict(row)

    def hook(self, envelope, identity):
        """Exact-holder Hooks bind only auxiliary history; never Store.bind_session."""
        from _attention import _system_tab_disposition
        from _control_plane import _now
        fid = identity['identity_key']
        row = self.get(fid)
        if not row or identity.get('proof') != 'current_holder':
            raise ForkError('fork 缺少精确进程证据')
        self.card(row['card_id'], active=True)
        if identity.get('card_id') != row['card_id'] or row['ended']:
            raise ForkError('fork 归属已变化')
        if row['holder_id'] and row['holder_id'] != identity['holder_id']:
            raise ForkError('fork holder 已变化')
        incoming_path = str(envelope.get('transcript_path') or '')
        proof = transcript_identity(incoming_path) if incoming_path else None
        if proof and proof['sid'] == row['source_session_id']:
            raise ForkError('fork 未创建独立会话，拒绝绑定来源')
        if proof and not row['session_id'] and proof['meta'].get('forked_from_id') != row['source_session_id']:
            raise ForkError('会话历史没有匹配的 fork 来源')
        if (proof and row['session_id'] and proof['sid'] != row['session_id']
                and not (envelope.get('event') == 'SessionStart' and envelope.get('session_source') == 'clear')):
            return {'action': 'ignore'}
        if proof:
            with self.store.transaction() as con:
                current = con.execute('SELECT * FROM fork_sessions WHERE id=?', (fid,)).fetchone()
                if current['ended'] or (current['holder_id'] and current['holder_id'] != identity['holder_id']):
                    return {'action': 'ignore'}
                if current['revision'] != row['revision']:
                    return {'action': 'defer', 'retry_after': .1}
                if con.execute('SELECT 1 FROM conversations WHERE transcript_path=? OR canonical_upstream_id=?',
                               (proof['path'], 'codex::' + proof['sid'])).fetchone():
                    raise ForkError('该对话已经属于主 Agent')
                owner = con.execute('SELECT fork_id FROM fork_aliases WHERE sid=?', (proof['sid'],)).fetchone()
                if owner and owner[0] != fid:
                    raise ForkError('该对话已经属于另一个 fork')
                con.execute('INSERT OR IGNORE INTO fork_aliases(sid,fork_id) VALUES(?,?)', (proof['sid'], fid))
                cleared = envelope.get('event') == 'SessionStart' and envelope.get('session_source') == 'clear'
                con.execute('UPDATE fork_sessions SET session_id=?,transcript_path=?,holder_id=?,driver_pid=?,driver_started_at=?,'
                            "phase=CASE WHEN phase='starting' OR ? THEN 'needs_user' ELSE phase END,"
                            'turn_id=CASE WHEN ? THEN NULL ELSE turn_id END,revision=revision+1,updated_at=? WHERE id=?',
                            (proof['sid'], proof['path'], identity['holder_id'], identity['driver_pid'], identity['driver_started_at'], cleared, cleared, _now(), fid))
            row = self.get(fid)
        if not row['session_id']:
            return {'action': 'defer', 'retry_after': 1.0}
        if row['holder_id'] and row['holder_id'] != identity['holder_id']:
            raise ForkError('fork holder 已变化')
        # Resolve resumed raw aliases against this fork's canonical rollout only.
        disposition = _system_tab_disposition(envelope, current_session_id=row['session_id'],
            transcript_resolver=lambda _sid: row['transcript_path'])
        if disposition['action'] == 'record':
            at = str(envelope.get('observed_at') or _now())
            turn = str(envelope.get('turn_id') or '')
            if row['observed_at'] and at < row['observed_at']:
                return {'action': 'ignore'}
            if envelope.get('event') == 'Stop' and row['turn_id'] and turn != row['turn_id']:
                return {'action': 'ignore'}
            self.update(fid, expected_revision=row['revision'], phase=disposition['phase'], reason=disposition.get('reason'),
                        observed_at=at, turn_id=turn or row['turn_id'])
        return disposition
