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

test('board keeps root Attention independent from a running sub-card', async ({ page }) => {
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
    reason: DATA.rows[0].reason,
    childBand: DATA.rows[0].children[0].band,
    counts: DATA.counts,
  }));
  expect(model).toMatchObject({
    band: 'done_unread', childBand: 'running',
    counts: { done_unread: 1 },
  });
  expect(model.reason || '').not.toContain('状态修复子卡');
});

test('an archived sub-card leaves its active family on the main board', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('cockpit-view-mig', '1');
    localStorage.setItem('cockpit-view', 'project');
    const initiatives = [
      { id: 'root', name: '仍在工作的主卡', sessions: ['root-sid'],
        work_state: 'active', runtime_policy: 'active', attention_phase: 'idle' },
      { id: 'archived-child', name: '已经归档的子卡', parent_id: 'root',
        sessions: ['child-sid'], work_state: 'archived', runtime_policy: 'hibernated' },
    ];
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = url => String(url).includes('/api/data')
      ? ok({ mindmap: { workspaces: [{ name: 'family', initiatives }] }, archived: [], config: { lang: 'zh' } })
      : ok({ live: {}, terminals: [], sids: [], tabs: [] });
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof DATA !== 'undefined' && DATA.rows?.length === 2);
  const model = await page.evaluate(() => ({
    roots: DATA.rows.map(row => ({ id: row.id, band: row.band })),
    activeChildren: DATA.rows.find(row => row.id === 'root')?.children || [],
  }));
  expect(model.roots).toContainEqual({ id: 'archived-child', band: 'archived' });
  expect(model.activeChildren).toEqual([]);
  await expect(page.locator('.proj .row[data-id="archived-child"]')).toHaveCount(0);
  await expect(page.locator('.mchild-dot[data-card-id="archived-child"]')).toHaveCount(0);
});

