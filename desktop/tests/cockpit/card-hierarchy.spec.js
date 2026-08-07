const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

test('board counts only root Cards when an old parent is absent from the projection', async ({ page }) => {
  await page.addInitScript(() => {
    const initiatives = [
      { id: 'idle-main', name: '唯一闲置主卡', sessions: ['idle-main-sid'], attention_phase: 'idle' },
      ...Array.from({ length: 5 }, (_, i) => ({
        id: `review-main-${i}`, name: `待查看主卡${i + 1}`,
        sessions: [`review-main-sid-${i}`], attention_phase: 'done_unread',
      })),
      ...Array.from({ length: 3 }, (_, i) => ({
        id: `orphan-idle-${i}`, name: `历史闲置子卡${i + 1}`,
        parent_id: 'retired-parent', sessions: [`orphan-idle-sid-${i}`], attention_phase: 'idle',
      })),
      { id: 'orphan-review', name: '历史待查看子卡', parent_id: 'retired-parent',
        sessions: ['orphan-review-sid'], attention_phase: 'done_unread' },
    ];
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = url => String(url).includes('/api/data')
      ? ok({ mindmap: { workspaces: [{ name: 'alignment', initiatives }] }, archived: [], config: { lang: 'zh' } })
      : ok({ live: {}, terminals: [] });
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof DATA !== 'undefined' && DATA.rows?.length > 0);

  const model = await page.evaluate(() => ({
    counts: DATA.counts,
    roots: DATA.rows.map(row => row.name),
    all: DATA.allRows.map(row => ({ name: row.name, parent_id: row.parent_id })),
  }));
  expect(model.counts.idle).toBe(1);
  expect(model.counts.done_unread).toBe(5);
  expect(model.roots).not.toContain('历史闲置子卡1');
  expect(model.roots).not.toContain('历史待查看子卡');
  expect(model.all).toContainEqual({ name: '历史待查看子卡', parent_id: 'retired-parent' });
});

test('board rolls a running sub-card up to its calm root Card', async ({ page }) => {
  await page.addInitScript(() => {
    const initiatives = [
      { id: 'root', name: 'stray 长期主卡', sessions: ['root-sid'], attention_phase: 'done_unread' },
      { id: 'child', name: '状态修复子卡', parent_id: 'root', sessions: ['child-sid'], attention_phase: 'running' },
    ];
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = url => String(url).includes('/api/data')
      ? ok({ mindmap: { workspaces: [{ name: 'rollup', initiatives }] }, archived: [], config: { lang: 'zh' } })
      : ok({ live: {}, terminals: [] });
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof DATA !== 'undefined' && DATA.rows?.length === 1);
  const model = await page.evaluate(() => ({
    band: DATA.rows[0].band,
    ownBand: DATA.rows[0]._own_band,
    reason: DATA.rows[0].reason,
    childBand: DATA.rows[0].children[0].band,
    counts: DATA.counts,
  }));
  expect(model).toMatchObject({
    band: 'running', ownBand: 'done_unread', childBand: 'running',
    counts: { running: 1 },
  });
  expect(model.reason).toContain('状态修复子卡');
});
