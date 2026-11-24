const { test, expect } = require('@playwright/test');
const path = require('path');
const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

async function mount(page, activeChild=false, width=1440, nativeSurface=false) {
  await page.setViewportSize({width, height:900});
  await page.addInitScript(({activeChild,nativeSurface}) => {
    window.__nativeCalls=[];window.__openedUrls=[];window.open=url=>window.__openedUrls.push(url);
    if(nativeSurface)window.__TAURI__={core:{invoke:async cmd=>{window.__nativeCalls.push(cmd);}}};
    const parent = {id:'parent', name:'HSF 支持 JDK 25', agent:'codex', sessions:['sid-parent'], current_session_id:'sid-parent', work_state:'active'};
    const child = {...parent, id:'child', name:'Dosa Rapid Hessian 故障排查', sessions:['sid-child'], current_session_id:'sid-child', parent_id:'parent', parent_session_id:'sid-parent'};
    window.__resourceEvent=()=>{};window.__inboxEmpty=false;window.__ciIssues=false;window.__calls = []; window.__inboxRead=[]; window.__inboxFailure=false;
    const ok = (data, status=200) => Promise.resolve({ok:status===200,status,json:async()=>data});
    window.fetch = (url, opts={}) => {
      const u = String(url), body = opts.body ? JSON.parse(opts.body) : null;
      window.__calls.push({url:u,body});
      if(u.includes('/api/resource-inbox/read')){
        if(window.__inboxFailure)return ok({error:'保存失败，请重试'},500);
        window.__inboxRead.push(...(body.ids||[body.through_id]));return ok({ok:true});
      }
      if(u.includes('/api/resource-inbox/feed')){
        if(window.__inboxFailure)return ok({error:'读取失败，请重试'},500);
        const items=window.__inboxEmpty||window.__inboxRead.includes(1)?[]:[{id:1,url:'https://code.example/group/repo/codereview/1',repo:'group/repo',title:'Kryo 5 序列化修复',created_at:1795500000,cards:[window.__archivedOwner?{...child,work_state:'archived'}:child],summary:window.__ciIssues?'CI：2 项失败 · 8 项成功 · 1 条评论变化':'CI 全部成功 · 10 项成功 · 1 条评论变化',tone:'bad'}];
        return ok({unread_count:items.length,items,tracking_count:1,pending_count:0});
      }
      if(u.includes('/api/resource-inbox')){
        if(window.__inboxFailure)return ok({error:'读取失败，请重试'},500);
        return ok({unread_count:window.__inboxRead.includes(1)?0:1,next_before:null,
          items:[{id:1,title:'Kryo 5 序列化修复',url:'https://code.example/group/repo/codereview/1',created_at:1795500000,
            read_at:window.__inboxRead.includes(1)?1795500100:null,ai_summary:'新增意见涉及兼容性；单测已通过。',cards:[child],
            changes:[{kind:'ci_summary',text:window.__ciIssues?'CI：2 项失败 · 8 项成功':'CI 全部成功 · 10 项成功',commit:'abcdef123456789',issues:window.__ciIssues?[{name:'HSF E2E [11,8]',state:'失败',url:'https://ci.example/e2e/1'},{name:'SOC 安全扫描',state:'失败',url:'https://ci.example/ut/2'}]:[]},
              {kind:'comment',text:'新增评论',author:'评审人',detail:'请补充边界测试 <script>alert(1)</script>'}]}],
          watches:window.__inboxEmpty?[]:[{resource_key:'mr1',artifact:{url:'https://code.example/group/repo/codereview/1',title:'Kryo 5 序列化修复'},
            facts:{gates:{ci:{state:'running'},comments:{state:'open',summary:'1 条未解决讨论'}},errors:{ci:'提交正在变化'}},
            cards:[child],checked_at:1795500000,error:null}]});
      }
      if (u.includes('/api/delivery-map')) return ok({
        root_card_id:'parent',map_state:'ready',candidate_revision:'one',deliveries:[],resources:[],
        unplaced_mrs:[{id:'mr1',type:'MR',title:'Kryo 5 序列化修复',status:'pending',repo:'repo',
          url:'https://code.example/group/repo/codereview/1',inbox_tracking:true,owner_card_ids:['child'],
          gates:{ci:{state:'running'},comments:{state:'open',summary:'1 条未解决讨论'}}}],
      });
      if (u.includes('/api/data')) return ok({mindmap:{workspaces:[{name:'hsf-workspace',initiatives:[parent,child]}]},archived:[],config:{lang:'zh'}});
      if (u.includes('/api/terminal-tabs')) return ok({sids:activeChild?['sid-parent','sid-child']:['sid-parent'],active:activeChild?'sid-child':'sid-parent',tabs:[{sid:'sid-parent',card_id:'parent',name:parent.name,kind:'card',agent:'codex'},...(activeChild?[{sid:'sid-child',card_id:'child',parent_card_id:'parent',parent_sid:'sid-parent',name:child.name,kind:'card',agent:'codex'}]:[])]});
      if (u.includes('/api/terminals')) return ok({terminals:[{sid:'sid-parent',kind:'card',agent:'codex',url:'about:blank'},...(activeChild?[{sid:'sid-child',kind:'card',agent:'codex',url:'about:blank'}]:[])]});
      return ok({});
    };
    window.EventSource = class { addEventListener(name,fn) {if(name==='resource-inbox')window.__resourceEvent=fn;} close() {} };
  }, {activeChild,nativeSurface});
  await page.goto(COCKPIT+(nativeSurface?'#surface=sid-child':''));
  await page.waitForFunction(() => DATA.allRows?.some(r=>r.id==='child'));
  await page.evaluate(async ({activeChild}) => {
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    await serverTerminalTabs();
    const modal=getTermModal(), frame=addTerm('sid-parent','about:blank',true);
    frame.dataset.ready='1'; _revealTerm(modal); setActiveTerm('sid-parent');
    if(activeChild){const child=addTerm('sid-child','about:blank',true);child.dataset.ready='1';setActiveTerm('sid-child');}
  }, {activeChild});
}

