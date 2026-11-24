import importlib.util
import sys
from pathlib import Path
import pytest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'bin'))
from _control_plane import Store
from _resource_inbox import Inbox
from test_resource_inbox import ART, fact, record
spec=importlib.util.spec_from_file_location('serve_inbox_test',ROOT/'bin/serve.py')
serve=importlib.util.module_from_spec(spec);spec.loader.exec_module(serve)

@pytest.fixture
def setup(tmp_path,monkeypatch):
    store=Store(tmp_path/'db');store.initialize()
    cid=store.create_card(name='Card',idempotency_key='c')['card_id']
    monkeypatch.setattr(serve,'_control_store',lambda:store)
    h=object.__new__(serve.Handler);h._reply=lambda status,body:(status,body)
    h.path='/api/resource-inbox'
    return store,cid,h


def test_http_baseline_read_acknowledgement_and_error(setup):
    store,cid,h=setup;inbox=Inbox(store);inbox.register([(cid,ART)])
    record(inbox,fact(),1);record(inbox,fact('success'),200)
    status,body=h._handle_resource_inbox()
    assert status==200 and body['unread_count']==1
    assert h._handle_resource_inbox_read({'ids':[body['items'][0]['id']]})[0]==200
    assert h._handle_resource_inbox()[1]['unread_count']==0
    assert h._handle_resource_inbox_read({'ids':'all'})[0]==400
    h.path='/api/resource-inbox?before=oops'
    assert h._handle_resource_inbox()[0]==400


def test_manual_follow_requires_exact_owned_resource_and_active_card(setup):
    store,cid,h=setup
    h._resource_inbox_candidates=lambda _: [(cid,ART)]
    assert h._handle_resource_inbox_track({'card':cid,'url':'https://bad.example/mr/5'})[0]==400
    assert h._handle_resource_inbox_track({'card':cid,'url':ART['url']})[0]==200
    assert len(Inbox(store).due(now=1))==1
    store.apply_lifecycle(cid,'CardArchived',event_id='archive')
    assert h._handle_resource_inbox_track({'card':cid,'url':ART['url']})[0]==409


def test_background_monitor_does_not_need_dashboard_view_or_delivery_map(setup,tmp_path,monkeypatch):
    import _resource_inbox_runtime as runtime
    store,cid,h=setup
    monkeypatch.setattr(runtime.shutil,'which',lambda _:True)
    monkeypatch.setattr(runtime,'observe',lambda *args:fact())
    monitor=runtime.Monitor(store,tmp_path,lambda _:None,None)
    try:
        monitor.tick({'workspaces':[{'initiatives':[{'id':cid,'artifacts':[ART]}]}]})
        assert Inbox(store).view()['watches'][0]['checked_at']
        assert Inbox(store).view()['items']==[]
        monkeypatch.setattr(runtime,'observe',lambda *args:fact('success'))
        with store.transaction() as con:con.execute('UPDATE resource_watches SET next_check_at=0')
        monitor.tick({})
        assert Inbox(store).counts()['unread_count']==1
    finally:monitor.close()


def test_missing_cli_is_visible_without_fabricating_changes(setup,tmp_path,monkeypatch):
    import _resource_inbox_runtime as runtime
    store,cid,h=setup
    monkeypatch.setattr(runtime.shutil,'which',lambda _:None)
    monitor=runtime.Monitor(store,tmp_path,lambda _:pytest.fail('CLI unavailable'),None)
    dashboard={'workspaces':[{'initiatives':[{'id':cid,'artifacts':[dict(ART)]}]}]}
    try:
        monitor.tick(dashboard)
        inbox=Inbox(store)
        assert inbox.counts()['unread_count']==0
        assert '未找到 a1' in inbox.view()['watches'][0]['error']
        inbox.overlay(dashboard)
        assert '未找到 a1' in dashboard['workspaces'][0]['initiatives'][0]['artifacts'][0]['status_error']
        assert inbox.tracked_identities()=={'codereview:12345'}
        store.apply_lifecycle(cid,'CardArchived',event_id='archive')
        assert inbox.tracked_identities()==set()
    finally:monitor.close()


def test_startup_lists_owned_mrs_before_any_network_poll(setup,tmp_path):
    import json
    from _resource_inbox_runtime import Monitor
    store,cid,_=setup
    (tmp_path/'dashboard.json').write_text(json.dumps({'workspaces':[{'initiatives':[{'id':cid,'artifacts':[ART]}]}]}))
    monitor=Monitor(store,tmp_path,lambda _:pytest.fail('startup must not wait for network'),None)
    try:
        assert monitor.inbox.feed()['pending_count']==1
        assert monitor.inbox.view()['watches'][0]['cards'][0]['id']==cid
    finally:monitor.close()


def test_slow_mr_does_not_hold_back_finished_observations(setup,tmp_path,monkeypatch):
    import threading
    import _resource_inbox_runtime as runtime
    store,cid,_=setup
    slow_started=threading.Event();release=threading.Event();published=threading.Event()
    monkeypatch.setattr(runtime.shutil,'which',lambda _:True)
    def observe(artifact,*_):
        if artifact['ref_id']=='12345':
            slow_started.set();assert release.wait(5)
        return fact()
    monkeypatch.setattr(runtime,'observe',observe)
    monitor=runtime.Monitor(store,tmp_path,lambda _:None,None)
    monitor.inbox.register([(cid,ART),(cid,dict(ART,url=ART['url'].replace('12345','99999')))])
    original=monitor.inbox.record
    def record_done(*args,**kwargs):
        value=original(*args,**kwargs);published.set();return value
    monitor.inbox.record=record_done
    thread=threading.Thread(target=monitor.tick,args=({},))
    try:
        thread.start();assert slow_started.wait(5);assert published.wait(5)
        rows={w['artifact']['ref_id']:w for w in monitor.inbox.view()['watches']}
        assert rows['12345']['checked_at'] is None
        assert rows['99999']['checked_at'] is not None
    finally:release.set();thread.join(5);monitor.close()


def test_read_all_covers_hidden_pages_but_keeps_new_arrivals(setup):
    store,cid,h=setup;inbox=Inbox(store);inbox.register([(cid,ART)])
    record(inbox,fact(),1)
    for i in range(105):
        record(inbox,fact(note=f'更新 {i}'),200*(i+1))
    feed=inbox.feed()
    assert feed['unread_count']==105 and len(feed['items'])==3
    boundary=feed['items'][0]['id']
    record(inbox,fact(note='点击后到达的新评论'),22000)
    assert h._handle_resource_inbox_read({'through_id':boundary})[0]==200
    unread=inbox.view(unread=True)
    assert unread['unread_count']==1
    assert unread['items'][0]['changes'][0]['detail']=='点击后到达的新评论'
    assert len(inbox.view(limit=200)['items'])==106
    for invalid in [0,-1,True,'all']:
        assert h._handle_resource_inbox_read({'through_id':invalid})[0]==400
    assert h._handle_resource_inbox_read({'through_id':boundary,'ids':[boundary]})[0]==400
