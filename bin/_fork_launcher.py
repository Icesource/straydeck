"""Persist the default command for new Cards; preserve each Card's launcher."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

CHOICES = ('claude', 'codex', 'codex-home')


def executable(name: str) -> str | None:
    if name not in CHOICES:
        return None
    found = shutil.which(name)
    if found:
        return found
    # The macOS desktop host may have a smaller PATH than an interactive shell.
    if name == 'codex-home':
        candidate = Path.home() / '.local' / 'bin' / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def configured(cache_dir: Path) -> str:
    try:
        config = json.loads((cache_dir / 'config.json').read_text())
    except (OSError, ValueError, AttributeError):
        config = {}
    if not isinstance(config, dict):
        config = {}
    value = config.get('default_card_command')
    if value in CHOICES:
        return value
    legacy = config.get('default_agent')
    return legacy if legacy in ('claude', 'codex') else 'claude'


def settings(cache_dir: Path) -> dict:
    return {'command': configured(cache_dir),
            'available': {name: bool(executable(name)) for name in CHOICES}}


def save(cache_dir: Path, name: str, lock) -> dict:
    if name not in CHOICES:
        raise ValueError('未知新卡默认命令')
    if not executable(name):
        raise FileNotFoundError(f'{name} 未安装或不可执行')
    path = cache_dir / 'config.json'
    with lock('config'):
        try:
            value = json.loads(path.read_text())
            cfg = value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            cfg = {}
        cfg['default_card_command'] = name
        cfg.pop('fork_launcher', None)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2))
    return settings(cache_dir)


def command(row: dict, agent, provider: str) -> list[str]:
    """The chosen launcher is pinned to the fork, including later resumes."""
    name = row.get('launcher') or 'codex'
    path = executable(name)
    if not path:
        raise FileNotFoundError(f'{name} 未安装或不可执行')
    flags = (agent.resume_flags(row['session_id']) + ['--cd', row['cwd']]
             if row['session_id'] else agent.fork_flags(row['source_session_id'], cwd=row['cwd']))
    # codex-home is a trusted wrapper that pins its own profile/model/provider.
    if name == 'codex':
        flags = ['-c', 'model_provider=' + provider] + flags
    return [path, *flags]


def card_command(card: dict) -> str:
    """Pre-migration Cards used their Agent's ordinary executable."""
    return card.get('launcher') or ('codex' if card.get('agent') == 'codex' else 'claude')


def card_resume(card: dict, agent, sid: str, provider: str) -> list[str]:
    """Resume a Codex Card with its pinned command, not the current default."""
    name = card_command(card)
    if name not in ('codex', 'codex-home'):
        raise ValueError('Card is not a Codex Card')
    path = executable(name)
    if not path:
        raise FileNotFoundError(f'{name} 未安装或不可执行')
    flags = list(agent.resume_flags(sid))
    if name == 'codex':
        flags = ['-c', 'model_provider=' + provider, *flags]
    return [path, *flags]