test('inbox preserves terminal, groups changes and marks only the selected message read',async({page})=>{
  await mount(page,true);
  await page.locator('.resource-inbox-entry').click();
  const dialog=page.locator('.ri-panel');
  await expect(dialog).toHaveJSProperty('open',true);
  expect(await dialog.evaluate(el=>el.matches(':modal'))).toBe(true);
  await expect(dialog.locator('.ri-row')).toHaveCount(1);
  await dialog.locator('.ri-row').click();
  await expect(dialog.locator('.ri-detail')).toContainText('AI 归纳');
  await expect(dialog.locator('.ri-change')).toHaveCount(2);
  await expect(dialog.locator('.ri-detail')).toContainText('<script>alert(1)</script>');
  expect(await page.evaluate(()=>window.__inboxRead)).toEqual([]);
  await page.screenshot({path:test.info().outputPath('resource-inbox.png')});
  await dialog.locator('.ri-read').click();
  await expect(dialog.locator('.ri-row')).toHaveCount(0);
  expect(await page.evaluate(()=>window.__inboxRead)).toEqual([1]);
  await dialog.locator('[data-filter="all"]').click();
  await expect(dialog.locator('.ri-row')).toHaveCount(1);
  await dialog.locator('.ri-close').click();
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid','sid-child');
  await expect(page.locator('#termModal iframe[data-sid="sid-child"]')).toHaveCount(1);
});

test('watch facts and stale errors are available without reading any message',async({page})=>{
  await mount(page);
  await page.locator('.resource-inbox-entry').click();
  const dialog=page.locator('.ri-panel');
  await dialog.locator('[data-filter="watches"]').click();
  await dialog.locator('.ri-row').click();
  await expect(dialog.locator('.ri-facts')).toContainText('进行中');
  await expect(dialog.locator('.ri-detail')).toContainText('1 条未解决讨论');
  await expect(dialog.locator('.ri-detail')).toContainText('提交正在变化');
  expect(await page.evaluate(()=>window.__inboxRead)).toEqual([]);
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
});

test('inbox backdrop closes only the dialog and restores its entry focus',async({page})=>{
  await mount(page,true,1440,true);
  await page.locator('.resource-inbox-entry').click();
  const dialog=page.locator('dialog.ri-panel');
  await expect(dialog).toBeVisible();
  const rect=await dialog.boundingBox();
  expect(Math.abs(rect.x+rect.width/2-720)).toBeLessThan(2);
  await page.mouse.click(8,8);
  await expect(dialog).toHaveCount(0);
  await expect(page.locator('#termModal')).toBeVisible();
  await expect(page.locator('#termModal iframe[data-sid="sid-child"]')).toHaveCount(1);
  await expect(page.locator('.resource-inbox-entry')).toBeFocused();
  expect(await page.evaluate(()=>window.__nativeCalls.filter(c=>c==='peek_work_surface'))).toEqual([]);
  expect(await page.evaluate(()=>window.__inboxRead)).toEqual([]);
  await page.mouse.click(8,8);
  await expect.poll(()=>page.evaluate(()=>window.__nativeCalls.includes('peek_work_surface'))).toBe(true);
});

