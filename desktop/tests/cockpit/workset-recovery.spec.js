const { test, expect } = require('@playwright/test');
const path = require('path');
const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

async function mount(page) {
  await page.setViewportSize({width:1440,height:1000});
  await page.addInitScript(() => {
    const roots=Array.from({length:8},(_,i)=>({id:`root-${i}`,name:`工作组 ${i}`,
      sessions:[`sid-${i}`],current_session_id:`sid-${i}`,agent:'codex',
      work_state:'active',agent_activity:'needs_user'}));
    const children=Array.from({length:12},(_,i)=>({id:`child-${i}`,name:`子任务 ${i}`,
      sessions:[`child-sid-${i}`],current_session_id:`child-sid-${i}`,agent:'codex',
      parent_id:`root-${i%8}`,parent_session_id:`sid-${i%8}`,
      work_state:'active',agent_activity:'needs_user'}));
    const rows=[...roots,...children];
    window.__STATE={sids:['chat-resident',...rows.map(r=>r.current_session_id)],active:'sid-0',
      tabs:[{sid:'chat-resident',kind:'chat',agent:'codex'},...rows.map(r=>({sid:r.current_session_id,
        card_id:r.id,kind:'card',agent:r.agent,name:r.name,parent_card_id:r.parent_id||'',parent_sid:r.parent_session_id||''}))]};
    window.__MODE='ok';window.__COMMANDS=[];
    const ok=body=>Promise.resolve({ok:true,status:200,json:async()=>structuredClone(body)});
    window.fetch=(url,opts={})=>{
      const u=String(url),body=JSON.parse(opts.body||'{}');
      if(u.includes('/api/data'))return ok({mindmap:{workspaces:[{name:'test',initiatives:rows}]},live:{},config:{lang:'zh'},archived:[]});
      if(u.includes('/api/terminal-tabs')){
        if(body.action){__COMMANDS.push(body);__STATE.active=body.sid;return ok(__STATE);}
        if(__MODE==='http')return Promise.resolve({ok:false,status:503});
        if(__MODE==='network')return Promise.reject(new TypeError('Network error'));
        if(__MODE==='json')return Promise.resolve({ok:true,json:async()=>{throw new SyntaxError('Truncated JSON');}});
        if(__MODE==='missing')return ok({error:'snapshot unavailable'});
        if(__MODE==='timeout')return new Promise((resolve,reject)=>opts.signal.addEventListener('abort',()=>reject(new DOMException('Aborted','AbortError')),{once:true}));
        return ok(__STATE);
      }
      if(u.includes('/api/terminals'))return ok({terminals:[{sid:'sid-0',url:'about:blank#zero'},{sid:'sid-1',url:'about:blank#one'}]});
      if(u.includes('/api/terminal'))return ok({sid:body.sid,url:'about:blank#'+body.sid});
      if(u.includes('/api/fork-sessions'))return ok({card_id:body.card_id,sessions:[],selected:''});
      return ok({});
    };
    window.EventSource=class{addEventListener(){}close(){}};
  });
  await page.goto(COCKPIT);
  await page.waitForFunction(()=>typeof DATA!=='undefined'&&DATA.allRows?.length===20);
  await page.evaluate(async()=>{
    document.documentElement.classList.add('surface-host');document.body.classList.add('surface-mode');
    await restoreOpenTerminals('sid-0');
    const m=getTermModal();_revealTerm(m);addTerm('sid-0','about:blank#zero',true);setActiveTerm('sid-0');
    await syncOpenTerminals();
  });
  await expect(page.locator('.termside .family-nav-group:not(.session-nav-group)')).toHaveCount(8);
  await expect(page.locator('.termside')).toContainText('21 / 5 个工作项');
}

for(const mode of ['http','network','json','missing','timeout']){
  test(`failed workset ${mode} read preserves all families during switching and restore`,async({page})=>{
    await mount(page);
    const before=await page.evaluate(()=>WORKBENCH.tabs().sids.slice());
    if(mode==='timeout')await page.clock.install();
    await page.evaluate(mode=>{__MODE=mode;window.__SYNC=syncOpenTerminals();},mode);
    if(mode==='timeout')await page.clock.runFor(2600);
    await page.evaluate(()=>__SYNC);
    expect(await page.evaluate(()=>WORKBENCH.tabs().sids)).toEqual(before);
    await expect(page.locator('iframe[data-sid="sid-0"]')).toHaveCount(1);
    await expect(page.locator('.termside .family-nav-group:not(.session-nav-group)')).toHaveCount(8);

    // The native surface also restores on navigation. Failed reads must not
    // collapse the workset to the requested Card and the previously warm one.
    await page.evaluate(()=>{window.__RESTORE=restoreOpenTerminals('sid-1');});
    if(mode==='timeout')await page.clock.runFor(2600);
    await page.evaluate(async()=>{
      await __RESTORE;addTerm('sid-1','about:blank#one',true);setActiveTerm('sid-1');
    });
    expect(await page.evaluate(()=>WORKBENCH.tabs().sids)).toEqual(before);
    await expect(page.locator('.termside .family-nav-group:not(.session-nav-group)')).toHaveCount(8);
    await expect(page.locator('.termside')).toContainText('21 / 5 个工作项');

    // A subsequent authoritative removal must still apply; keeping a failed
    // read cannot turn into permanent unioning of every previously seen tab.
    await page.evaluate(async()=>{__MODE='ok';__STATE.sids=['sid-0','sid-1'];__STATE.active='sid-1';await syncOpenTerminals();});
    await expect(page.locator('.termside .family-nav-group:not(.session-nav-group)')).toHaveCount(2);
    expect(await page.evaluate(()=>WORKBENCH.tabs().sids)).toEqual(['sid-0','sid-1']);
    expect(await page.evaluate(()=>__COMMANDS.filter(c=>c.action==='close'))).toEqual([]);
  });
}

test('a successful empty workset remains authoritative',async({page})=>{
  await mount(page);
  await page.evaluate(async()=>{__STATE.sids=[];__STATE.active='';await syncOpenTerminals();});
  expect(await page.evaluate(()=>WORKBENCH.tabs().sids)).toEqual([]);
});

test('recovering full membership repaints the rail without reopening or changing the active Card',async({page})=>{
  await mount(page);
  await page.evaluate(()=>{
    __STATE.active='sid-1';
    addTerm('sid-1','about:blank#one',true);setActiveTerm('sid-1');
    WORKBENCH.dispatch({type:'TABS_REPLACE',sids:['sid-0','sid-1'],active:'sid-1'});
    renderTermSide('sid-1');
  });
  await expect(page.locator('.termside .family-nav-group:not(.session-nav-group)')).toHaveCount(2);
  await page.evaluate(()=>syncOpenTerminals());
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid','sid-1');
  await expect(page.locator('.termside .family-nav-group:not(.session-nav-group)')).toHaveCount(8);
  await expect(page.locator('.termside')).toContainText('21 / 5 个工作项');
  expect(await page.evaluate(()=>WORKBENCH.tabs().sids)).toEqual(await page.evaluate(()=>__STATE.sids));
});
