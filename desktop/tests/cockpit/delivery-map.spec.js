const { test, expect } = require('@playwright/test');
const path = require('path');


const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');
test.use({ viewport: { width: 1720, height: 950 } });


test('Delivery Map renders readable merge order with progressive MR attachments', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(String(error)));
  await page.addInitScript(() => {
    const ok = (body, status = 200) => Promise.resolve({
      ok: status >= 200 && status < 300, status,
      json: () => Promise.resolve(body),
    });
    const gates = (ci, review, comments) => ({
      ci: { state: ci, summary: ci === 'failed' ? '2 / 3 通过' : ci === 'running' ? '2 / 3 运行中' : '3 / 3 通过' },
      review: { state: review, summary: review === 'approved' ? '已批准' : '1 位评审待处理' },
      comments: { state: comments, summary: comments === 'closed' ? '已闭环' : '4 / 5 已处理' },
    });
    const mr = (id, repo, title, status, tone, gate, resources, prerequisites = [], owner = 'card-root', merged = false, waitingFor = prerequisites) => ({
      id, ref: id.split('::').pop(), repo, title, status, tone, gates: gate,
      resource_ids: resources, prerequisites, waiting_for: waitingFor,
      owner_card_ids: [owner], merged,
      mergeable_now: !prerequisites.length && tone !== 'bad',
    });
    const root = {
      id: 'card-root', name: 'stray 长期主卡', agent: 'codex', status: 'active',
      sessions: ['sid-root'], session: 'sid-root', progress: '实现交付依赖地图。',
      artifacts: [], last_activity_at: new Date().toISOString(),
    };
    const child = {
      id: 'card-child', name: 'Provider 适配', agent: 'codex', status: 'active',
      sessions: ['sid-child'], session: 'sid-child', parent_session_id: 'sid-root',
      progress: '接入跨仓状态。', artifacts: [], last_activity_at: new Date().toISOString(),
    };
    const deliveryMap = {
      root_card_id: 'card-root', map_state: 'ready', candidate_revision: '7f4ad278',
      summary: '核心模型先合入；Provider、桌面和文档随后并行，E2E 最后收口。',
      diagnostics: { candidate_count: 21 }, kept_resource_ids: ['issue::184', 'doc::57'],
      resources: [
        { id: 'issue::184', type: 'ISSUE', title: '#184 · 资源工作台验收边界', pinned: true },
        { id: 'doc::57', type: 'DOC', title: 'DD-057 · 交付依赖地图', pinned: true },
        { id: 'diff::provider', type: 'DIFF', title: 'Provider 读取路径' },
        { id: 'report::visual', type: 'REPORT', title: '1280 / 1720 视觉验收' },
      ],
      deliveries: [{
        id: 'delivery::workspace', title: '资源工作台', coverage: 'confirmed',
        summary: '跨仓库完成模型、Provider、桌面和验收。',
        attachments: [
          { resource_id: 'issue::184', scope: { kind: 'delivery' } },
          { resource_id: 'doc::57', scope: { kind: 'mrs', mr_ids: ['mr::193', 'mr::158', 'mr::197'] } },
        ],
        mrs: [
          mr('mr::193', 'core', 'core · Snapshot 核心模型', '已合并', 'ok', gates('passed', 'approved', 'closed'), ['issue::184', 'doc::57'], [], 'card-root', true),
          mr('mr::158', 'provider', 'provider · 跨仓 Provider 适配', 'CI 失败', 'bad', gates('failed', 'pending', 'open'), ['diff::provider'], ['mr::193'], 'card-child', false, []),
          mr('mr::197', 'desktop', 'desktop · 依赖地图投影', '待评审', 'warn', gates('passed', 'pending', 'closed'), ['doc::57', 'report::visual'], ['mr::193'], 'card-root', false, []),
          mr('mr::42', 'docs', 'docs · 设计决策与链接模型', '可合并', 'ok', gates('passed', 'approved', 'closed'), ['doc::57'], ['mr::193'], 'card-root', false, []),
          mr('mr::88', 'e2e', 'e2e · 跨仓端到端验收', '等待上游', 'warn', gates('running', 'pending', 'open'), ['report::visual'], ['mr::158', 'mr::197', 'mr::42']),
          mr('mr::112', 'release', 'release · 读取路径生产切换', '等待上游', 'warn', gates('passed', 'approved', 'closed'), [], ['mr::88']),
        ],
        edges: [
          { prerequisite: 'mr::193', dependent: 'mr::158', state: 'confirmed' },
          { prerequisite: 'mr::193', dependent: 'mr::197', state: 'confirmed' },
          { prerequisite: 'mr::193', dependent: 'mr::42', state: 'confirmed' },
          { prerequisite: 'mr::158', dependent: 'mr::88', state: 'confirmed' },
          { prerequisite: 'mr::197', dependent: 'mr::88', state: 'confirmed' },
          { prerequisite: 'mr::42', dependent: 'mr::88', state: 'confirmed' },
          { prerequisite: 'mr::88', dependent: 'mr::112', state: 'confirmed' },
        ],
        waves: [['mr::193'], ['mr::158', 'mr::197', 'mr::42'], ['mr::88'], ['mr::112']],
      }],
      unplaced_mrs: [],
    };
    window.__OPENED = [];
    window.open = url => { window.__OPENED.push(url); return null; };
    window.fetch = (url) => {
      const value = String(url);
      if (value.includes('/api/data')) return ok({
        mindmap: { workspaces: [{ name: 'ws', initiatives: [root, child] }] },
        archived: [], config: { lang: 'zh' },
      });
      if (value.includes('/api/live')) return ok({ live: {} });
      if (value.includes('/api/delivery-map/open-target')) {
        return ok({ state: 'ready', kind: 'canonical', url: 'https://code.test/docs/DD-057' });
      }
      if (value.includes('/api/delivery-map')) return ok(deliveryMap);
      if (value.includes('/api/reader/resources')) return ok({ card_id: 'card-root', resources: [], state: {} });
      if (value.includes('/api/terminals')) return ok({ terminals: [{ sid: 'sid-root', url: 'about:blank' }] });
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof window.setActiveTerm === 'function' && window.StrayDeliveryMap);
  await page.evaluate(async () => {
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    await loadData();
    const modal = getTermModal();
    const frame = addTerm('sid-root', 'about:blank', true);
    frame.dataset.ready = '1';
    _revealTerm(modal);
    setActiveTerm('sid-root');
  });

  expect(await page.evaluate(() => typeof window.StrayTaskMap)).toBe('undefined');
  const nav = page.locator('.delivery-nav');
  await expect(nav).toContainText('交付资源');
  await expect(page.locator('.termres .dm-compact-head')).toContainText('3 并行 · 2 等待');
  await nav.click();

  await expect(page.locator('.delivery-map-pane')).toBeVisible();
  await expect(page.locator('.termstack')).toBeHidden();
  await expect(page.locator('.dm-head h1')).toHaveText('交付顺序');
  await expect(page.locator('.dm-delivery')).toHaveCount(1);
  await expect(page.locator('.dm-order-step')).toHaveCount(4);
  await expect(page.locator('.dm-order-step').nth(1).locator('.dm-order-mr')).toHaveCount(3);
  await expect(page.locator('.dm-order-step').nth(1)).toContainText('现在可并行');
  await expect(page.locator('.dm-shared-resource')).toHaveCount(2);
  await expect(page.locator('.dm-connectors')).toHaveCount(0);
  await expect(page.locator('.dm-node, .dm-wave-btn, .dm-inspector')).toHaveCount(0);
  await expect(page.locator('.termres .dm-rail-mr')).toHaveCount(6);
  await expect(page.locator('.termres .dm-rail-wave')).toHaveCount(3);
  await expect(page.locator('.termres .dm-rail-wave').nth(1)).toContainText('现在可并行');
  await expect(page.locator('.termres .dm-rail-wave').nth(2)).toContainText('等待依赖');
  await expect(page.locator('.termres .dm-rail-wave').nth(2).locator('.dm-rail-mr')).toHaveCount(2);
  await expect(page.locator('.termres .dm-rail-mr .dm-type.MR')).toHaveCount(0);
  await expect(page.locator('.termres .dm-signal-set')).toHaveCount(0);

  const providerRail = page.locator('.termres .dm-rail-mr[data-dm-rail-mr="mr::158"]');
  await expect(providerRail).toContainText('跨仓 Provider 适配');
  await expect(providerRail.locator('.dm-rail-repo')).toHaveText('provider');
  await expect(providerRail.locator('.dm-rail-state')).toHaveText('CI 失败');
  await providerRail.locator('.dm-rail-toggle').click();
  await expect(providerRail).toHaveClass(/expanded/);
  await expect(providerRail.locator('.dm-rail-details')).toContainText('2 / 3 通过');
  await expect(providerRail.locator('.dm-rail-details')).toContainText('4 / 5 已处理');
  await expect(providerRail.locator('.dm-rail-details')).toContainText('Provider 读取路径');
  const desktopRail = page.locator('.termres .dm-rail-mr[data-dm-rail-mr="mr::197"]');
  await desktopRail.locator('.dm-rail-toggle').click();
  await expect(desktopRail).toHaveClass(/expanded/);
  await expect(providerRail).not.toHaveClass(/expanded/);
  await providerRail.locator('.dm-rail-toggle').click();
  await expect(page.locator('.termres .dm-rail-mr[data-dm-rail-mr="mr::88"]')).toContainText('等待「跨仓 Provider 适配」等 3 项');

  await page.locator('[data-dm-resource-menu="diff::provider"]').click();
  await expect(page.locator('.dm-resource-menu')).toContainText('打开 / 预览');
  await expect(page.locator('.dm-resource-menu')).toContainText('保留在右翼');
  await expect(page.locator('.dm-resource-menu')).toContainText('移出当前交付');
  await page.keyboard.press('Escape');
  await page.locator('[data-dm-open-resource="doc::57"]').first().click();
  await expect.poll(() => page.evaluate(() => window.__OPENED)).toContain('https://code.test/docs/DD-057');

  await page.locator('.termside .tside-item', { hasText: 'Provider 适配' }).click();
  await expect(page.locator('.tside-item.delivery-owner-on')).toContainText('Provider 适配');
  await expect(page.locator('.dm-order-mr.selected')).toContainText('跨仓 Provider 适配');
  await expect(page.locator('.delivery-map-pane')).not.toContainText('!158');
  await expect(page.locator('.termres')).not.toContainText('!158');
  await expect(page.locator('.delivery-map-pane')).not.toContainText('provider ·');
  await expect(page.locator('.termres')).not.toContainText('provider ·');

  const layoutAt = width => page.evaluate(nextWidth => {
    document.documentElement.style.width = `${nextWidth}px`;
    const rail = document.querySelector('.termres').getBoundingClientRect();
    const pane = document.querySelector('.delivery-map-pane');
    const node = document.querySelector('.dm-order-title');
    const railTitle = document.querySelector('.dm-rail-main b');
    return {
      viewport: innerWidth, rail: Math.round(rail.width),
      overflow: Math.max(0, pane.scrollWidth - pane.clientWidth),
      nodeFont: parseFloat(getComputedStyle(node).fontSize),
      railFont: parseFloat(getComputedStyle(railTitle).fontSize),
    };
  }, width);
  for (const width of [1720, 1280]) {
    await page.setViewportSize({ width, height: 900 });
    const layout = await layoutAt(width);
    expect(layout.rail).toBeGreaterThanOrEqual(295);
    expect(layout.rail).toBeLessThanOrEqual(306);
    expect(layout.overflow).toBeLessThanOrEqual(1);
    expect(layout.nodeFont).toBeGreaterThanOrEqual(14);
    expect(layout.railFont).toBeGreaterThanOrEqual(12);
  }

  await page.locator('.termside .tside-h').click();
  await expect(page.locator('.delivery-map-pane')).toBeHidden();
  await expect(page.locator('.termstack')).toBeVisible();
  await expect(page.locator('iframe[data-sid="sid-root"]')).toHaveCount(1);
  expect(pageErrors).toEqual([]);
});
