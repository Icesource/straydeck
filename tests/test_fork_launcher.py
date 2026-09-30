"""New Card command selection and pinned Codex provider semantics."""
import contextlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bin'))
import _fork_launcher as launcher
from _agent import CodexAgent


def test_settings_save_preserves_other_config_and_rejects_missing_binary(tmp_path, monkeypatch):
    path = tmp_path / 'config.json'
    path.write_text(json.dumps({'lang': 'zh-CN'}))
    monkeypatch.setattr(launcher, 'executable', lambda name: '/bin/codex-home' if name == 'codex-home' else '/bin/codex')
    assert launcher.configured(tmp_path) == 'claude'
    state = launcher.save(tmp_path, 'codex-home', lambda _: contextlib.nullcontext())
    assert state == {'command': 'codex-home', 'available': {'claude': True, 'codex': True, 'codex-home': True}}
    assert json.loads(path.read_text()) == {'lang': 'zh-CN', 'default_card_command': 'codex-home'}
    with pytest.raises(ValueError):
        launcher.save(tmp_path, '../other', lambda _: contextlib.nullcontext())
    monkeypatch.setattr(launcher, 'executable', lambda name: None if name == 'codex-home' else '/bin/codex')
    with pytest.raises(FileNotFoundError):
        launcher.save(tmp_path, 'codex-home', lambda _: contextlib.nullcontext())
    assert launcher.configured(tmp_path) == 'codex-home'


def test_codex_home_fork_and_resume_keep_wrapper_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, 'executable', lambda name: '/bin/' + name)
    row = {'launcher': 'codex-home', 'session_id': None,
           'source_session_id': 'source', 'cwd': str(tmp_path)}
    fork = launcher.command(row, CodexAgent(), 'openai')
    assert fork[0] == '/bin/codex-home'
    assert fork[-4:] == ['fork', 'source', '--cd', str(tmp_path)]
    assert not any('model_provider=' in arg for arg in fork)
    resume = launcher.command({**row, 'session_id': 'child'}, CodexAgent(), 'openai')
    assert resume[-4:] == ['resume', 'child', '--cd', str(tmp_path)]
    assert not any('model_provider=' in arg for arg in resume)
    standard = launcher.command({**row, 'launcher': 'codex'}, CodexAgent(), 'openai')
    assert standard[:3] == ['/bin/codex', '-c', 'model_provider=openai']
    home_card = launcher.card_resume({'agent': 'codex', 'launcher': 'codex-home'}, CodexAgent(), 'child', 'openai')
    assert home_card[0] == '/bin/codex-home'
    assert not any('model_provider=' in arg for arg in home_card)
    standard_card = launcher.card_resume({'agent': 'codex', 'launcher': 'codex'}, CodexAgent(), 'child', 'openai')
    assert standard_card[:3] == ['/bin/codex', '-c', 'model_provider=openai']
