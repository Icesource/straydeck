"""Rules survive retries/restarts, preserve long content and bind exact conversations."""
import json
from pathlib import Path
import sys
import uuid
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'bin'))
from _control_plane import Store, ControlPlaneError
from _context_library import Library, ContextError
from _context_api import ContextAPI
from _context_publish import publish

@pytest.fixture
def env(tmp_path):
    store=Store(tmp_path/'control-plane.sqlite');store.initialize()
    return Library(store, tmp_path/'home')

def rule(**changes):
    return dict(title='Java 注释',summary='修改核心 Java 方法时说明契约',body='## 规则\n说明约束\n## 示例\n实例',tags=['编码','Java','注释'],projects=[],sources=[],condition='修改 Java 方法时',mode='on_demand',enabled=True,**changes)

def put(lib,data=None,op=None):
    return lib.put(data or rule(),op or str(uuid.uuid4()))

def bind(lib, sid, cid=None):
    store=lib.store
    card=cid or store.create_card(name='test',agent='codex',cwd='/code/project',idempotency_key=sid)['card_id']
    conv='conversation::'+sid
    with store.transaction() as con:
        con.execute('INSERT INTO conversations VALUES(?,?,?,?,?,?,?)',(conv,card,'codex','codex::'+sid,'/tmp/'+sid,'startup','today'))
        con.execute('UPDATE cards SET current_conversation_id=? WHERE id=?',(conv,card))
    return card,conv

def test_create_update_retry_conflict_and_history(env):
    data=rule();a=put(env,data,'op');assert put(env,data,'op')==a
    assert len(env.view()['items'])==1
    update={**data,**{k:a[k] for k in ('id','revision')},'title':'新的标题'}
    b=put(env,update);assert b['revision']==2
    with pytest.raises(ContextError,match='已被修改'):put(env,update)
    with pytest.raises(ContextError,match='不同内容'):put(env,update,'op')
    assert len(env.history(a['id'])['items'])==2
    assert Library(Store(env.store.path),env.home).read(a['id'])['title']=='新的标题'

def test_long_document_preserved_and_headings_ignore_code(env):
    text='## 约定\n'+('中文'*3000)+'\n```java\n# fake heading\n```\n## 示例\nend'
    data=rule();data['body']=text
    a=put(env,data);result=env.read(a['id'])
    assert result['body']==text
    assert len(result['outline'])==2
    assert env.read(a['id'],section=result['outline'][1]['id'])['body']=='## 示例\nend'
    assert 'body' not in env.read(a['id'],outline=True)
    data['summary']='x'*301
    with pytest.raises(ContextError,match='300'):put(env,data)

def test_tags_scope_manual_and_session_choices(env):
    a=put(env);data=rule();data.update(title='手动',mode='manual');manual=put(env,data)
    data=rule();data.update(title='另一个项目',projects=['/code/other']);put(env,data)
    card,main=bind(env,'main')
    with env.store.transaction() as con:
        con.execute("INSERT INTO fork_sessions(id,card_id,request_id,name,source_session_id,source_path,cwd,session_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",('fork::one',card,'req','fork','main','/tmp/main','/code/project','fork-sid','today','today'))
    assert len(env.view(tags=['编码','注释'])['items'])==3
    assert [r['id'] for r in env.view(session='main',applicable=True)['items']]==[a['id']]
    env.choose(main,a['id'],'exclude');env.choose(main,manual['id'],'include')
    assert [r['id'] for r in env.view(session=main,applicable=True)['items']]==[manual['id']]
    assert [r['id'] for r in env.view(session='fork-sid',applicable=True)['items']]==[a['id']]
    assert env.view(session=card)['binding_status']=='unbound'
    bind(env,'next',card)
    with pytest.raises(ContextError):env.choose(main,a['id'],'include')
    assert [r['id'] for r in env.view(session='next',applicable=True)['items']]==[a['id']]

def test_section_read_proof_is_versioned_and_ui_preview_not_ack(env):
    a=put(env);_,main=bind(env,'main')
    env.read(a['id'],session=main)
    assert env.view(session=main)['items'][0]['reads']==[]
    result=env.read(a['id'],section='line-1',session=main,record=True)
    assert result['binding_status']=='bound'
    assert env.view(session=main)['items'][0]['reads'][0]['section']=='line-1'
    data=rule();data.update(id=a['id'],revision=1,body='new text');put(env,data)
    assert env.view(session=main)['items'][0]['reads']==[]

