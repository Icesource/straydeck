"""Resource changes survive quiet Cards/restarts without owning Agent attention."""
import copy
import json
import sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bin'))
from _control_plane import Store, ControlPlaneError
from _resource_inbox import Inbox, discover, artifact_key
from _resource_watch_provider import observe

ART = {'url':'https://code.example.com/group/repo/codereview/12345', 'title':'Kryo 修复',
       'provenance':['delivery_declaration']}

def fact(state='running', note='原评论', cid='c1', commit='a'*40):
    return {'status':'pending','title':'Kryo 修复','url':ART['url'],'gates':{'ci':{'state':state}},
            'ci':{'commit':commit,'checks':[{'id':'run1','name':'单测','state':state,'url':'https://ci.example/run/1','description':'验证'}]},
            'comments':{cid:{'text':note,'resolved':False,'author':'reviewer','updated_at':'t1','url':''}},'errors':{}}

@pytest.fixture
def env(tmp_path):
    store=Store(tmp_path/'control-plane.sqlite');store.initialize()
    parent=store.create_card(name='父卡',idempotency_key='p')['card_id']
    card=store.create_card(name='子卡',parent_id=parent,idempotency_key='c')['card_id']
    inbox=Inbox(store);inbox.register([(card,ART)])
    return store,inbox,parent,card

def record(inbox, value, now):
    target=inbox.due(now=now)[0]
    inbox.record(target,value,now=now)


def test_schema_upgrade_only_at_startup_and_preserves_marks(env):
    store,_,_,_=env
    with store.transaction() as con:
        for table in ('resource_inbox','resource_watch_cards','resource_watches'):
            con.execute('DROP TABLE '+table)
        con.execute('PRAGMA user_version=22')
    with pytest.raises(ControlPlaneError):store.initialize()
    store.initialize(allow_migrate=True)
    assert Inbox(store).view()['items']==[]
    assert len(store.cards())==2


def test_first_observation_quiet_followup_dedup_read_and_restart(env):
    store,inbox,parent,card=env
    inbox.register([(parent,ART)])
    before=store.card(card)
    assert len(inbox.due(now=1))==1
    record(inbox,fact(),1)
    assert inbox.counts()['unread_count']==0
    target=inbox.due(now=200)[0]
    inbox.record(target,fact('success',note='新意见',cid='c2'),now=200)
    assert inbox.record(target,fact('success'),now=201) is False
    view=Inbox(Store(store.path)).view()
    assert len(view['items'])==1 and len(view['items'][0]['cards'])==2
    assert {e['kind'] for e in view['items'][0]['changes']}=={'ci_summary','comment'}
    inbox.mark_read([view['items'][0]['id']])
    record(inbox,fact('success',note='新意见',cid='c2'),400)
    assert inbox.counts()['unread_count']==0
    assert len(inbox.view()['items'])==1
    after=store.card(card)
    for k in ('revision','agent_activity','work_state','parent_id'):
        assert after[k]==before[k]


def test_archive_during_fetch_rejects_result_and_shared_mr_continues(env):
    store,inbox,parent,card=env
    record(inbox,fact(),1)
    target=inbox.due(now=200)[0]
    store.apply_lifecycle(card,'CardArchived',event_id='archive')
    assert inbox.record(target,fact('success'),now=200) is False
    assert inbox.due(now=500)==[]
    inbox.register([(parent,ART)])
    record(inbox,fact('success'),500)
    assert len(inbox.view()['items'])==1
    store.apply_lifecycle(parent,'CardArchived',event_id='archive-parent')
    assert len(inbox.view()['items'])==1  # history remains
    assert inbox.due(now=1000)==[]


def test_errors_do_not_complete_ci_and_recovery_keeps_baseline(env):
    _,inbox,_,_=env
    record(inbox,fact(),1)
    partial=fact();partial['ci']=None;partial['comments']=None
    partial['errors']={'ci':'timeout','comments':'timeout'}
    record(inbox,partial,200)
    assert inbox.view()['items']==[]
    inbox.record(inbox.due(now=400)[0],error='offline',now=400)
    assert inbox.due(now=401)==[]
    assert inbox.view()['watches'][0]['error']=='offline'
    record(inbox,fact('success'),1000)
    assert inbox.view()['items'][0]['changes'][0]['text']=='CI 全部成功 · 1 项成功'