test('failed reads and acknowledgements stay retryable, without falsely clearing unread',async({page})=>{
  await mount(page);
  await page.evaluate(()=>{window.__inboxFailure=true;});
  await page.locator('.resource-inbox-entry').click();
  const dialog=page.locator('.ri-panel');
  await expect(dialog.locator('.ri-error').first()).toContainText('读取失败');
  await page.evaluate(()=>{window.__inboxFailure=false;});
  await dialog.locator('.ri-refresh').click();
  await dialog.locator('.ri-row').click();
  await page.evaluate(()=>{window.__inboxFailure=true;});
  await dialog.locator('.ri-read').click();
  await expect(dialog.locator('.ri-error').first()).toContainText('保存失败');
  await expect(dialog.locator('.ri-read')).toBeEnabled();
  await expect(dialog.locator('.ri-row')).toHaveCount(1);
  expect(await page.evaluate(()=>window.__inboxRead)).toEqual([]);
});

test('right rail exposes current MR facts and opens its watch without marking messages read',async({page})=>{
  await mount(page,true);
  const status=page.locator('.termres button.dm-watch-summary');
  await expect(status).toContainText('CI 运行中 · 1 条未解决讨论');
  await status.click();
  const dialog=page.locator('.ri-panel');
  await expect(dialog.locator('[data-filter="watches"]')).toHaveClass(/on/);
  await expect(dialog.locator('.ri-row-open.selected')).toContainText('Kryo 5 序列化修复');
  await expect(dialog.locator('.ri-facts')).toContainText('1 条未解决讨论');
  expect(await page.evaluate(()=>window.__inboxRead)).toEqual([]);
});

test('wide work surface receives notices in the unused left margin without a click or focus change',async({page})=>{
  await mount(page,true,2560);
  const rail=page.locator('.resource-notifications');
  await expect(rail).toBeVisible();
  await expect(rail.locator('.ri-notice')).toHaveCount(1);
  await expect(page.locator('.ri-panel')).toHaveCount(0);
  const geometry=await page.evaluate(()=>({notice:document.querySelector('.resource-notifications').getBoundingClientRect().right,side:document.querySelector('.termside').getBoundingClientRect().left}));
  expect(geometry.notice).toBeLessThan(geometry.side);
  await page.evaluate(()=>{window.__inboxEmpty=true;window.__resourceEvent();});
  await expect(rail.locator('.ri-notice')).toHaveCount(0);
  await page.evaluate(()=>{document.querySelector('.resource-inbox-entry').focus();window.__inboxEmpty=false;window.__ciIssues=true;window.__resourceEvent();});
  await expect(rail.locator('.ri-notice')).toContainText('CI：2 项失败 · 8 项成功');
  await expect(page.locator('.resource-inbox-entry')).toBeFocused();
  expect(await page.evaluate(()=>window.__inboxRead)).toEqual([]);
  await page.evaluate(()=>Promise.allSettled([...document.querySelectorAll('.termbox,.termside,.termres')].flatMap(el=>el.getAnimations().map(a=>a.finished))));
  await page.screenshot({path:test.info().outputPath('resource-notifications-wide.png')});
  await rail.locator('.ri-notice-open').click();
  const dialog=page.locator('dialog.ri-panel');
  await expect(dialog).toBeVisible();
  await expect(dialog.locator('.ri-detail')).toContainText('CI：2 项失败');
  expect(await page.evaluate(()=>window.__inboxRead)).toEqual([]);
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(rail.locator('.ri-notice')).toBeVisible();
  await rail.locator('.ri-notice-read').click();
  await expect(rail.locator('.ri-notice')).toHaveCount(0);
  expect(await page.evaluate(()=>window.__inboxRead)).toEqual([1]);
});

