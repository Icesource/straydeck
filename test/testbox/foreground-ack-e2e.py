"""Isolated HTTP acceptance; never uses production cache or ports.

Run: docker exec -i -u stray stray-testbox python3 - < test/testbox/foreground-ack-e2e.py
"""
import sys,os,json,tempfile,socket,subprocess,time
from pathlib import Path
from urllib.request import Request,urlopen
sys.path.insert(0,'/app/bin')
from _control_plane import Store
from _fork_sessions import Repository
with tempfile.TemporaryDirectory(prefix='foreground-ack-') as tmp:
 root=Path(tmp);cache=root/'cache';cache.mkdir()
 store=Store(cache/'control-plane.sqlite')
 card=store.create_card(agent='codex',cwd=str(root),idempotency_key='main')
 sid='11111111-1111-4111-8111-111111111111';roll=root/'rollout.jsonl';roll.write_text(json.dumps({'type':'session_meta','payload':{'id':sid,'cwd':str(root)}})+'\n')
 store.bind_session(sid=sid,card_id=card['card_id'],agent='codex',transcript_path=str(roll))
 card=store.card(card['card_id']);repo=Repository(store)
 fork=repo.create(card['id'],'','one',conversation_id=card['current_conversation_id'],generation=card['generation'])
 repo.update(fork['id'],phase='done_unread',turn_id='one');old=repo.get(fork['id'])
 with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
 env=dict(os.environ,STRAY_CACHE_DIR=str(cache),STRAY_PROJECTS_DIR=str(root/'projects'),STRAY_PORTS=str(port),STRAY_NO_BG='1',STRAY_CONTROL_PLANE_AUTHORITATIVE='1',STRAY_CONTROL_PLANE_REQUIRED='1',STRAY_TMUX_SOCKET=root.name)
 log=(root/'serve.log').open('w+')
 proc=subprocess.Popen([sys.executable,'/app/bin/serve.py','--no-open'],env=env,stdout=log,stderr=log)
 def api(path,body=None):
  with urlopen(Request(f'http://127.0.0.1:{port}'+path,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'}),timeout=2) as r:return json.load(r)
 try:
  deadline=time.monotonic()+25
  while True:
   try:api('/ping');break
   except OSError:
    if time.monotonic()>deadline or proc.poll() is not None:log.seek(0);raise RuntimeError(log.read())
    time.sleep(.1)
  repo.update(fork['id'],turn_id='two',phase='done_unread')
  body=dict(action='acknowledge',card_id=card['id'],fork_id=fork['id'],expected_revision=old['revision'])
  api('/api/fork-sessions',body)
  assert repo.get(fork['id'])['phase']=='done_unread'
  body['expected_revision']=repo.get(fork['id'])['revision'];api('/api/fork-sessions',body)
  assert repo.get(fork['id'])['phase']=='needs_user'
  assert repo.selection(card['id'])==''
  assert store.card(card['id'])['agent_activity']==card['agent_activity']
  print('isolated HTTP: stale acknowledgement rejected; exact result acknowledged; main/selection unchanged')
 finally:
  proc.terminate();proc.wait(timeout=15);log.close()
