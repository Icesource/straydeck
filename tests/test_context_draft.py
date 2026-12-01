"""AI creates reviewable drafts; source authority and writes stay deterministic."""
import json
from pathlib import Path
import sys
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bin'))
import _context_draft as ai
from _context_library import Library, ContextError
from _control_plane import Store


@pytest.fixture
def lib(tmp_path):
    store = Store(tmp_path / 'cache/control-plane.sqlite')
    store.initialize()
    return Library(store, tmp_path / 'home')


def output(**changes):
    return dict(title='核心方法说明调用契约', summary='修改 Java 核心方法时说明约束',
                tags=['编码', 'Java', '注释'], condition='修改 Java 核心方法时',
                body='## 约定\n解释调用约束；保留自解释代码。', **changes)


def worker(monkeypatch, response, rc=0):
    calls=[]
    def run(agent, prompt, **kwargs):
        calls.append((prompt, kwargs))
        return {'usage': {'input_tokens': 123}}, response, rc, .2
    monkeypatch.setattr(ai._agent, 'run_worker', run)
    return calls


def test_text_draft_generates_metadata_without_saving_or_publishing(lib, monkeypatch):
    response=output();response.update(projects=['/invented'],mode='always',id='invented')
    calls=worker(monkeypatch,json.dumps(response))
    result=ai.draft(lib,text='注释说明调用约束；保留自解释代码。')
    assert result['rule']['tags']==['编码','Java','注释']
    assert result['rule']['mode']=='on_demand' and result['rule']['projects']==[]
    assert 'id' not in result['rule']
    assert '保留自解释代码' in result['rule']['body']
    assert result['preview']['outline'][0]['title']=='约定'
    assert '注释说明调用约束' in calls[0][0]
    assert lib.view()['items']==[] and lib.publication_status()==[]
    cost=json.loads((lib.store.path.parent/'cost_log.jsonl').read_text())
    assert cost['layer']=='context.draft' and cost['ok'] and cost['input_tokens']==123


def test_skill_draft_keeps_original_body_and_manual_restriction(lib, monkeypatch):
    p=lib.home/'.agents/skills/comments/SKILL.md';p.parent.mkdir(parents=True)
    p.write_text('---\nname: comments\n---\n普通开发不自动启用\n## 原文\n不要机械补注释。')
    response=output();response['body']={'invalid':'ignored for external reference'}
    worker(monkeypatch,'```json\n'+json.dumps(response)+'\n```')
    result=ai.draft(lib,source_path=str(p))
    assert result['rule']['body']=='' and result['rule']['source_path']==str(p)
    assert result['rule']['mode']=='manual' and result['preview']['body']==p.read_text()
    assert lib.view()['items']==[]


@pytest.mark.parametrize('response,rc',[('not json',0),('[]',0),('{}',0),('timeout',124),('credentials failure',1)])
def test_failed_draft_does_not_save_and_retry_is_possible(lib,monkeypatch,response,rc):
    worker(monkeypatch,response,rc)
    with pytest.raises(ContextError):ai.draft(lib,text='规则资料')
    assert lib.view()['items']==[]
    worker(monkeypatch,json.dumps(output()))
    assert ai.draft(lib,text='规则资料')['rule']['title']


def test_source_must_be_discovered_before_worker_runs(lib,monkeypatch):
    calls=worker(monkeypatch,json.dumps(output()))
    with pytest.raises(ContextError,match='重新选择'):ai.draft(lib,source_path='/private/unknown.md')
    with pytest.raises(ContextError,match='先写下'):ai.draft(lib,text=' ')
    assert calls==[]