test('an open empty tracking panel updates when discovery arrives via SSE',async({page})=>{
  await mount(page);
  await page.evaluate(()=>{window.__inboxEmpty=true;});
  await page.locator('.resource-inbox-entry').click();
  const panel=page.locator('.ri-panel');
  await panel.locator('[data-filter="watches"]').click();
  await expect(panel.locator('.ri-row')).toHaveCount(0);
  await page.evaluate(()=>{window.__inboxEmpty=false;window.__resourceEvent();});
  await expect(panel.locator('.ri-row')).toHaveCount(1);
  await expect(page.locator('.resource-inbox-inline .ri-notice')).toBeVisible();
  await expect(page.locator('.resource-notifications')).toBeHidden();
  await page.evaluate(()=>Promise.allSettled([...document.querySelectorAll('.termbox,.termside,.termres')].flatMap(el=>el.getAnimations().map(a=>a.finished))));
  await page.screenshot({path:test.info().outputPath('resource-notifications-compact.png')});
});

test('CI details show one success line or only failed checks with a success count',async({page})=>{
  await mount(page,true);
  await page.locator('.resource-inbox-entry').click();
  let panel=page.locator('.ri-panel');
  await panel.locator('.ri-row-open').click();
  await expect(panel.locator('.ri-change').first()).toContainText('CI 全部成功 · 10 项成功');
  await expect(panel.locator('.ri-failed-checks')).toHaveCount(0);
  await panel.locator('.ri-close').click();
  await page.evaluate(()=>{window.__ciIssues=true;window.__resourceEvent();});
  await page.locator('.resource-inbox-entry').click();
  await panel.locator('.ri-row-open').click();
  await expect(panel.locator('.ri-failed-checks li')).toHaveCount(2);
  await expect(panel.locator('.ri-failed-checks')).toContainText('HSF E2E [11,8] · 失败');
  await expect(panel.locator('.ri-failed-checks')).toContainText('SOC 安全扫描 · 失败');
  await expect(panel.locator('.ri-change').first()).toContainText('8 项成功');
});

test('notice shortcuts open the MR and owning conversation without acknowledging the message',async({page})=>{
  await mount(page,true,2560);
  await page.evaluate(()=>setActiveTerm('sid-parent'));
  const rail=page.locator('.resource-notifications');
  await expect(rail.locator('.ri-notice-repo')).toHaveText('repo');
  await expect(rail.locator('.ri-notice-repo')).toHaveAttribute('title','group/repo');
  await rail.getByRole('button',{name:'打开 MR',exact:true}).click();
  expect(await page.evaluate(()=>window.__openedUrls)).toEqual(['https://code.example/group/repo/codereview/1']);
  await rail.getByRole('button',{name:'跳转到对应会话',exact:true}).click();
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid','sid-child');
  await expect(page.locator('.ri-panel')).toHaveCount(0);
  expect(await page.evaluate(()=>window.__inboxRead)).toEqual([]);
  await expect(rail.locator('.ri-notice')).toBeVisible();
});

test('archived notice owner cannot resume through the conversation shortcut',async({page})=>{
  await mount(page,true);
  await page.evaluate(()=>{window.__archivedOwner=true;window.__resourceEvent();});
  const notices=page.locator('.resource-inbox-inline');
  await expect(notices.getByRole('button',{name:'跳转到对应会话',exact:true})).toBeDisabled();
  await expect(notices.getByRole('button',{name:'打开 MR',exact:true})).toBeEnabled();
  await notices.locator('.ri-notice-open').click();
  await expect(page.locator('dialog.ri-panel')).toBeVisible();
  expect(await page.evaluate(()=>window.__inboxRead)).toEqual([]);
});

for(const width of [1440,2560]){
  test(`read all notices at ${width}px keeps errors retryable and acknowledges without opening a dialog`,async({page})=>{
    await mount(page,true,width);
    const container=page.locator(width===2560?'.resource-notifications':'.resource-inbox-inline');
    const button=container.getByRole('button',{name:'全部标为已读',exact:true});
    await expect(button).toBeEnabled();
    await page.evaluate(()=>window.__inboxFailure=true);
    await button.click();
    await expect(button).toBeEnabled();
    await expect(container.locator('.ri-notice')).toBeVisible();
    expect(await page.evaluate(()=>window.__inboxRead)).toEqual([]);
    await page.evaluate(()=>window.__inboxFailure=false);
    await button.click();
    await expect(container.locator('.ri-notice')).toHaveCount(0);
    await expect(button).toBeDisabled();
    await expect(page.locator('.ri-panel')).toHaveCount(0);
    expect(await page.evaluate(()=>window.__calls.filter(c=>c.url.includes('/api/resource-inbox/read')).at(-1).body)).toEqual({through_id:1});
  });
}
