#!/usr/bin/env node
// Real Codex fork + independent input + exact teardown in the isolated testbox.
const {chromium} = require('../../desktop/node_modules/playwright');
const {terminalText} = require('./terminal-text');
const {execFileSync} = require('node:child_process');
const assert = require('node:assert/strict');
const base = process.env.STRAY_TESTBOX_URL || 'http://127.0.0.1:19876';
if (new URL(base).port === '9876') throw new Error('Production is not a fixture');
const container = process.env.STRAY_TESTBOX_CONTAINER || 'stray-testbox';
const delay = ms => new Promise(resolve => setTimeout(resolve,ms));
async function poll(label,fn,ms=45000) {
  const deadline=Date.now()+ms;let last;
  while(Date.now()<deadline){last=await fn();if(last)return last;await delay(250);}
  throw new Error(label+' timed out: '+JSON.stringify(last));
}
async function main(){
 const browser=await chromium.launch({headless:true});
 const context=await browser.newContext({viewport:{width:1500,height:1000}});
 const timings=[];
 const api=async(path,body)=>{const r=await context.request[body?'post':'get'](base+path,body?{data:body}:{});const value=await r.json();if(!r.ok())throw new Error(path+': '+JSON.stringify(value));return value;};
 const timed=async(label,fn)=>{const at=Date.now();try{return await fn();}finally{timings.push({phase:label,ms:Date.now()-at});}};
 let cardId;
 try{
  const marker='FORK_MEMORY_'+Date.now();
  const created=await api('/api/new-session',{agent:'codex',cwd:'/workspace/sandbox',name:'Auxiliary fork E2E'});cardId=created.card_id;
  const source=await context.newPage();await source.goto(base+created.url);
  async function send(sid,text){await poll('input ready',async()=>{const r=await context.request.post(base+'/api/send',{data:{sid,text}});if(r.ok())return true;const v=await r.json();if(v.retryable)return false;throw new Error(JSON.stringify(v));});}
  const state=()=>api('/api/card-state?card_id='+encodeURIComponent(cardId));
  await timed('main history',async()=>{
   await send(created.token,'Remember this exact token: '+marker+'. Reply only with that token. Do not modify files.');
   await poll('main turn complete',async()=>{const s=await state();return s.card.agent_activity==='done_unread'&&s.card.current_conversation_id&&s;});
  });
  const dashboard=await context.newPage();await dashboard.goto(base);
  await dashboard.waitForFunction(()=>typeof window.openTerminal==='function');
  await dashboard.evaluate(sid=>openTerminal(null,sid),(await state()).card.current_session_id);
  await dashboard.getByRole('button',{name:'＋ fork'}).waitFor();
  assert.equal(await dashboard.locator('.fork-tabs').isVisible(),false);
  await poll('main reply acknowledged by viewing',async()=> (await state()).card.agent_activity==='needs_user');
  const before=(await state()).card;
  const fork=await timed('fork from the real cockpit',async()=>{
   const response=dashboard.waitForResponse(r=>r.url().endsWith('/api/fork-sessions')&&r.request().postDataJSON()?.action==='create');
   await dashboard.getByRole('button',{name:'＋ fork'}).click();
   const r=await response;assert.equal(r.status(),200);return r.json();
  });
  const fid=fork.fork_id;
  await dashboard.locator('.termidentity > .fork-tabs').waitFor({state:'visible'});
  assert.equal(await dashboard.locator('.termbox > .fork-tabs').count(),0);
  assert.equal(await dashboard.locator('.fork-create').evaluate(button=>button.previousElementSibling?.classList.contains('fork-tabs')),true);
  assert.equal(await dashboard.locator('.fork-caption').count(),0);
  assert.equal(await dashboard.locator('.fork-action svg').count(),2);
  await dashboard.locator('iframe[data-fork="'+fid+'"]').waitFor({state:'visible'});
  assert.equal(await dashboard.evaluate(()=>WORKBENCH.tabs().sids.some(s=>s.startsWith('fork-'))),false);
  // Continue process acceptance with one view so UI read acknowledgement is
  // independent of the auxiliary turn completion assertions below.
  await dashboard.close();
  const child=await context.newPage();await child.goto(base+fork.url);
  const forks=()=>api('/api/fork-sessions',{card_id:cardId});
  let bound;
  const live=async()=> (await api('/api/live')).live[before.current_session_id];
  await timed('inherited context and independent turn',async()=>{
   await poll('fork terminal history',async()=> (await terminalText(child)).includes(marker));
   await send(fid,'Run sleep 3, then reply only with the exact token I asked you to remember.');
   await poll('fork makes Card running',async()=>{const s=await live();return s?.status==='running'&&s.main_activity==='needs_user';});
   bound=await poll('fork bind',async()=>{const v=(await forks()).sessions.find(r=>r.id===fid);return v.session_id&&v;});
   assert.notEqual(bound.session_id,before.current_session_id);assert.equal(bound.cwd,'/workspace/sandbox');
   await poll('fork result',async()=>{const v=(await forks()).sessions.find(r=>r.id===fid);const text=await terminalText(child);if(/not logged in|quota exceeded|usage limit reached/i.test(text))throw new Error('Agent environment: '+text.slice(-500));return v.phase==='done_unread'&&text.includes(marker);});
  });
  assert.equal((await live()).status,'done_unread');
  const projected=(await api('/api/data')).mindmap.workspaces.flatMap(w=>w.initiatives).find(c=>c.id===cardId);
  assert.equal(projected.display_activity,'done_unread');
  assert.equal(projected.agent_activity,'needs_user');
  const after=(await state()).card;
  assert.equal(after.current_session_id,before.current_session_id);
  assert.equal(after.current_conversation_id,before.current_conversation_id);
  assert.equal(after.agent_activity,before.agent_activity);
  assert.equal(after.sessions.length,before.sessions.length);
  const query=script=>execFileSync('docker',['exec','-u','stray',container,'python3','-c',script],{encoding:'utf8'}).trim();
  const runtime=()=>JSON.parse(query("import sqlite3,json; c=sqlite3.connect('/app/cache/control-plane.sqlite'); c.row_factory=sqlite3.Row; print(json.dumps(dict(c.execute('select * from terminal_runtime where identity_key=?',('"+fid+"',)).fetchone())))"));
  const initialRuntime=runtime();
  await timed('reattach dead display without a second driver',async()=>{
   query('import os,signal; os.kill('+Number(initialRuntime.pid)+',signal.SIGTERM)');
   const opened=await api('/api/fork-sessions',{action:'open',card_id:cardId,fork_id:fid});
   await child.goto(base+opened.url);const current=runtime();assert.equal(current.holder_id,initialRuntime.holder_id);assert.notEqual(current.pid,initialRuntime.pid);
  });
  await timed('serve restart preserves fork ownership',async()=>{
   execFileSync('docker',['kill','--signal=HUP',container]);
   await poll('serve up',async()=>{try{return await api('/ping');}catch(_){return false;}});
   const opened=await api('/api/fork-sessions',{action:'open',card_id:cardId,fork_id:fid});await child.goto(base+opened.url);
   assert.equal(runtime().holder_id,initialRuntime.holder_id);
  });
  await timed('end removes fork from the card',async()=>{
   const ending=await context.newPage();await ending.goto(base);
   await ending.waitForFunction(()=>typeof window.openTerminal==='function');
   await ending.evaluate(sid=>openTerminal(null,sid),before.current_session_id);
   await ending.locator('.fork-tabs').waitFor({state:'visible'});
   assert.equal(await ending.locator('.fork-more,.fork-menu').count(),0);
   const inactive=ending.locator('.fork-tab').filter({has:ending.locator('.fork-rename')});
   await ending.locator('.fork-switch').filter({hasText:'主会话'}).click();
   await ending.locator('.fork-tab.selected .fork-switch').filter({hasText:'主会话'}).waitFor();
   assert.deepEqual(await inactive.locator('.fork-action').evaluateAll(buttons=>buttons.map(el=>({display:getComputedStyle(el).display,width:el.getBoundingClientRect().width}))),
    [{display:'none',width:0},{display:'none',width:0}]);
   await inactive.locator('.fork-switch').click();
   await inactive.locator('.fork-action').first().waitFor({state:'visible'});
   await ending.setViewportSize({width:1800,height:900});
   await ending.setViewportSize({width:1100,height:900});
   assert.equal(await ending.locator('.fork-list').evaluate(list=>{
    const view=list.getBoundingClientRect(), tab=list.querySelector('.fork-tab.selected').getBoundingClientRect();
    return tab.left>=view.left-1&&tab.right<=view.right+1;
   }),true);
   assert.equal(await ending.locator('.termidentity').evaluate(bar=>{
    const rect=selector=>bar.querySelector(selector).getBoundingClientRect();
    const group=rect('.fork-tabs'),status=rect('.term-agent'),refresh=rect('.term-adapter-refresh'),create=rect('.fork-create'),row=bar.getBoundingClientRect();
    return group.right<=create.left&&create.right<=status.left+1&&status.right<=refresh.left&&
      refresh.right<=row.right&&[group,status,refresh,create].every(item=>item.top>=row.top&&item.bottom<=row.bottom);
   }),true);
   await ending.locator('.fork-rename').first().click();
   const longName='E2E fork with a long session name 验证截断';
   await ending.locator('#cfIn').fill(longName);
   const [renamed]=await Promise.all([
    ending.waitForResponse(r=>r.url().endsWith('/api/fork-sessions')&&r.request().postDataJSON()?.action==='rename'),
    ending.locator('#cfYes').click()
   ]);
   assert.equal(renamed.status(),200);
   const named=ending.locator('.fork-switch').filter({hasText:longName});
   await named.waitFor();
   assert.equal(await named.locator('.fork-name').evaluate(el=>el.scrollWidth>el.clientWidth),true);
   const [response]=await Promise.all([
    ending.waitForResponse(r=>r.url().endsWith('/api/fork-sessions')&&r.request().postDataJSON()?.action==='end'),
    ending.locator('.fork-end').first().click()
   ]);
   assert.equal(response.status(),200);
   await ending.locator('.fork-tabs').waitFor({state:'hidden'});
   assert.equal((await forks()).sessions.length,0);
   const reopen=await context.request.post(base+'/api/fork-sessions',{data:{action:'open',card_id:cardId,fork_id:fid}});
   assert.equal(reopen.status(),404);
  });
  await timed('card lifecycle does not resurrect ended fork',async()=>{
   await api('/api/complete-card',{id:cardId});
   assert.equal((await forks()).sessions.length,0);
   const blocked=await context.request.post(base+'/api/fork-sessions',{data:{action:'open',card_id:cardId,fork_id:fid}});
   assert.equal(blocked.status(),404);
   await api('/api/unarchive',{id:cardId});
   assert.equal((await forks()).sessions.length,0);
   await api('/api/delete',{id:cardId});
   await poll('owned holders gone',async()=>query("import sqlite3; c=sqlite3.connect('/app/cache/control-plane.sqlite'); print(c.execute(\"select count(*) from terminal_holder_instances where card_id=? and state in ('active','reserved')\",('"+cardId+"',)).fetchone()[0])")==='0');
  });
  const audit=await api('/api/control-plane');assert.equal(audit.audit.ok,true);
  console.table(timings);console.log(JSON.stringify({ok:true,cardId,forkId:fid,sessionId:bound.session_id}));
 }finally{await browser.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
