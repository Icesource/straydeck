const { test, expect } = require('@playwright/test');
const path = require('path');
const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

async function mount(page, activeChild=false) {
  await page.setViewportSize({width:1440, height:900});
  await page.addInitScript(({activeChild}) => {
    const parent = {id:'parent', name:'HSF 支持 JDK 25', agent:'codex', sessions:['sid-parent'], current_session_id:'sid-parent', work_state:'active'};
    const child = {...parent, id:'child', name:'Dosa Rapid Hessian 故障排查', sessions:['sid-child'], current_session_id:'sid-child', parent_id:'parent', parent_session_id:'sid-parent'};
    let archived = false;
    window.__calls = []; window.__archiveError = false; window.__historyError = false;
    const ok = (data, status=200) => Promise.resolve({ok:status===200,status,json:async()=>data});
    window.fetch = (url, opts={}) => {
      const u = String(url), body = opts.body ? JSON.parse(opts.body) : null;
      window.__calls.push({url:u,body});
      if (u.includes('/api/data')) return ok({mindmap:{workspaces:[{name:'hsf-workspace',initiatives:archived?[parent]:[parent,child]}]},archived:[],config:{lang:'zh'}});
      if (u.includes('/api/subtasks')) {
        if (window.__historyError) return ok({error:'读取归档失败'},500);
        return ok({parent:'parent',subcards:[
          ...(archived?[{id:'child',name:child.name,parent_id:'parent',work_state:'archived',archived_at:'2026-11-19T02:00:00Z'}]:[]),
          {id:'old',name:'三年前的兼容性验证',parent_id:'parent',work_state:'archived',archived_at:'2023-01-01T02:00:00Z'},
          {id:'blank',name:'尚未首聊的子卡',parent_id:'parent',work_state:'archived',archived_at:'2022-01-01T02:00:00Z'},
        ]});
      }
      if (u.includes('/api/archive')) {
        if (window.__archiveError) return ok({error:'归档失败，请重试'},500);
        archived=true; return ok({ok:true,card_id:'child',work_state:'archived'});
      }
      if (u.includes('/api/unarchive')) { archived=false; return ok({ok:true}); }
      if (u.includes('/api/terminal-tabs')) return ok({sids:activeChild&&!archived?['sid-parent','sid-child']:['sid-parent'],active:activeChild&&!archived?'sid-child':'sid-parent',tabs:[{sid:'sid-parent',card_id:'parent',name:parent.name,kind:'card',agent:'codex'},...(activeChild&&!archived?[{sid:'sid-child',card_id:'child',parent_card_id:'parent',parent_sid:'sid-parent',name:child.name,kind:'card',agent:'codex'}]:[])]});
      if (u.includes('/api/terminals')) return ok({terminals:[{sid:'sid-parent',kind:'card',agent:'codex',url:'about:blank'},...(activeChild&&!archived?[{sid:'sid-child',kind:'card',agent:'codex',url:'about:blank'}]:[])]});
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

test('archiving the selected child returns to the parent with archive access', async ({page}) => {
  await mount(page, true);
  const child=page.locator('.termside [data-card-id="child"]');
  await expect(child).toHaveAttribute('aria-current','true');
  await child.hover(); await child.locator('.ts-close').click();
  await page.locator('.subcard-archive').click();
  await expect(page.locator('.subcard-dialog')).toHaveCount(0);
  await expect(child).toHaveCount(0);
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid','sid-parent');
  await expect(page.locator('.family-archive-entry')).toBeVisible();
});

test('child cross offers archive/delete; archive leaves active family and restores under parent', async ({page}) => {
  await mount(page);
  const child=page.locator('.termside [data-card-id="child"]');
  await child.hover(); await child.locator('.ts-close').click();
  const dialog=page.locator('.subcard-dialog');
  await expect(dialog).toContainText('保留对话和工作目录');
  await expect(dialog.locator('.subcard-delete')).toContainText('无法恢复');
  expect(await page.evaluate(()=>window.__calls.some(c=>c.url.includes('/api/archive')))).toBe(false);
  await page.screenshot({path:test.info().outputPath('subcard-actions.png')});
  await dialog.locator('.subcard-archive').click();
  await expect(dialog).toHaveCount(0);
  await expect(child).toHaveCount(0);
  expect(await page.evaluate(()=>window.__calls.filter(c=>c.url.includes('/api/archive')).map(c=>c.body))).toEqual([
    expect.objectContaining({id:'child',event_id:expect.stringContaining('card-command::archive::child::')}),
  ]);
  expect(await page.evaluate(()=>window.__calls.some(c=>c.url.includes('/api/subcard-close')))).toBe(false);
  await page.locator('.family-archive-entry').click();
  await expect(dialog.locator('.subcard-archive-row')).toHaveCount(3);
  await expect(dialog).toContainText('三年前的兼容性验证');
  await expect(dialog.locator('[data-card-id="blank"] .subcard-restore')).toBeEnabled();
  await dialog.locator('input').fill('Hessian');
  await expect(dialog.locator('.subcard-archive-row')).toHaveCount(1);
  await dialog.locator('input').fill('');
  await page.screenshot({path:test.info().outputPath('subcard-history.png')});
  await dialog.locator('[data-card-id="child"] .subcard-restore').click();
  await expect(dialog.locator('[data-card-id="child"]')).toHaveCount(0);
  await expect(child).toBeVisible();
  await expect(page.locator('.family-nav-group[data-family-id="parent"] [data-card-id="child"]')).toBeVisible();
});

test('cancel and browsing are read-only; archive and history failures stay retryable', async ({page}) => {
  await mount(page);
  const child=page.locator('.termside [data-card-id="child"]');
  await child.hover(); await child.locator('.ts-close').click();
  await page.keyboard.press('Escape');
  await expect(page.locator('.subcard-dialog')).toHaveCount(0);
  expect(await page.evaluate(()=>window.__calls.some(c=>c.url.includes('/api/archive')))).toBe(false);
  await child.hover(); await child.locator('.ts-close').click();
  await page.evaluate(()=>{window.__archiveError=true;});
  await page.locator('.subcard-archive').click();
  await expect(page.locator('.subcard-dialog-error')).toContainText('归档失败');
  await expect(child).toBeVisible();
  await expect(page.locator('.subcard-archive')).toBeEnabled();
  await page.locator('.subcard-dialog-dismiss').click();
  await page.evaluate(()=>{window.__historyError=true;});
  await page.locator('.family-archive-entry').click();
  await expect(page.locator('.subcard-dialog-error')).toContainText('读取归档失败');
  await page.evaluate(()=>{window.__historyError=false;});
  await page.locator('.subcard-archive-retry').click();
  await expect(page.locator('.subcard-archive-row')).toHaveCount(2);
  await page.locator('.subcard-dialog-dismiss').click();
  await expect(page.locator('.subcard-dialog')).toHaveCount(0);
  expect(await page.evaluate(()=>window.__calls.some(c=>/\/api\/(?:unarchive|send|subcard-close)$/.test(c.url)))).toBe(false);
});
