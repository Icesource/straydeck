"""Run: docker exec -i -u stray -e STRAY_TEST_REPO=/app stray-testbox python3 - < test/testbox/resource-inbox-e2e.py

Real isolated serve/SQLite/HTTP, fake read-only a1, accelerated poll cadence.
No production cache, desktop, Agent or credentials are used.
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import Request, urlopen

REPO = Path(os.environ.get('STRAY_TEST_REPO', str(Path(__file__).resolve().parents[2]) if '__file__' in globals() and __file__ != '<stdin>' else '/app'))
sys.path.insert(0,str(REPO/'bin'))
from _control_plane import Store

with tempfile.TemporaryDirectory(prefix='stray-inbox-acceptance-') as directory:
    root=Path(directory);cache=root/'cache';cache.mkdir();scripts=root/'bin';scripts.mkdir()
    state=root/'platform.json';state.write_text(json.dumps({'phase':'running'}))
    cli=scripts/'a1'
    cli.write_text('''#!/usr/bin/env python3
import json,os,sys
from pathlib import Path
a=sys.argv;phase=json.loads(Path(os.environ['INBOX_FIXTURE']).read_text())['phase']
if 'commits' in a:d=[{'id':'a'*40}]
elif 'view' in a:d={'mergeRequest':{'state':'opened','sourceBranch':'feature','title':'Kryo 测试','webUrl':'https://code.example/group/repo/codereview/12345'},'ciTasks':[{'id':7,'name':'单测','state':phase,'targetUrl':'https://ci.example/run/7'}]}
elif 'commit' in a:d={'commitSha':'a'*40,'page':1,'perPage':100,'totalCount':1,'statuses':[{'id':7,'name':'单测','state':phase,'targetUrl':'https://ci.example/run/7'}]}
elif 'status' in a:d={'checks':[]}
elif '--unresolved' in a:d=[]
else:d=[]
print(json.dumps(d))
''');cli.chmod(0o755)
    # Restrict the runner's PATH to the fake CLI and ordinary OS tools.
    # Retain python in PATH for the CLI shebang without exposing Agent CLIs.
    (scripts/'python3').symlink_to(sys.executable)
    store=Store(cache/'control-plane.sqlite')
    cid=store.create_card(name='旧周子卡',idempotency_key='card',open_tab=False)['card_id']
    artifact={'url':'https://code.example/group/repo/codereview/12345','title':'Kryo 测试','provenance':['delivery_declaration']}
    (cache/'dashboard.json').write_text(json.dumps({'workspaces':[{'initiatives':[{'id':cid,'name':'旧周子卡','last_activity_at':'2020-01-01T00:00:00Z','artifacts':[artifact]}]}]}))
    # Mimic a real v22 cache so serve owns the upgrade.
    with store.transaction() as con:
        for table in ('resource_inbox','resource_watch_cards','resource_watches'):con.execute('DROP TABLE '+table)
        con.execute('PRAGMA user_version=22')
    with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    env=dict(os.environ,STRAY_CACHE_DIR=str(cache),STRAY_PROJECTS_DIR=str(root/'projects'),STRAY_PORTS=str(port),
             STRAY_NO_BG='0',STRAY_CONTROL_PLANE_AUTHORITATIVE='1',STRAY_CONTROL_PLANE_REQUIRED='1',
             STRAY_TMUX_SOCKET=root.name,STRAY_RESOURCE_AI='0',STRAY_WORK_MAP_AI='0',
             INBOX_FIXTURE=str(state),PATH=str(scripts)+':/usr/bin:/bin')
    runner=root/'runner.py'
    runner.write_text('''import importlib.util,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1]+'/bin')
spec=importlib.util.spec_from_file_location('serve_fixture',sys.argv[1]+'/bin/serve.py')
s=importlib.util.module_from_spec(spec);spec.loader.exec_module(s)
s._RES_POLL_FOREGROUND_INTERVAL=.1
s._maybe_kick_first_sync=lambda:None
s._check_updates_interactive=lambda:None
s._derived_scheduler_loop=lambda event:event.wait()
s._delivery_map_pipeline_loop=lambda event:event.wait()
s._work_map_auto_loop=lambda event:event.wait()
s._summarize_inbox_changes=lambda prompt:'本次单测已通过，请查看原始检查结果。'
original=s._resource_inbox.Inbox.record
def record(self,*args,**kwargs):
    kwargs['interval']=.2
    return original(self,*args,**kwargs)
s._resource_inbox.Inbox.record=record
sys.exit(s.serve(open_browser=False))
''')
    base=f'http://127.0.0.1:{port}'
    def api(path,body=None):
        with urlopen(Request(base+path,data=json.dumps(body).encode() if body is not None else None,
                             headers={'Content-Type':'application/json'}),timeout=5) as r:return json.load(r)
    log=(root/'serve.log').open('w+')
    proc=None
    def wait_for(check):
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            try:
                value=check()
                if value:return value
            except OSError:pass
            if proc.poll() is not None:break
            time.sleep(.05)
        log.seek(0);raise AssertionError(log.read())
    def start():
        global proc
        proc=subprocess.Popen([sys.executable,str(runner),str(REPO)],env=env,stdout=log,stderr=log)
        wait_for(lambda:api('/ping'))
    try:
        start()
        assert len(api('/api/resource-inbox')['watches'])==1  # discover before ready, not on first timer
        with store.connection() as con:assert con.execute('PRAGMA user_version').fetchone()[0]==23
        wait_for(lambda:any(w['checked_at'] for w in api('/api/resource-inbox')['watches']))
        assert api('/api/resource-inbox')['items']==[]
        # No /api/data or delivery-map request has occurred: invisibility must
        # not pause this monitored MR. Remove the weekly projection altogether.
        (cache/'dashboard.json').write_text('{"workspaces":[]}')
        stream=urlopen(base+'/api/events',timeout=10)
        def inbox_event():
            deadline=time.monotonic()+10
            while time.monotonic()<deadline:
                line=stream.readline().decode()
                if line.startswith('event: resource-inbox'):
                    return stream.readline().decode()
            raise AssertionError('no resource inbox SSE event')
        inbox_event()  # initial state is sent on every (re)connection
        state.write_text(json.dumps({'phase':'success'}))
        while True:
            inbox_event()
            if api('/api/resource-inbox/feed')['unread_count']==1:break
        stream.close()
        message=api('/api/resource-inbox')['items'][0]
        assert message['changes'][0]['text']=='CI 全部成功 · 1 项成功'
        assert message['changes'][0]['commit']=='a'*40
        revision=store.card(cid)['revision']
        proc.terminate();proc.wait(timeout=15)
        start()
        assert api('/api/resource-inbox')['unread_count']==1
        assert api('/api/resource-inbox/read',{'ids':[message['id']]})['ok']
        assert api('/api/resource-inbox')['unread_count']==0
        assert store.card(cid)['revision']==revision
        assert api('/api/archive',{'id':cid,'event_id':'archive-fixture'})['ok']
        assert api('/api/resource-inbox')['watches']==[]
        assert len(api('/api/resource-inbox')['items'])==1
        # Exercise repeated real hot reads and ensure SQLite descriptors close.
        fdroot=Path(f'/proc/{proc.pid}/fd')
        def sqlite_fds():
            total=0
            for p in fdroot.iterdir():
                try:total+=int('control-plane.sqlite' in str(p.readlink()))
                except OSError:pass
            return total
        baseline=sqlite_fds()
        for _ in range(30):api('/api/resource-inbox/feed');api('/api/resource-inbox');api('/api/data')
        assert sqlite_fds()<=baseline+3
        print(json.dumps({'migration':'22 -> 23','background_without_dashboard':'passed',
                          'baseline':'quiet','restart_and_ack':'passed','archive':'preserved history',
                          'sse_and_compact_feed':'passed','startup_discovery':'before HTTP ready',
                          'sqlite_fds':'plateau','scope':'temporary cache only'}))
    finally:
        if proc and proc.poll() is None:proc.terminate();proc.wait(timeout=15)
        log.close()