def test_new_commit_and_same_comment_count_are_not_missed(env):
    _,inbox,_,_=env
    record(inbox,fact('success'),1)
    record(inbox,fact('failed',cid='c2',commit='b'*40),200)
    changes=inbox.view()['items'][0]['changes']
    assert len(changes)==2
    assert changes[0]['commit']=='b'*40
    assert changes[1]['comment_id']=='c2'
    resolved=fact('failed',cid='c2',commit='b'*40);resolved['comments']['c2']['resolved']=True
    record(inbox,resolved,400)
    record(inbox,fact('failed',cid='c2',commit='b'*40),600)
    assert inbox.view()['items'][0]['changes'][0]['text']=='讨论重新打开'


def test_watch_survives_dashboard_disappearance_and_weak_refs_not_admitted(env,tmp_path):
    store,inbox,_,card=env
    store.bind_session(card_id=card,sid='owned-sid',agent='codex',event_id='bind')
    summaries=tmp_path/'summaries';summaries.mkdir()
    (summaries/'owned-sid.md').write_text('---\nartifacts:\n  - type: mr\n    title: 交付\n    url: '+ART['url']+'\n---\n摘要')
    (summaries/'external.md').write_text((summaries/'owned-sid.md').read_text())
    found=discover(store,tmp_path,{'workspaces':[{'initiatives':[{'id':card,'artifacts':[dict(ART,provenance=['transcript'])]}]}]})
    assert len(found)==1 and found[0][0]==card
    inbox.register(found)
    inbox.register(discover(store,tmp_path,{}))
    assert len(inbox.due(now=1))==1


def test_read_only_specific_ids_and_deleted_cards_not_in_inbox(env):
    store,inbox,_,card=env
    record(inbox,fact(),1);record(inbox,fact('success'),200)
    message=inbox.view()['items'][0]
    record(inbox,fact('failed'),400)
    inbox.mark_read([message['id']])
    assert inbox.counts()['unread_count']==1
    assert len(inbox.view(unread=True)['items'])==1
    with pytest.raises(ValueError):inbox.mark_read('all')
    store.apply_lifecycle(card,'CardDeleted',event_id='delete')
    assert inbox.view()['items']==[] and inbox.counts()['unread_count']==0


def test_ai_failure_cannot_hide_message_or_change_read_state(env):
    _,inbox,_,_=env
    record(inbox,fact(),1);record(inbox,fact('success',note='新意见'),200)
    def fail(_):raise RuntimeError('offline')
    inbox.summarize_one(fail)
    message=inbox.view()['items'][0]
    assert message['ai_state']=='failed' and message['read_at'] is None
    assert message['changes'][0]['kind']=='ci_summary'


def test_feed_reports_pending_then_pushes_grouped_changes_without_reading(env):
    store,inbox,_,card=env
    first=inbox.signal()
    assert inbox.feed()['pending_count']==1
    record(inbox,fact(),1)
    assert inbox.signal()!=first
    assert inbox.feed()['items']==[] and inbox.feed()['pending_count']==0
    record(inbox,fact('failed',note='新意见'),200)
    feed=inbox.feed()
    assert feed['items'][0]['summary']=='CI：1 项失败 · 0 项成功 · 1 条评论变化'
    assert feed['items'][0]['cards'][0]['id']==card
    assert feed['items'][0]['url']==ART['url']
    assert feed['items'][0]['repo']=='group/repo'
    assert 'changes' not in feed['items'][0]  # compact notifications do not send full discussions
    before=inbox.signal()
    inbox.mark_read([feed['items'][0]['id']])
    assert inbox.signal()!=before and inbox.feed()['items']==[]
    store.apply_lifecycle(card,'CardArchived',event_id='archive-feed')
    assert inbox.feed()['tracking_count']==0