test('project mindmap keeps native spatial overview and exposes child state directly', async ({ page }) => {
  await page.setViewportSize({ width: 2560, height: 1200 });
  await page.addInitScript(() => {
    localStorage.setItem('cockpit-view-mig', '1');
    localStorage.setItem('cockpit-view', 'project');
    const workspaces = Array.from({ length: 12 }, (_, i) => ({
      name: `side-${i + 1}`,
      initiatives: [{
        id: `root-${i + 1}`, name: `工作家族 ${i + 1}`,
        sessions: [`root-sid-${i + 1}`], attention_phase: i === 0 ? 'done_unread' : 'idle',
      }, ...(i === 0 ? [{
        id: 'child-1', name: '状态修复子卡', parent_id: 'root-1',
        sessions: ['child-sid-1'], attention_phase: 'running',
      }] : [])],
    }));
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = url => String(url).includes('/api/data')
      ? ok({ mindmap: { workspaces }, archived: [], config: { lang: 'zh', main_workspaces: ['primary-mainline'] } })
      : ok({ live: {}, terminals: [], sids: [], tabs: [] });
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  await page.waitForFunction(() => document.querySelectorAll('.mfamily-leaf').length === 12);
  await expect(page.locator('.mbranch')).toHaveCount(12);
  await expect(page.locator('.mfamily-leaf')).toHaveCount(12);
  const firstFamily = page.locator('.mfamily-leaf[data-family-id="root-1"]');
  await expect(firstFamily.locator('.mleaf')).toHaveAttribute('data-sid', 'root-sid-1');
  await expect(firstFamily.locator('.mchild-dot')).toHaveAttribute('data-sid', 'child-sid-1');
  await expect(firstFamily.locator('.mleaf')).toHaveAttribute('title', /待查看/);
  await expect(firstFamily.locator('.mchild-dot')).toHaveAttribute('title', /处理中|working/);

  const map = await page.locator('.mind').evaluate(el => ({
    height: Math.round(el.getBoundingClientRect().height),
    branches: el.querySelectorAll('.mbranch').length,
    tallest: Math.max(...[...el.querySelectorAll('.mbranch')].map(f => f.getBoundingClientRect().height)),
  }));
  expect(map.branches).toBe(12);
  expect(map.height).toBeLessThan(650);
  expect(map.tallest).toBeLessThan(60);

  const wide = await page.locator('.zone[data-tier="side"]').evaluate(zone => ({
    columns: getComputedStyle(zone).gridTemplateColumns.split(' ').length,
    tops: [...zone.querySelectorAll(':scope > .proj')].map(e => Math.round(e.getBoundingClientRect().top)),
  }));
  expect(wide.columns).toBe(1);
  expect(new Set(wide.tops).size).toBe(12);

  await page.setViewportSize({ width: 820, height: 1000 });
  expect(await page.locator('.zone[data-tier="side"]').evaluate(zone => getComputedStyle(zone).gridTemplateColumns.split(' ').length)).toBe(1);
});

test('a 12-family mainline uses one scan column without breaking details', async ({ page }) => {
  await page.setViewportSize({ width: 2560, height: 1200 });
  await page.addInitScript(() => {
    localStorage.setItem('cockpit-view-mig', '1'); localStorage.setItem('cockpit-view', 'project');
    const initiatives = Array.from({ length: 12 }, (_, i) => ({
      id: `root-${i}`, name: `主卡 ${i + 1}`, sessions: [`sid-${i}`],
      attention_phase: i === 0 ? 'done_unread' : 'idle',
    }));
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = url => String(url).includes('/api/data')
      ? ok({ mindmap: { workspaces: [{ name: 'mainline', initiatives }] }, archived: [], config: { lang: 'zh' },
        // This fixture exercises a main-zone width contract, so declare the
        // tier through the current revisioned user-layout projection instead
        // of relying on the retired empty main_workspaces fallback.
        project_layout: { tiers: { mainline: 'main' }, orders: {} }, project_layout_revision: 1 })
      : ok({ live: {}, terminals: [], sids: [], tabs: [] });
    window.EventSource = class { addEventListener() {} close() {} };
  });
  await page.goto(COCKPIT);
  await page.waitForFunction(() => document.querySelectorAll('.zone[data-tier="main"] .family-board-item').length === 12);
  // With no Workbench active Card, the first mainline is the one quiet default
  // expansion.  Do not click its header and accidentally close that context.
  await expect(page.locator('.zone[data-tier="main"] .proj')).not.toHaveClass(/collapsed/);
  const layout = await page.locator('.zone[data-tier="main"] .rows').evaluate(rows => ({
    columns: getComputedStyle(rows).gridTemplateColumns.split(' ').length,
    // DD-060 may wrap a direct family in one semantic div. Count the actual
    // family rows, not only the pre-Work-Map direct-child DOM shape.
    distinctTops: new Set([...rows.querySelectorAll('.family-board-item')].map(e => Math.round(e.getBoundingClientRect().top))).size,
  }));
  expect(layout.columns).toBe(1);
  expect(layout.distinctTops).toBe(12);
  const first = page.locator('.zone[data-tier="main"] .family-board-item').first();
  await first.locator('.row').click();
  await expect(first.locator('.detail')).toBeVisible();
  const itemWidth=await first.evaluate(el => Math.round(el.getBoundingClientRect().width));
  expect(itemWidth).toBeGreaterThan(900);
  expect(itemWidth).toBeLessThan(1080);
});

test('sub-card Git badge distinguishes delivered refs from the recorded merge target', async ({ page }) => {
  await page.addInitScript(() => {
    const initiatives = [
      { id: 'root', name: '主卡', sessions: ['root-sid'], attention_phase: 'idle' },
      { id: 'pushed', name: '已推送子卡', parent_id: 'root', sessions: ['pushed-sid'],
        attention_phase: 'idle', merge_status: {
          dirty: false, ahead: 0, local_ahead: 1, target_ahead: 1,
          target_branch: 'feature/parent', target_exists: true,
          merged: false, pushed: true, delivered: true,
        } },
      { id: 'other-local', name: '进入其它分支', parent_id: 'root', sessions: ['other-sid'],
        attention_phase: 'idle', merge_status: {
          dirty: false, ahead: 0, local_ahead: 0, target_ahead: 1,
          target_branch: 'feature/parent', target_exists: true,
          merged: false, pushed: false, delivered: true,
        } },
      { id: 'merged', name: '已合回目标', parent_id: 'root', sessions: ['merged-sid'],
        attention_phase: 'idle', merge_status: {
          dirty: false, ahead: 0, local_ahead: 0, target_ahead: 0,
          target_branch: 'feature/parent', target_exists: true,
          merged: true, pushed: false, delivered: true,
        } },
    ];
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = url => String(url).includes('/api/data')
      ? ok({ mindmap: { workspaces: [{ name: 'git-status', initiatives }] }, archived: [], config: { lang: 'zh' } })
      : ok({ live: {}, terminals: [] });
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof DATA !== 'undefined' && DATA.rows?.length === 1);
  const rows = page.locator('.subrow');
  await expect(rows).toHaveCount(3);

  const pushed = rows.filter({ hasText: '已推送子卡' });
  await expect(pushed.locator('.mbadge')).toHaveText('↑已推送');
  await expect(pushed.locator('.sr-merge')).toHaveText('合并');

  const other = rows.filter({ hasText: '进入其它分支' });
  await expect(other.locator('.mbadge')).toHaveText('↗其它分支');
  await expect(other.locator('.sr-merge')).toHaveText('合并');

  const merged = rows.filter({ hasText: '已合回目标' });
  await expect(merged.locator('.mbadge')).toHaveText('✓已合并');
  await expect(merged.locator('.mbadge')).toHaveAttribute('title', /feature\/parent/);
  await expect(merged.locator('.sr-merge')).toHaveCount(0);
});