def test_publication_preserves_user_text_and_blocks_budget(env):
    path=env.home/'.codex/AGENTS.override.md';path.parent.mkdir(parents=True);path.write_text('my instructions\n')
    data=rule();data.update(mode='always');a=put(env,data)
    assert publish(env)['ok']
    assert path.read_text().startswith('my instructions\n')
    assert '说明约束' in path.read_text()
    prior=path.read_text();assert publish(env)['ok'];assert path.read_text()==prior
    data.update(id=a['id'],revision=1,body='大'*1001);put(env,data)
    assert not publish(env)['ok'];assert path.read_text()==prior
    assert env.read(a['id'])['body']=='大'*1001
    data.update(revision=2,mode='on_demand');put(env,data)
    assert publish(env)['ok'];assert '说明约束' not in path.read_text()

def test_reference_keeps_file_authority_and_manual_constraint(env):
    path=env.home/'.codex/skills/test/SKILL.md';path.parent.mkdir(parents=True);path.write_text('普通开发不自动启用\n## 原文\n规则')
    source=env.sources()[0];assert source['manual']
    data=rule();data.update(source_path=source['path'])
    with pytest.raises(ContextError,match='禁止自动'):put(env,data)
    data['mode']='manual';a=put(env,data)
    assert env.read(a['id'])['body']==path.read_text()
    path.write_text('新的原文');assert env.read(a['id'])['body']=='新的原文'
    path.unlink();assert env.view()['items'][0]['error']
    with pytest.raises(ContextError):env.read(a['id'])

def test_upgrade_requires_explicit_owner_migration(env):
    a=put(env)
    with env.store.transaction() as con:con.execute('PRAGMA user_version=23')
    with pytest.raises(ControlPlaneError):env.store.initialize()
    env.store.initialize(allow_migrate=True)
    assert env.read(a['id'])['title']=='Java 注释'

class Handler(ContextAPI):
    def __init__(self,store):self.store=store
    def _context_store(self):return self.store
    def _reply(self,status,body):return status,body

def test_http_shared_commands_and_failed_publication_are_not_failed_save(env,monkeypatch):
    monkeypatch.setenv('STRAY_CONTEXT_HOME',str(env.home))
    handler=Handler(env.store)
    data=rule();data.update(mode='always',body='大'*1001)
    status,value=handler._handle_context({'action':'put','rule':data,'operation_id':'one'})
    assert status==200 and value['ok'] and not value['publication']['ok']
    assert handler._handle_context({'action':'list'})[1]['items'][0]['title']=='Java 注释'
    assert handler._handle_context({'action':'read','id':value['id']})[1]['body']=='大'*1001
    assert handler._handle_context({'action':'choose','session':'unknown','id':value['id'],'choice':'exclude'})[0]==409

def test_aggregate_budget_and_project_descendants(env):
    saved=[]
    for i in range(5):
        data=rule();data.update(title=str(i),mode='always',body='字'*900,projects=['/code/project'])
        saved.append(put(env,data))
    assert len(env.view(project='/code/project/src',applicable=True)['items'])==5
    assert env.view(project='/code/project-other',applicable=True)['items']==[]
    assert not publish(env)['ok']
    last=env.read(saved[-1]['id']);last['enabled']=False;put(env,last)
    assert publish(env)['ok']

def test_external_change_marks_publication_stale_without_rewriting_file(env):
    path=env.home/'.agents/skills/short/SKILL.md';path.parent.mkdir(parents=True);path.write_text('小规则')
    data=rule();data.update(source_path=str(path),mode='always');put(env,data)
    assert publish(env)['ok']
    instructions=env.home/'.codex/AGENTS.md';before=instructions.read_text()
    path.write_text('修改后的小规则')
    assert all(r['stale'] for r in env.view()['publication'])
    assert instructions.read_text()==before


def test_native_instruction_symlink_and_user_permissions_preserved(env):
    external=env.home/'my-instructions.md';external.parent.mkdir(parents=True);external.write_text('我的偏好\n');external.chmod(0o640)
    target=env.home/'.codex/AGENTS.md';target.parent.mkdir();target.symlink_to(external)
    put(env);assert publish(env)['ok']
    assert target.is_symlink() and external.read_text().startswith('我的偏好\n')
    assert external.stat().st_mode & 0o777==0o640

def test_bound_fork_selector_cannot_write_into_replaced_conversation(env):
    a=put(env);card,_=bind(env,'main')
    with env.store.transaction() as con:
        con.execute("INSERT INTO fork_sessions(id,card_id,request_id,name,source_session_id,source_path,cwd,session_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",('fork::one',card,'req','fork','main','/tmp/main','/code/project','old','today','today'))
    key=env.view(session='fork::one')['binding']['key']
    env.choose(key,a['id'],'include')
    with env.store.transaction() as con:con.execute("UPDATE fork_sessions SET session_id='new' WHERE id='fork::one'")
    with pytest.raises(ContextError,match='已经切换'):env.choose(key,a['id'],'exclude')
    assert env.view(session='fork::one')['items'][0]['choice']=='auto'