def test_initial_checks_prefer_current_and_recent_cards_over_old_closed_artifacts(env):
    store,inbox,parent,card=env
    older=dict(ART,url=ART['url'].replace('12345','1'))
    closed=dict(ART,url=ART['url'].replace('12345','2'),status='merged')
    inbox.register([(parent,older),(card,closed)])
    with store.transaction() as con:
        con.execute("UPDATE cards SET updated_at='2020-01-01' WHERE id=?",(parent,))
    assert [x['artifact']['ref_id'] for x in inbox.due(now=1)]==['12345','1','2']
    assert inbox.due(now=1,limit=1,foreground_ids={'codereview:1'})[0]['artifact']['ref_id']=='1'


def provider_run(*, unstable=False, cap=False, wrong_commit=False, old_checks=False, truncated=False):
    heads=[];calls=[]
    def run(args):
        calls.append(args)
        if 'commits' in args:
            heads.append(1);return json.dumps([{'id':('b' if unstable and len(heads)>1 else 'a')*40}])
        if 'view' in args:
            return json.dumps({'mergeRequest':{'state':'opened','title':'MR','sourceBranch':'feature', 'webUrl':ART['url']},
                'ciTasks':[{'id':i+1,'name':'测试','state':'success','targetUrl':'https://ci.example/run/1'} for i in range(100 if cap else 1)]})
        if 'commit' in args:
            return json.dumps({'commitSha':('b' if wrong_commit else 'a')*40,'page':1,'perPage':100,
                'totalCount':101 if truncated else 1,
                'statuses':[{'id':2 if old_checks else 1,'name':'测试','state':'success','targetUrl':'https://ci.example/run/1'}]})
        if 'status' in args:return json.dumps({'checks':[{'checkType':'approver_number','checkResult':False}]})
        if '--unresolved' in args:return json.dumps([{'id':1}])
        return json.dumps([{'id':1,'note':'意见','closed':0,'author':{'name':'评审人'}}])
    return run,calls


def test_provider_real_aone_shapes_and_version_bracketing():
    _,art=artifact_key(ART)
    run,calls=provider_run()
    result=observe(art,run)
    assert result['ci']['commit']=='a'*40
    assert result['gates']['comments']['summary']=='1 条未解决讨论'
    assert result['gates']['review']['state']=='pending'
    assert result['comments']['1']['resolved'] is False
    assert sum('commits' in c for c in calls)==2


@pytest.mark.parametrize('options',[{'unstable':True},{'cap':True},{'wrong_commit':True},{'old_checks':True},{'truncated':True}])
def test_uncertain_ci_never_presents_success(options):
    _,art=artifact_key(ART);run,_=provider_run(**options)
    result=observe(art,run)
    assert result['ci'] is None and result['gates']['ci']['state']=='unknown'
    assert result['comments'] is not None


def test_ci_waits_for_whole_round_and_reports_all_checks_once(env):
    _,inbox,_,_=env
    def round(unit,scan,e2e='success'):
        value=fact(unit)
        value['ci']['checks'] += [
            {'id':'scan','name':'SOC 安全扫描','state':scan,'url':'https://ci.example/scan','description':''},
            {'id':'e2e','name':'HSF E2E [11,8]','state':e2e,'url':'https://ci.example/e2e','description':''},
        ]
        return value
    record(inbox,round('running','running'),1)
    record(inbox,round('success','running'),200)
    assert inbox.view()['items']==[]  # even successful UT waits for the whole MR round
    record(inbox,round('success','success'),400)
    item=inbox.view()['items'][0]
    assert item['changes']==[{'kind':'ci_summary','text':'CI 全部成功 · 3 项成功','commit':'a'*40,'total':3,'issues':[]}]
    assert item['ai_state']=='skipped'  # no AI paragraph for a one-line result
    record(inbox,round('success','success'),600)
    assert len(inbox.view()['items'])==1  # unchanged complete observations cannot repeat the result
    record(inbox,round('success','running'),800)
    record(inbox,round('success','success'),1000)
    assert len(inbox.view()['items'])==2  # any check rerun, including a scan, forms a new observed round


