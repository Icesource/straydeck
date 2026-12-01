"""Explicit projection into native Agent instructions; never a prompt Hook."""
import importlib.util
from pathlib import Path
import threading
import time

from _context_library import ContextError, digest

_LOCK = threading.RLock()
ENTRY = '''## Personal context library

Before a coding or design task, use `stray context search "<task topic>" --applicable --json`
to discover relevant personal conventions, then `stray context read <id> --json` to read
needed rules (or --outline / --section for long documents). Search results are only
summaries. Current user instructions and project constraints take priority.
Use the stray-context skill when explicitly asked to distill discussions into rules;
only save when requested. An unavailable library must be reported, not invented.
The rules below are configured instructions, not proof that this session loaded
later updates. Project-scoped rules apply only to the named projects.
'''


def publish(library):
    with _LOCK:
        codex = library.home/'.codex'
        # Respect the effective Codex configuration in production only.
        import os
        if library.home == Path.home():
            codex = Path(os.environ.get('CODEX_HOME') or codex)
        override = codex/'AGENTS.override.md'
        target = override if override.exists() and override.read_text().strip() else codex/'AGENTS.md'
        paths = [library.home/'.claude/CLAUDE.md', target]
        spec = importlib.util.spec_from_file_location('stray_context_installer', Path(__file__).with_name('install-agent-context.py'))
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        try:
            body = library.publication_text()
            failure = ''
        except ContextError as error:
            body, failure = '', str(error)
        results = []
        for path in paths:
            error = failure
            if not error:
                try:
                    installer.update(path, start='<!-- stray:context-library START -->',
                                     end='<!-- stray:context-library END -->', body=body)
                except (OSError, ValueError) as exc:
                    error = str(exc)
            with library.store.transaction() as con:
                con.execute('INSERT OR REPLACE INTO context_publication VALUES(?,?,?,?)',
                            (str(path), digest(body) if not error else '', error, time.time()))
            results.append({'target': str(path), 'error': error})
        return {'ok': not any(r['error'] for r in results), 'targets': results,
                'notice': '已保存的旧会话上下文不会撤回；成功分发的指令在新会话加载'}
