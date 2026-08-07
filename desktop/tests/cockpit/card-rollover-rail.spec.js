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
