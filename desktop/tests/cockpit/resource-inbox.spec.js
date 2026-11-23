const { test, expect } = require('@playwright/test');
const path = require('path');
const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

async function mount(page, activeChild=false) {
  await page.setViewportSize({width:1440, height:900});
  await page.addInitScript(({activeChild}) => {
    const parent = {id:'parent', name:'HSF 支持 JDK 25', agent:'codex', sessions:['sid-parent'], current_session_id:'sid-parent', work_state:'active'};
    const child = {...parent, id:'child', name:'Dosa Rapid Hessian 故障排查', sessions:['sid-child'], current_session_id:'sid-child', parent_id:'parent', parent_session_id:'sid-parent'};
    window.__calls = []; window.__inboxRead=[]; window.__inboxFailure=false;
    const ok = (data, status=200) => Promise.resolve({ok:status===200,status,json:async()=>data});
    window.fetch = (url, opts={}) => {
      const u = String(url), body = opts.body ? JSON.parse(opts.body) : null;
      window.__calls.push({url:u,body});
      if(u.includes('/api/resource-inbox/read')){
        if(window.__inboxFailure)return ok({error:'保存失败，请重试'},500);
        window.__inboxRead.push(...body.ids);return ok({ok:true});
      }
      if(u.includes('/api/resource-inbox')){
        if(window.__inboxFailure)return ok({error:'读取失败，请重试'},500);
        return ok({unread_count:window.__inboxRead.includes(1)?0:1,next_before:null,
          items:[{id:1,title:'Kryo 5 序列化修复',url:'https://code.example/group/repo/codereview/1',created_at:1795500000,
            read_at:window.__inboxRead.includes(1)?1795500100:null,ai_summary:'新增意见涉及兼容性；单测已通过。',cards:[child],
            changes:[{kind:'ci',text:'单测 通过',commit:'abcdef123456789',url:'https://ci.example/run/1'},
              {kind:'comment',text:'新增评论',author:'评审人',detail:'请补充边界测试 <script>alert(1)</script>'}]}],
          watches:[{resource_key:'mr1',artifact:{url:'https://code.example/group/repo/codereview/1',title:'Kryo 5 序列化修复'},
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
    window.EventSource = class { addEventListener() {} close() {} };
  }, {activeChild});
  await page.goto(COCKPIT);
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
  const dialog=page.locator('.resource-inbox-dialog');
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
  const dialog=page.locator('.resource-inbox-dialog');
  await dialog.locator('[data-filter="watches"]').click();
  await dialog.locator('.ri-row').click();
  await expect(dialog.locator('.ri-facts')).toContainText('进行中');
  await expect(dialog.locator('.ri-detail')).toContainText('1 条未解决讨论');
  await expect(dialog.locator('.ri-detail')).toContainText('提交正在变化');
  expect(await page.evaluate(()=>window.__inboxRead)).toEqual([]);
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
});

test('failed reads and acknowledgements stay retryable, without falsely clearing unread',async({page})=>{
  await mount(page);
  await page.evaluate(()=>{window.__inboxFailure=true;});
  await page.locator('.resource-inbox-entry').click();
  const dialog=page.locator('.resource-inbox-dialog');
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
  const dialog=page.locator('.resource-inbox-dialog');
  await expect(dialog.locator('[data-filter="watches"]')).toHaveClass(/on/);
  await expect(dialog.locator('.ri-detail')).toContainText('Kryo 5 序列化修复');
  await expect(dialog.locator('.ri-facts')).toContainText('1 条未解决讨论');
  expect(await page.evaluate(()=>window.__inboxRead)).toEqual([]);
});
