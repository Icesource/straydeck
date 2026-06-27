// Sandboxed UI tests for the attention Dynamic Island (DD-044 切片2). Loads the
// REAL island/index.html in headless Chromium, injects mock /api/data + /api/live
// (via window.__ISLAND_MOCK) and a mock __TAURI__ bridge. Verifies the top-level
// rollup (subcard needs_you → calm parent), grouping, rendering, and click→summon.
const { test, expect } = require('@playwright/test');
const path = require('path');

const ISLAND = 'file://' + path.resolve(__dirname, '../../island/index.html');

// dashboard: a calm parent (c5) with a needs_you subcard (c5a) → c5 must roll up to needs.
const DATA = {
  mindmap: { workspaces: [
    { name: 'hsf-workspace', initiatives: [
      { id: 'c1', name: 'HSF E2E 仓库规范梳理', sessions: ['s1'], t: '5天' },
      { id: 'c2', name: 'HSF RPC 方向 OKR 梳理', sessions: ['s2'], t: '1h' },
      { id: 'c3', name: 'HSF 机器人人格库建设', sessions: ['s3'], t: '2m' },
      { id: 'c4', name: '新卡 · hsf-workspace', sessions: ['s4'], t: '2天' },
    ]},
    { name: 'claude-stray', initiatives: [
      { id: 'c5', name: 'claude-stray 驾驶舱', sessions: ['s5'], t: '6h' },
      { id: 'c5a', name: 'DD-044 桌面壳', sessions: ['s5a'], parent_session_id: 's5', t: '3h' },
    ]},
    { name: 'ai-study', initiatives: [
      { id: 'c6', name: '第 0 课地图制作', sessions: ['s6'], t: '30天' },
    ]},
    { name: 'fitness', initiatives: [
      { id: 'c7', name: '健身计划完整协商与执行', sessions: ['s7'], t: '6天' },
    ]},
  ]},
};
const LIVE = {
  s1: { status: 'needs_you', reason: '确认是否落地 CI 性能分析文档' },
  s2: { status: 'needs_you', reason: '确认是否合并 KR4 进 O1' },
  s3: { status: 'running' },
  s4: { status: 'idle' },
  s5: { status: 'idle' },              // calm parent
  s5a: { status: 'needs_you', reason: '等你确认合并到主卡' }, // subcard → rolls up to c5
  s6: { status: 'running' },
  s7: { status: 'idle' },
};

async function mount(page) {
  await page.addInitScript(({ data, live }) => {
    window.__MOCK_CALLS = [];
    window.__MOCK_INVOKE = (cmd, args) => { window.__MOCK_CALLS.push({ cmd, args }); return Promise.resolve(null); };
    window.__MOCK_LISTEN = () => Promise.resolve(() => {});
    window.__ISLAND_MOCK = { data, live };
  }, { data: DATA, live: LIVE });
  await page.goto(ISLAND);
  await page.waitForSelector('.L3 .leaf, .mind .leaf', { timeout: 8000 }).catch(() => {});
}

test('top-level rollup: calm parent with needs_you subcard shows needs + subcard badge', async ({ page }) => {
  await mount(page);
  // c5a (subcard) must NOT appear as a top-level leaf
  const names = await page.$$eval('#mind .leaf .ln', els => els.map(e => e.textContent));
  expect(names).toContain('claude-stray 驾驶舱');
  expect(names).not.toContain('DD-044 桌面壳'); // subcard filtered out of top level
  // exactly 7 top-level cards
  expect(names.length).toBe(7);
  // c5 leaf rolled up to needs + shows ⑃1 subcard-needs badge
  const c5 = page.locator('#mind .leaf', { hasText: 'claude-stray 驾驶舱' });
  await expect(c5).toHaveClass(/needs/);
  await expect(c5.locator('.lsub')).toHaveText('⑃1');
});

test('counts: 等你3 在跑2 闲置2', async ({ page }) => {
  await mount(page);
  const sum = await page.$eval('#l3sum', e => e.textContent);
  expect(sum).toContain('等你 3');
  expect(sum).toContain('在跑 2');
  expect(sum).toContain('闲置 2');
  // L1 head shows ⚠3 ◐2
  const head = await page.$eval('#head', e => e.textContent);
  expect(head).toContain('⚠3');
  expect(head).toContain('◐2');
});

test('L1 spectrum has one segment per top-level card (7), grouped by workspace (4 groups)', async ({ page }) => {
  await mount(page);
  expect(await page.locator('#spectrum .seg').count()).toBe(7);
  expect(await page.locator('#spectrum .ws-grp').count()).toBe(4);
});

test('clicking a card → open_work_surface(card); terminal button → open_work_surface(terminal)', async ({ page }) => {
  await mount(page);
  // expand to L3 so its leaves are the active (clickable) layer
  await page.evaluate(() => window.__island.setLevel(3));
  await page.locator('#mind .leaf', { hasText: 'HSF E2E 仓库规范梳理' }).click();
  let calls = await page.evaluate(() => window.__MOCK_CALLS.filter(c => c.cmd === 'open_work_surface'));
  expect(calls.find(c => c.args.sid === 's1' && c.args.view === 'card')).toBeTruthy();

  // terminal button on the L2 row → work surface focused on its terminal tab
  await page.evaluate(() => window.__island.setLevel(2));
  await page.locator('#l2list .row', { hasText: 'HSF E2E 仓库规范梳理' }).locator('.term').click();
  calls = await page.evaluate(() => window.__MOCK_CALLS.filter(c => c.cmd === 'open_work_surface'));
  expect(calls.find(c => c.args.sid === 's1' && c.args.view === 'terminal')).toBeTruthy();
});

test('L2 active list shows only needs+running (5), idle collapsed', async ({ page }) => {
  await mount(page);
  // force L2 by simulating the level event path: set data-level + render is hover-driven;
  // assert the L2 list content directly
  const rows = await page.$$eval('#l2list .row .nm', els => els.map(e => e.textContent));
  expect(rows.length).toBe(5); // 3 needs + 2 running
  const more = await page.$eval('#l2more', e => e.textContent);
  expect(more).toContain('闲置');
});
