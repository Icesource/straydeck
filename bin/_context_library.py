"""DD-064 personal rules. The serve owner writes; CLI/UI only issue commands."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time
import uuid

MAX_BYTES = 1024 * 1024  # Bounded local HTTP/file reads, not a writing-style limit.


class ContextError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def migrate(con):
    for sql in (
        'CREATE TABLE IF NOT EXISTS context_rules (id TEXT PRIMARY KEY, revision INTEGER NOT NULL, data TEXT NOT NULL, updated_at REAL NOT NULL)',
        'CREATE TABLE IF NOT EXISTS context_versions (rule_id TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL, created_at REAL NOT NULL, PRIMARY KEY(rule_id,revision))',
        'CREATE TABLE IF NOT EXISTS context_operations (id TEXT PRIMARY KEY, digest TEXT NOT NULL, result TEXT NOT NULL)',
        'CREATE TABLE IF NOT EXISTS context_choices (session_key TEXT NOT NULL, rule_id TEXT NOT NULL, choice TEXT NOT NULL, PRIMARY KEY(session_key,rule_id))',
        'CREATE TABLE IF NOT EXISTS context_reads (session_key TEXT NOT NULL, rule_id TEXT NOT NULL, digest TEXT NOT NULL, section TEXT NOT NULL, read_at REAL NOT NULL, PRIMARY KEY(session_key,rule_id,digest,section))',
        'CREATE TABLE IF NOT EXISTS context_publication (target TEXT PRIMARY KEY, digest TEXT NOT NULL, error TEXT NOT NULL, updated_at REAL NOT NULL)',
    ):
        con.execute(sql)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def project_path(value):
    return str(Path(value).expanduser().resolve()).split('/.claude/worktrees/')[0] if value else ''


def sections(body):
    """Headings outside fenced code, stable within this content version."""
    result, fence = [], None
    for n, line in enumerate(body.splitlines(keepends=True)):
        marker = re.match(r'^\s{0,3}(`{3,}|~{3,})', line)
        if marker:
            token = marker[1]
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            continue
        heading = re.match(r'^(#{1,6})\s+(.+?)\s*#*\s*$', line) if fence is None else None
        if heading:
            result.append({'id': f'line-{n+1}', 'title': heading[2], 'level': len(heading[1]), 'line': n})
    return result


class Library:
    def __init__(self, store, home=None):
        self.store = store
        self.home = Path(home) if home else Path.home()

    def sources(self):
        found = {}
        for root in (self.home/'.codex/skills', self.home/'.agents/skills', self.home/'.claude/skills'):
            if not root.is_dir():
                continue
            for path in root.glob('*/SKILL.md'):
                real = path.resolve()
                if str(real) in found:
                    continue
                try:
                    content = self._file(real)
                    yaml = real.parent/'agents/openai.yaml'
                    manual = (yaml.is_file() and 'allow_implicit_invocation: false' in self._file(yaml)) or '普通开发不自动启用' in content
                    title = re.search(r'^name:\s*(.+)$', content, re.M)
                    found[str(real)] = {'path': str(real), 'title': title[1].strip() if title else path.parent.name, 'manual': bool(manual)}
                except (OSError, UnicodeError, ContextError):
                    continue
        return list(found.values())

    @staticmethod
    def _file(path):
        with path.open('rb') as handle:
            raw = handle.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ContextError('文档超过 1 MiB 读取上限，请拆为关联文档；原文件未修改')
        return raw.decode('utf-8')

    def materialize(self, rule):
        rule = dict(rule)
        rule['error'] = ''
        if rule.get('source_path'):
            try:
                path = Path(rule['source_path'])
                # Only registered skill paths are admitted at put; reads retain that exact path.
                rule['body'] = self._file(path)
            except (OSError, UnicodeError, ContextError) as error:
                rule['body'], rule['error'] = '', f'来源不可读：{error}'
        rule['digest'] = digest(rule.get('body', ''))
        rule['outline'] = sections(rule.get('body', ''))
        rule['characters'] = len(rule.get('body', ''))
        return rule

    def session(self, con, selector):
        if not selector:
            return None
        forks = con.execute("SELECT f.* FROM fork_sessions f JOIN cards c ON c.id=f.card_id WHERE (f.id=? OR f.session_id=? OR ('fork:' || f.id || ':' || f.session_id)=?) AND f.ended=0 AND c.deleted_at IS NULL", (selector, selector, selector)).fetchall()
        mains = con.execute('SELECT v.id,c.cwd,c.id AS card_id FROM conversations v JOIN cards c ON c.current_conversation_id=v.id WHERE (v.id=? OR v.canonical_upstream_id IN (?,?,?)) AND c.deleted_at IS NULL', (selector, selector, "codex::"+selector, "claude::"+selector)).fetchall()
        if len(forks) + len(mains) != 1:
            return None
        if forks:
            f = forks[0]
            if not f['session_id']:
                return None
            return {'key': 'fork:'+f['id']+':'+f['session_id'], 'card_id': f['card_id'], 'project': project_path(f['cwd'])}
        m = mains[0]
        return {'key': m['id'], 'card_id': m['card_id'], 'project': project_path(m['cwd'])}

    def view(self, *, query='', tags=None, session='', project='', applicable=False):
        with self.store.connection() as con:
            binding = self.session(con, session)
            values = [json.loads(r['data']) for r in con.execute('SELECT data FROM context_rules ORDER BY updated_at DESC,id')]
            choices = dict(con.execute('SELECT rule_id,choice FROM context_choices WHERE session_key=?', (binding['key'],))) if binding else {}
            reads = [dict(r) for r in con.execute('SELECT * FROM context_reads WHERE session_key=?', (binding['key'],))] if binding else []
        project = binding['project'] if binding else project_path(project)
        items = []
        for value in values:
            row = self.materialize(value)
            choice = choices.get(row['id'], 'auto')
            scope = not row['projects'] or any(project == root or project.startswith(root.rstrip('/')+'/') for root in row['projects'])
            eligible = row['enabled'] and choice != 'exclude' and (choice == 'include' or (scope and row['mode'] != 'manual'))
            row.update(choice=choice, applicable=eligible, reason=('当前会话补充' if choice == 'include' else '当前会话排除' if choice == 'exclude' else '项目范围不匹配' if not scope else '手动使用' if row['mode'] == 'manual' else '候选适用 · '+(row['condition'] or '通用约定')))
            row['reads'] = [{'section': r['section'], 'read_at': r['read_at']} for r in reads if r['rule_id'] == row['id'] and r['digest'] == row['digest']]
            haystack = encoded([row['title'], row['summary'], row['tags'], row.get('body', '')]).casefold()
            if all(word in haystack for word in query.casefold().split()) and set(tags or []).issubset(row['tags']) and (not applicable or eligible):
                items.append({k: v for k, v in row.items() if k != 'body'})
        return {'items': items, 'binding': binding, 'binding_status': 'bound' if binding else 'unbound', 'publication': self.publication_status()}

    def read(self, rid, *, outline=False, section='', session='', record=False):
        with self.store.connection() as con:
            row = con.execute('SELECT data FROM context_rules WHERE id=?', (rid,)).fetchone()
        if not row:
            raise ContextError('规则不存在', 404)
        value = self.materialize(json.loads(row['data']))
        if value['error']:
            raise ContextError(value['error'], 409)
        if outline:
            value.pop('body')
        elif section:
            headings = value['outline']
            index = next((i for i, h in enumerate(headings) if h['id'] == section), None)
            if index is None:
                raise ContextError('章节不存在，请重新读取目录', 404)
            h = headings[index]
            end = next((x['line'] for x in headings[index+1:] if x['level'] <= h['level']), None)
            value['body'] = ''.join(value['body'].splitlines(keepends=True)[h['line']:end])
        value['section'] = section or 'full'
        value['binding_status'] = 'unbound'
        if record and not outline:
            with self.store.transaction() as con:
                binding = self.session(con, session)
                if binding:
                    con.execute('INSERT OR REPLACE INTO context_reads VALUES(?,?,?,?,?)', (binding['key'], rid, value['digest'], value['section'], time.time()))
                    value['binding_status'] = 'bound'
        return value

    def put(self, data, operation_id):
        if not isinstance(data, dict) or not isinstance(operation_id, str) or not operation_id:
            raise ContextError('需要规则对象和 operation_id')
        signature = digest(encoded(data))
        with self.store.transaction() as con:
            oldop = con.execute('SELECT * FROM context_operations WHERE id=?', (operation_id,)).fetchone()
            if oldop:
                if oldop['digest'] != signature:
                    raise ContextError('操作 ID 已被不同内容使用', 409)
                return json.loads(oldop['result'])
            rid = data.get('id') or 'rule::'+str(uuid.uuid4())
            old = con.execute('SELECT * FROM context_rules WHERE id=?', (rid,)).fetchone()
            if old and data.get('revision') != old['revision']:
                raise ContextError('规则已被修改，请重新加载后合并修改', 409)
            if not old and data.get('id'):
                raise ContextError('更新的规则不存在', 404)
            value = {k: data.get(k, '') for k in ('title', 'summary', 'body', 'condition', 'source_path')}
            if any(not isinstance(v, str) for v in value.values()):
                raise ContextError('标题、摘要和正文必须是文本')
            if not value['title'].strip() or not value['summary'].strip():
                raise ContextError('标题和摘要不能为空')
            if len(value['summary']) > 300:
                raise ContextError('摘要最多 300 字；完整内容请放入正文')
            if len(value['body'].encode()) > MAX_BYTES:
                raise ContextError('正文超过 1 MiB，请拆为关联文档')
            for k in ('tags', 'projects', 'sources'):
                raw = data.get(k, [])
                if not isinstance(raw, list) or any(not isinstance(x, str) for x in raw):
                    raise ContextError(k+' 必须是文本数组')
                value[k] = list(dict.fromkeys(x.strip() for x in raw if x.strip()))
            value['projects'] = [project_path(p) for p in value['projects']]
            value['mode'] = data.get('mode', 'on_demand')
            if value['mode'] not in ('always', 'on_demand', 'manual') or not isinstance(data.get('enabled', True), bool):
                raise ContextError('加载方式或启用状态不合法')
            value['enabled'] = data.get('enabled', True)
            if value['source_path']:
                source = next((s for s in self.sources() if s['path'] == value['source_path']), None)
                previous = json.loads(old['data']) if old else {}
                if not source and previous.get('source_path') != value['source_path']:
                    raise ContextError('请选择本机已发现的 Skill 文件')
                if source and source['manual'] and value['mode'] != 'manual':
                    raise ContextError('源 Skill 明确禁止自动调用；请先修改源文件的触发约定，库不会覆盖它')
                value['body'] = ''
            elif not value['body'].strip():
                raise ContextError('正文不能为空')
            value.update(id=rid, revision=(old['revision']+1 if old else 1), updated_at=time.time())
            con.execute('INSERT OR REPLACE INTO context_rules VALUES(?,?,?,?)', (rid, value['revision'], encoded(value), value['updated_at']))
            con.execute('INSERT INTO context_versions VALUES(?,?,?,?)', (rid, value['revision'], encoded(value), value['updated_at']))
            result = {'ok': True, 'id': rid, 'revision': value['revision'], 'publication': 'pending', 'warning': '正文较长，可按目录读取' if len(value['body']) > 2000 else ''}
            con.execute('INSERT INTO context_operations VALUES(?,?,?)', (operation_id, signature, encoded(result)))
        return result

    def history(self, rid):
        with self.store.connection() as con:
            return {'items': [json.loads(r[0]) for r in con.execute('SELECT data FROM context_versions WHERE rule_id=? ORDER BY revision DESC', (rid,))]}

    def choose(self, selector, rid, choice):
        if choice not in ('auto', 'include', 'exclude'):
            raise ContextError('选择必须为 auto/include/exclude')
        with self.store.transaction() as con:
            binding = self.session(con, selector)
            if not binding:
                raise ContextError('会话尚未绑定或已经切换，不能保存会话设置', 409)
            if not con.execute('SELECT 1 FROM context_rules WHERE id=?', (rid,)).fetchone():
                raise ContextError('规则不存在', 404)
            con.execute('INSERT OR REPLACE INTO context_choices VALUES(?,?,?)', (binding['key'], rid, choice))
        return {'ok': True}

    def open_source(self, rid):
        import subprocess
        import sys
        value = self.read(rid)
        path = value.get('source_path')
        if not path:
            raise ContextError('这条规则没有外部源文件')
        if sys.platform != 'darwin':
            raise ContextError('当前服务不在 macOS，请使用显示的源文件路径打开')
        subprocess.run(['open', '-t', path], check=True, timeout=10, capture_output=True)
        return {'ok': True, 'path': path}

    def publication_status(self):
        with self.store.connection() as con:
            rows = [dict(r) for r in con.execute('SELECT * FROM context_publication')]
        try:
            expected = digest(self.publication_text())
        except ContextError:
            expected = None
        for row in rows:
            row['stale'] = row['digest'] != expected
        return rows

    def publication_text(self):
        with self.store.connection() as con:
            values = [self.materialize(json.loads(r[0])) for r in con.execute('SELECT data FROM context_rules ORDER BY id')]
        values = [r for r in values if r['enabled'] and r['mode'] == 'always']
        if any(r['error'] for r in values):
            raise ContextError('常驻规则来源不可读，尚未分发')
        if any(len(r['body']) > 1000 for r in values) or sum(len(r['body']) for r in values) > 4000:
            raise ContextError('内容已保存；常驻正文限单条 1,000 字、合计 4,000 字，请精简或改为按需读取后再分发')
        from _context_publish import ENTRY
        return ENTRY + ''.join('\n### '+r['title']+'\n适用范围：'+(', '.join(r['projects']) or '全局')+'；'+r['condition']+'\n'+r['body']+'\n' for r in values)
