const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

test('resumed stable Card keeps dashboard status and an empty child rail', async ({ page }) => {
  await page.addInitScript(() => {
    const ok = body => Promise.resolve({
      ok: true, status: 200, json: () => Promise.resolve(body),
    });
    const origin = 'sid-origin';
    const current = 'sid-resumed';
    const cardId = 'card::stable-clockwork';
    const initiative = {
      id: `card::${origin}`,
      name: '引擎与手感原型确认',
      agent: 'codex',
      status: 'active',
      sessions: [origin],
      attention_phase: 'done_unread',
      attention_reason: 'AI 已完成，待查看',
      attention_since: new Date().toISOString(),
      last_activity_at: new Date().toISOString(),
      artifacts: [],
    };
    window.fetch = (url) => {
      const value = String(url);
      if (value.includes('/api/data')) return ok({
        mindmap: { workspaces: [{ name: 'clockwork-folktale', initiatives: [initiative] }] },
        archived: [], config: { lang: 'zh' },
      });
      if (value.includes('/api/terminal-tabs')) return ok({
        sids: [current], active: current, tabs: [{
          sid: current, kind: 'card', card_id: cardId,
          name: 'Clockwork Folktale 游戏项目', agent: 'codex',
          parent_card_id: '', parent_sid: '', origin_sid: origin,
        }],
      });
      if (value.includes('/api/terminals')) return ok({
        terminals: [{ sid: current, kind: 'card', agent: 'codex', url: 'about:blank' }],
      });
      if (value.includes('/api/live')) return ok({ live: {} });
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof window.setActiveTerm === 'function');
  await page.evaluate(async () => {
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    await loadData();
    await serverTerminalTabs();
    const modal = getTermModal();
    const frame = addTerm('sid-resumed', 'about:blank', true);
    frame.dataset.ready = '1';
    _revealTerm(modal);
    setActiveTerm('sid-resumed');
  });

  await expect(page.locator('.termside')).toBeVisible();
  await expect(page.locator('.termside .tside-h')).toContainText('引擎与手感原型确认');
  await expect(page.locator('.termside .family-nav-group')).toHaveCount(1);
  await expect(page.locator('.termside .family-nav-children')).toHaveCount(0);
  await expect(page.locator('.termside').getByRole('button', {name:'＋ 子卡',exact:true})).toBeVisible();
  await expect(page.locator('.termside .tside-inherit')).toBeEnabled();
  await expect(page.locator('.termtabs')).toBeHidden();
  await expect(page.locator('.ttab.on > .tt-status')).toHaveClass(/done_unread/);
  const resolved = await page.evaluate(() => {
    const row = findRowForSid('sid-resumed');
    return { id: row.id, session: row.session, band: row.band };
  });
  expect(resolved).toEqual({
    id: 'card::sid-origin', session: 'sid-resumed', band: 'done_unread',
  });
});

test('root and child transcript aliases render stable Card tabs and one-hop family navigation', async ({ page }) => {
  await page.addInitScript(() => {
    const ok = body => Promise.resolve({
      ok: true, status: 200, json: () => Promise.resolve(body),
    });
    const parent = {
      id: 'card::parent-origin', name: 'stray 长期主卡', agent: 'codex',
      status: 'active', sessions: ['parent-origin'],
      current_session_id: 'parent-current',
      attention_phase: 'done_unread', last_activity_at: new Date().toISOString(),
      artifacts: [],
    };
    const child = {
      id: 'card::child-origin', name: '机动卡', agent: 'codex',
      subtitle: '子卡单击创建',
      status: 'active', sessions: ['child-origin'],
      current_session_id: 'child-current',
      parent_session_id: 'parent-origin',
      merge_status: { merged: false, ahead: 1, dirty: false },
      attention_phase: 'done_unread', last_activity_at: new Date().toISOString(),
      artifacts: [],
    };
    const otherParent = {
      id: 'card::other-parent', name: '发布与走查', agent: 'claude',
      status: 'active', sessions: ['other-parent'], current_session_id: 'other-parent-current',
      attention_phase: 'idle', last_activity_at: new Date().toISOString(), artifacts: [],
    };
    const otherChild = {
      id: 'card::other-child', name: '宽屏视觉验收', agent: 'claude',
      subtitle: '终端宽屏进展',
      status: 'active', sessions: ['other-child'], current_session_id: 'other-child-current',
      parent_id: 'card::other-parent', parent_session_id: 'other-parent',
      attention_phase: 'running', last_activity_at: new Date().toISOString(), artifacts: [],
    };
    const tabs = [{
      sid: 'parent-current', kind: 'card', card_id: 'card::parent-stable',
      name: 'stray 长期主卡', agent: 'codex', parent_card_id: '',
      parent_sid: '', origin_sid: 'parent-origin',
    }, {
      sid: 'child-current', kind: 'card', card_id: 'card::child-stable',
      name: '机动卡', agent: 'codex', parent_card_id: 'card::parent-stable',
      parent_sid: 'parent-current', origin_sid: 'child-origin',
    }, {
      sid: 'other-child-current', kind: 'card', card_id: 'card::other-child',
      name: '宽屏视觉验收', agent: 'claude', parent_card_id: 'card::other-parent',
      parent_sid: 'other-parent-current', origin_sid: 'other-child',
    }];
    window.__MERGE_BODIES = [];
    window.fetch = (url, options) => {
      const value = String(url);
      if (value.includes('/api/data')) return ok({
        mindmap: { workspaces: [
          { name: 'stray', initiatives: [parent, child] },
          { name: 'release', initiatives: [otherParent, otherChild] },
        ] },
        archived: [], config: { lang: 'zh' },
      });
      if (value.includes('/api/terminal-tabs')) return ok({
        sids: ['parent-current', 'child-current', 'other-child-current'], active: 'child-current', tabs,
      });
      if (value.includes('/api/terminals')) return ok({ terminals: [] });
      if (value.includes('/api/live')) return ok({ live: {} });
      if (value.includes('/api/subcard-merge')) {
        window.__MERGE_BODIES.push(JSON.parse(options.body));
        return ok({ ok: true, target: 'main' });
      }
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof window.setActiveTerm === 'function');
  const roots = await page.evaluate(async () => {
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    await loadData();
    await serverTerminalTabs();
    const modal = getTermModal();
    const parentFrame = addTerm('parent-current', 'about:blank', true);
    const childFrame = addTerm('child-current', 'about:blank', true);
    const otherChildFrame = addTerm('other-child-current', 'about:blank', true);
    parentFrame.dataset.ready = childFrame.dataset.ready = otherChildFrame.dataset.ready = '1';
    WORKBENCH.dispatch({
      type: 'TABS_REPLACE',
      sids: ['parent-origin', 'parent-current', 'child-current', 'other-child-current'],
      active: 'child-current',
    });
    _revealTerm(modal);
    setActiveTerm('child-current');
    return {
      parentOrigin: familyRootSid('parent-origin'),
      parentCurrent: familyRootSid('parent-current'),
      childOrigin: familyRootSid('child-origin'),
      childCurrent: familyRootSid('child-current'),
    };
  });

  expect(roots).toEqual({
    parentOrigin: 'parent-current', parentCurrent: 'parent-current',
    childOrigin: 'parent-current', childCurrent: 'parent-current',
  });
  // The revisioned tab stream still owns membership/order, but the left rail
  // is the only visible navigator.
  await expect(page.locator('.termtabs')).toBeHidden();
  await expect(page.locator('.ttab')).toHaveCount(3);
  await expect(page.locator('.ttab').nth(0)).toContainText('stray 长期主卡');
  await expect(page.locator('.ttab').nth(1)).toContainText('机动卡');
  await expect(page.locator('.ttab').nth(1)).toHaveClass(/sub/);
  await expect(page.locator('.ttab').nth(1).locator('.tt-family')).toHaveCount(1);
  await expect(page.locator('.ttab.cold')).toHaveCount(0);
  const tabKeys = await page.locator('.ttab').evaluateAll(tabs => tabs.map(t => t.dataset.cardId));
  expect(tabKeys).toEqual(['card::parent-stable', 'card::child-stable', 'card::other-child']);
  await expect(page.locator('.termside .family-nav-group')).toHaveCount(2);
  await expect(page.locator('.termside .family-nav-root').filter({ hasText: 'stray 长期主卡' })).toBeVisible();
  await expect(page.locator('.termside .tside-item').filter({ hasText: '机动卡' })).toBeVisible();
  await expect(page.locator('.termside .ws-nav-guide')).toContainText('闲聊与 Card 共用一个工作集；任一项都可一跳进入');
  const childRow = page.locator('.termside .tside-item', { hasText: '机动卡' });

  // Activation changes family emphasis, never whether a child's progress or
  // delivery state is visible. Another family's child stays directly reachable.
  const otherChildRow = page.locator('.family-nav-group[data-family-id="card::other-parent"] .tside-item', { hasText: '宽屏视觉验收' });
  await expect(page.locator('.family-nav-group[data-family-id="card::other-parent"]')).not.toHaveClass(/current/);
  await expect(otherChildRow.locator('.ts-sub')).toHaveText('终端宽屏进展');
  await expect(otherChildRow.locator('.ts-sub')).toBeVisible();
  await otherChildRow.click({ force: true });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'other-child-current');
  await expect(page.locator('.family-nav-group[data-family-id="card::parent-origin"]')).not.toHaveClass(/current/);
  await expect(childRow.locator('.ts-sub')).toHaveText('子卡单击创建');
  await expect(childRow.locator('.ts-sub')).toBeVisible();
  await expect(childRow.locator('.mbadge')).toHaveText('⎌1');
  await expect(childRow.locator('.mbadge')).toBeVisible();
  await page.locator('.family-nav-group[data-family-id="card::parent-origin"] .tside-item', { hasText: '机动卡' }).click({ force: true });

  // From the current child, one click reaches the root and one click reaches
  // the child again; no top-level tab selection is needed in between.
  await page.locator('.family-nav-group[data-family-id="card::parent-origin"] .family-nav-root').click({ force: true });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'parent-current');
  await page.locator('.family-nav-group[data-family-id="card::parent-origin"] .tside-item', { hasText: '机动卡' }).click({ force: true });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'child-current');
  // Another focus family's child remains one click away in the same rail.
  await page.locator('.family-nav-group[data-family-id="card::other-parent"] .tside-item', { hasText: '宽屏视觉验收' }).click({ force: true });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'other-child-current');
  const otherFamily = page.locator('.family-nav-group[data-family-id="card::other-parent"]');
  await expect(page.locator('.termside .family-nav-group')).toHaveCount(2);
  await expect(otherFamily).toBeVisible();
  await otherFamily.locator('.tside-item', { hasText: '宽屏视觉验收' }).hover();
  await expect(otherFamily.locator('.ts-merge')).toBeVisible();

  await page.locator('.family-nav-group[data-family-id="card::parent-origin"] .tside-item', { hasText: '机动卡' }).click({ force: true });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'child-current');

  // A merge click is a child action, not a row activation. It must open the
  // in-page prompt and submit the stable Card's current Session, never the
  // historical transcript SID retained in sessions[0].
  const mergeChildRow = page.locator('.termside .tside-item', { hasText: '机动卡' });
  await mergeChildRow.hover();
  await mergeChildRow.locator('.ts-merge').click();
  await expect(page.locator('#cfDlg')).toBeVisible();
  await page.locator('#cfDlg #cfIn').fill('main');
  await page.locator('#cfDlg #cfYes').click();
  await expect.poll(() => page.evaluate(() => window.__MERGE_BODIES.length)).toBe(1);
  expect(await page.evaluate(() => window.__MERGE_BODIES[0])).toEqual({
    sid: 'child-current', target: 'main', force: false,
  });
});

