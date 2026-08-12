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
  await expect(page.locator('.termside .tside-empty')).toHaveText('还没有子卡');
  await expect(page.locator('.termside .tside-add')).toBeVisible();
  await expect(page.locator('.ttab.on > .tt-status')).toHaveClass(/done_unread/);
  const resolved = await page.evaluate(() => {
    const row = findRowForSid('sid-resumed');
    return { id: row.id, session: row.session, band: row.band };
  });
  expect(resolved).toEqual({
    id: 'card::sid-origin', session: 'sid-resumed', band: 'done_unread',
  });
});

test('root and child transcript aliases render one stable family tab', async ({ page }) => {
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
      status: 'active', sessions: ['child-origin'],
      current_session_id: 'child-current',
      parent_session_id: 'parent-origin',
      merge_status: { merged: false, ahead: 1, dirty: false },
      attention_phase: 'done_unread', last_activity_at: new Date().toISOString(),
      artifacts: [],
    };
    const tabs = [{
      sid: 'parent-current', kind: 'card', card_id: 'card::parent-stable',
      name: 'stray 长期主卡', agent: 'codex', parent_card_id: '',
      parent_sid: '', origin_sid: 'parent-origin',
    }, {
      sid: 'child-current', kind: 'card', card_id: 'card::child-stable',
      name: '机动卡', agent: 'codex', parent_card_id: 'card::parent-stable',
      parent_sid: 'parent-current', origin_sid: 'child-origin',
    }];
    window.__MERGE_BODIES = [];
    window.fetch = (url, options) => {
      const value = String(url);
      if (value.includes('/api/data')) return ok({
        mindmap: { workspaces: [{ name: 'stray', initiatives: [parent, child] }] },
        archived: [], config: { lang: 'zh' },
      });
      if (value.includes('/api/terminal-tabs')) return ok({
        sids: ['parent-current', 'child-current'], active: 'child-current', tabs,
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
    const parentFrame = addTerm('parent-origin', 'about:blank', true);
    const childFrame = addTerm('child-current', 'about:blank', true);
    parentFrame.dataset.ready = childFrame.dataset.ready = '1';
    WORKBENCH.dispatch({
      type: 'TABS_REPLACE',
      sids: ['parent-origin', 'parent-current', 'child-current'],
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
  await expect(page.locator('.ttab')).toHaveCount(1);
  await expect(page.locator('.ttab')).toContainText('stray 长期主卡');
  await expect(page.locator('.ttab')).not.toHaveClass(/closed/);
  await expect(page.locator('.termside .tside-h')).toContainText('stray 长期主卡');
  await expect(page.locator('.termside .tside-item')).toContainText('机动卡');

  // A merge click is a child action, not a row activation. It must open the
  // in-page prompt and submit the stable Card's current Session, never the
  // historical transcript SID retained in sessions[0].
  const childRow = page.locator('.termside .tside-item', { hasText: '机动卡' });
  await childRow.hover();
  await childRow.locator('.ts-merge').click();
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

test('spawn dialog stays zero-config and sends no delivery mode', async ({ page }) => {
  await page.addInitScript(() => {
    const ok = body => Promise.resolve({
      ok: true, status: 200, json: () => Promise.resolve(body),
    });
    const parent = {
      id: 'card::parent', name: '主卡', agent: 'codex', status: 'active',
      sessions: ['parent'], current_session_id: 'parent',
      code_location: { main_repo: '/repo', worktree: '/repo', branch: 'main' },
      attention_phase: 'idle', last_activity_at: new Date().toISOString(), artifacts: [],
    };
    window.__SPAWN_BODY = null;
    window.fetch = (url, options = {}) => {
      const value = String(url);
      if (value.includes('/api/data')) return ok({
        mindmap: { workspaces: [{ name: 'repo', initiatives: [parent] }] },
        archived: [], config: { lang: 'zh' },
      });
      if (value.includes('/api/new-session')) {
        window.__SPAWN_BODY = JSON.parse(options.body);
        return ok({ ok: true, worktree_name: 'plain-child' });
      }
      if (value.includes('/api/terminal-tabs')) return ok({ sids: [], active: '', tabs: [] });
      if (value.includes('/api/terminals')) return ok({ terminals: [] });
      if (value.includes('/api/live')) return ok({ live: {} });
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof window.spawnSubcardFromUI === 'function');
  await page.evaluate(async () => { await loadData(); spawnSubcardFromUI(null, 'parent'); });
  await expect(page.locator('#scDelivery')).toHaveCount(0);
  await page.locator('#scTask').fill('推进 MR');
  await page.locator('#scName').fill('plain-child');
  await page.locator('#scGo').click();
  await expect.poll(() => page.evaluate(() => window.__SPAWN_BODY)).not.toBeNull();
  const body = await page.evaluate(() => window.__SPAWN_BODY);
  expect(body).toMatchObject({
    parent: 'parent', cwd: '/repo', worktree: true,
    name: 'plain-child', prompt: '推进 MR',
  });
  expect(body).not.toHaveProperty('delivery_mode');
});