def test_ci_summary_names_only_unsuccessful_checks_and_keeps_their_links(env):
    _,inbox,_,_=env
    start=fact();start['ci']['checks'].append({'id':'e2e','name':'端到端测试','state':'pending','url':'https://ci.example/e2e','description':''})
    record(inbox,start,1)
    end=copy.deepcopy(start)
    end['ci']['checks'][0]['state']='success'
    end['ci']['checks'][1]['state']='failed'
    record(inbox,end,200)
    event=inbox.view()['items'][0]['changes'][0]
    assert event['text']=='CI：1 项失败 · 1 项成功'
    assert event['issues']==[{'name':'端到端测试','state':'失败','url':'https://ci.example/e2e'}]
    record(inbox,end,400)
    assert len(inbox.view()['items'])==1


@pytest.mark.parametrize('state,label',[('canceled','取消'),('skipped','跳过'),('neutral','跳过')])
def test_finished_non_success_checks_are_not_reported_as_success(env,state,label):
    _,inbox,_,_=env
    record(inbox,fact(),1)
    record(inbox,fact(state),200)
    event=inbox.view()['items'][0]['changes'][0]
    assert event['text']==f'CI：1 项{label} · 0 项成功'
    assert event['issues'][0]['state']==label


def test_existing_filtered_notice_does_not_reannounce_unchanged_complete_ci(env):
    store,inbox,_,_=env
    value=fact('success')
    value['ci']['checks'].append({'id':'scan','name':'SOC','state':'success','url':'','description':''})
    record(inbox,value,1)
    # Previous release only included the UT result in its persisted fingerprint.
    with store.transaction() as con:
        row=con.execute('SELECT resource_key,snapshot_json FROM resource_watches').fetchone()
        snapshot=json.loads(row['snapshot_json'])
        snapshot['ci_notice']=json.dumps(['a'*40,[['run1','success']]])
        con.execute('UPDATE resource_watches SET snapshot_json=? WHERE resource_key=?',
                    (json.dumps(snapshot),row['resource_key']))
    record(inbox,value,200)
    assert inbox.view()['items']==[]
    value['ci']['checks'][1]['state']='running'
    record(inbox,value,400)
    value['ci']['checks'][1]['state']='failed'
    record(inbox,value,600)
    event=inbox.view()['items'][0]['changes'][0]
    assert event['text']=='CI：1 项失败 · 1 项成功'
    assert event['issues'][0]['name']=='SOC'


def test_legacy_per_check_noise_disappears_but_comment_messages_remain(env):
    store,inbox,_,card=env
    from _resource_inbox import encode
    key=inbox.due(now=1)[0]['resource_key']
    noisy={'kind':'ci','text':'SOC 扫描 通过'}
    comment={'kind':'comment','text':'新增评论','detail':'请补测试'}
    with store.transaction() as con:
        for rev,events in [(1,[noisy]),(2,[noisy,comment])]:
            con.execute('INSERT INTO resource_inbox(resource_key,revision,created_at,payload_json,card_ids_json) VALUES(?,?,?,?,?)',
                        (key,rev,rev,encode({'title':'MR','url':ART['url'],'changes':events}),encode([card])))
    assert inbox.counts()['unread_count']==1
    assert inbox.feed()['unread_count']==1
    assert inbox.view()['items'][0]['changes']==[comment]
    with store.connection() as con:assert con.execute('SELECT COUNT(*) FROM resource_inbox').fetchone()[0]==2


@pytest.mark.parametrize('name',['SOC 安全扫描','CR title检查 & code lines检查','Error-Prone 代码扫描'])
def test_check_names_do_not_filter_ci_notifications(env,name):
    _,inbox,_,_=env
    value=fact();value['ci']['checks'][0]['name']=name
    record(inbox,value,1)
    value['ci']['checks'][0]['state']='failed'
    record(inbox,value,200)
    event=inbox.view()['items'][0]['changes'][0]
    assert event['text']=='CI：1 项失败 · 0 项成功'
    assert event['issues'][0]['name']==name