test('a pushed child is safe to close but still offers optional merge-back', async ({ page }) => {
  await page.addInitScript(() => {
    const ok = body => Promise.resolve({
      ok: true, status: 200, json: () => Promise.resolve(body),
    });
    const now = new Date().toISOString();
    const parent = {
      id: 'card::parent', name: '主卡', agent: 'codex', status: 'active',
      sessions: ['parent'], current_session_id: 'parent',
      attention_phase: 'idle', last_activity_at: now, artifacts: [],
    };
    const child = {
      id: 'card::pushed', name: '已推送 MR 子卡', agent: 'codex', status: 'active',
      sessions: ['pushed'], current_session_id: 'pushed', parent_id: 'card::parent',
      merge_status: {
        merged: false, pushed: true, ahead: 0, local_ahead: 1, dirty: false,
      },
      attention_phase: 'idle', last_activity_at: now, artifacts: [],
    };
    window.fetch = (url) => {
      const value = String(url);
      if (value.includes('/api/data')) return ok({
        mindmap: { workspaces: [{ name: 'repo', initiatives: [parent, child] }] },
        archived: [], config: { lang: 'zh' },
      });
      if (value.includes('/api/terminal-tabs')) return ok({
        sids: ['parent', 'pushed'], active: 'pushed', tabs: [{
          sid: 'parent', kind: 'card', card_id: 'card::parent', name: '主卡',
          agent: 'codex', parent_card_id: '', parent_sid: '', origin_sid: 'parent',
        }, {
          sid: 'pushed', kind: 'card', card_id: 'card::pushed', name: '已推送 MR 子卡',
          agent: 'codex', parent_card_id: 'card::parent', parent_sid: 'parent',
          origin_sid: 'pushed',
        }],
      });
      if (value.includes('/api/terminals')) return ok({ terminals: [] });
      if (value.includes('/api/live')) return ok({ live: {} });
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof window.setActiveTerm === 'function');
  await page.evaluate(async () => {
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    await loadData();
    await serverTerminalTabs();
    const modal = getTermModal();
    const frame = addTerm('pushed', 'about:blank', true);
    frame.dataset.ready = '1';
    _revealTerm(modal);
    setActiveTerm('pushed');
  });

  const childRow = page.locator('.termside .tside-item', { hasText: '已推送 MR 子卡' });
  await expect(childRow.locator('.mbadge')).toHaveText('↑');
  await expect(childRow.locator('.ts-merge')).toHaveText('合并');
});

for (const [inheritContext, supported, sourceChild] of [[false, true, false], [true, true, false], [true, false, false], [true, true, true]]) {
test(`one click creates a ${inheritContext ? 'context-inheriting' : 'blank'} sub-card: server support ${supported}, child source ${sourceChild}`, async ({ page }) => {
  await page.setViewportSize({width: 1440, height: 900});
  await page.addInitScript(({supported}) => {
    const ok = body => Promise.resolve({
      ok: true, status: 200, json: () => Promise.resolve(body),
    });
    const parent = {
      id: 'card::parent', name: '主卡', agent: 'codex', status: 'active',
      sessions: ['parent'], current_session_id: 'parent',
      code_location: { main_repo: '/repo', worktree: '/repo/.claude/worktrees/parent', branch: 'docs/feature' },
      attention_phase: 'idle', last_activity_at: new Date().toISOString(), artifacts: [],
    };
    const child = {...parent, id:'card::source-child', name:'漏洞修复', sessions:['child-old'], current_session_id:'child-new',
      parent_id:parent.id, parent_session_id:'parent',
      code_location:{main_repo:'/repo',worktree:'/repo/.claude/worktrees/source-child',branch:'fix/security'}};
    const claude = {...child, id:'card::claude-child', name:'Claude 排查', agent:'claude', sessions:['claude-child'],current_session_id:'claude-child'};
    const unrelated = {...parent,id:'card::unrelated',name:'其他组',sessions:['unrelated'],current_session_id:'unrelated'};
    window.__SPAWN_BODY = null;
    window.fetch = (url, options = {}) => {
      const value = String(url);
      if (value.endsWith('/ping')) return ok(supported ? {subcard_context_fork:true} : {});
      if (value.includes('/api/data')) return ok({
        mindmap: { workspaces: [{ name: 'repo', initiatives: [parent,child,claude,unrelated] }] },
        archived: [], config: { lang: 'zh' },
      });
      if (value.includes('/api/new-session')) {
        window.__SPAWN_BODY = JSON.parse(options.body);
        return ok({
          ok: true, url: 'about:blank#plain-child', token: 'new-plain-child',
          agent: 'codex', worktree_name: 'task-a1b2c3',
          name: '新子卡 · task-a1b2c3',
        });
      }
      if (value.includes('/api/terminal-tabs')) return ok({ sids: [], active: '', tabs: [] });
      if (value.includes('/api/terminals')) return ok({ terminals: [] });
      if (value.includes('/api/live')) return ok({ live: {} });
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  }, {supported});

  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof window.spawnSubcardFromUI === 'function');
  await page.evaluate(async () => {
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    await loadData();
    const modal = getTermModal();
    addTerm('parent', 'about:blank', true).dataset.ready = '1';
    _revealTerm(modal);
    setActiveTerm('parent');
  });
  const actions = page.locator('.family-nav-actions');
  await expect(actions.locator('button')).toHaveCount(2);
  const rects = await actions.locator('button').evaluateAll(buttons => buttons.map(b => {
    const r = b.getBoundingClientRect(); return {x:r.x, y:r.y, width:r.width, right:r.right};
  }));
  expect(rects[0].width).toBeGreaterThan(50);
  expect(Math.abs(rects[0].y - rects[1].y)).toBeLessThan(1);
  expect(rects[0].right).toBeLessThan(rects[1].x);
  await page.screenshot({path:test.info().outputPath('subcard-actions.png'), animations:'disabled'});
  await actions.getByRole('button', {name: inheritContext ? '＋ 继承' : '＋ 子卡', exact:true}).click();
  if (inheritContext) {
    const dialog=page.getByRole('dialog', {name:'继承哪张卡？'});
    await expect(dialog).toBeVisible();
    const box=await dialog.boundingBox();
    expect(Math.abs(box.x+box.width/2-720)).toBeLessThan(2);
    expect(Math.abs(box.y+box.height/2-450)).toBeLessThan(2);
    await expect(dialog.getByRole('button', {name:'子卡 Claude 排查'})).toBeDisabled();
    await expect(dialog.getByText('其他组', {exact:true})).toHaveCount(0);
    expect(await page.evaluate(() => window.__SPAWN_BODY)).toBeNull();
    // Cancel leaves the Card set unchanged and restores the entry for a new choice.
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    expect(await page.evaluate(() => window.__SPAWN_BODY)).toBeNull();
    await actions.getByRole('button', {name:'＋ 继承',exact:true}).click();
    await page.screenshot({path:test.info().outputPath('context-source-picker.png'),animations:'disabled'});
    await dialog.getByRole('button', {name:sourceChild?'子卡 漏洞修复':'主卡 主卡',exact:true}).click();
    await expect(dialog).toHaveCount(0);
  }
  if (!supported) {
    await expect(page.getByText('服务尚未支持继承上下文，请更新并重启 Stray', {exact:true})).toBeVisible();
    expect(await page.evaluate(() => window.__SPAWN_BODY)).toBeNull();
    return;
  }
  await expect(page.locator('#scDlg')).toHaveCount(0);
  await expect.poll(() => page.evaluate(() => window.__SPAWN_BODY)).not.toBeNull();
  const body = await page.evaluate(() => window.__SPAWN_BODY);
  expect(body).toMatchObject({
    parent: inheritContext?(sourceChild?'card::source-child':'card::parent'):'parent',
    cwd: '/repo/.claude/worktrees/'+(sourceChild?'source-child':'parent'), worktree: true,
    name: '', prompt: '', agent: 'codex', inherit_context: inheritContext,
  });
  expect(body).not.toHaveProperty('delivery_mode');
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'new-plain-child');
  // The fake about:blank terminal cannot paint an xterm readiness marker, so
  // its iframe is allowed to time out. The active workbench and its terminal
  // URL are the stable presentation boundary for this contract.
  await expect(page.locator('#termModal .ttnew')).toHaveAttribute(
    'href', 'about:blank#plain-child');
});
}
