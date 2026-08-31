const { test, expect } = require('@playwright/test');
const path = require('path');


const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');
test.use({ viewport: { width: 1720, height: 950 } });


test('Delivery Map keeps the center quiet and renders the finalized resource rail', async ({ page }) => {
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
      id, ref: id.split('::').pop(), repo, repo_full: `stray/${repo}`, title,
      summary: `${title}的交付说明。`, status, tone, gates: gate,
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
      diagnostics: { candidate_count: 21 }, kept_resource_ids: ['issue::184', 'doc::58'],
      resources: [
        { id: 'issue::184', type: 'ISSUE', title: '#184 · 资源工作台验收边界', pinned: true, url: 'https://work.test/issues/184', owner_card_ids: ['card-root'] },
        { id: 'doc::58', type: 'DOC', title: 'DD-058 · 交付依赖地图', pinned: true, url: 'https://code.test/docs/DD-058', owner_card_ids: ['card-root', 'card-child'] },
        { id: 'diff::provider', type: 'DIFF', title: 'Provider 读取路径', owner_card_ids: ['card-child'] },
        { id: 'report::visual', type: 'REPORT', title: '1280 / 1720 视觉验收', url: 'https://reports.test/visual', owner_card_ids: ['card-root'] },
      ],
      deliveries: [{
        id: 'delivery::workspace', title: '资源工作台', coverage: 'confirmed',
        summary: '跨仓库完成模型、Provider、桌面和验收。',
        attachments: [
          { resource_id: 'issue::184', scope: { kind: 'delivery' } },
          { resource_id: 'doc::58', scope: { kind: 'mrs', mr_ids: ['mr::193', 'mr::158', 'mr::197'] } },
        ],
        mrs: [
          mr('mr::193', 'resource-core', 'Snapshot 核心模型', '已合并', 'ok', gates('passed', 'approved', 'closed'), ['issue::184', 'doc::58'], [], 'card-root', true),
          mr('mr::158', 'resource-provider', '跨仓 Provider 适配', 'CI 失败', 'bad', gates('failed', 'pending', 'open'), ['diff::provider'], ['mr::193'], 'card-child', false, []),
          mr('mr::197', 'claude-stray', '依赖地图投影', '待评审', 'warn', gates('passed', 'pending', 'closed'), ['doc::58', 'report::visual'], ['mr::193'], 'card-root', false, []),
          mr('mr::42', 'stray-docs', '设计决策与链接模型', '可合并', 'ok', gates('passed', 'approved', 'closed'), ['doc::58'], ['mr::193'], 'card-root', false, []),
          mr('mr::88', 'stray-e2e', '跨仓端到端验收', '等待上游', 'warn', gates('running', 'pending', 'open'), ['report::visual'], ['mr::158', 'mr::197', 'mr::42']),
          mr('mr::112', 'claude-stray', '读取路径生产切换', '等待上游', 'warn', gates('passed', 'approved', 'closed'), [], ['mr::88']),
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
    const readerResources = [
      ...deliveryMap.deliveries[0].mrs.map(mr => ({
        id: mr.id, card_id: mr.owner_card_ids[0], type: 'url', kind: 'url',
        resource_type: 'mr', title: mr.title, url: `https://code.test/${mr.repo}/${mr.id}`,
      })),
      { id: 'issue::184', card_id: 'card-root', type: 'url', kind: 'url', resource_type: 'issue', title: '资源工作台验收边界', url: 'https://work.test/issues/184' },
      { id: 'doc::58', card_id: 'card-root', type: 'file', kind: 'markdown', title: 'DD-058 · 交付依赖地图' },
      { id: 'diff::provider', card_id: 'card-child', type: 'diff', kind: 'diff', title: 'Provider 读取路径' },
      { id: 'report::visual', card_id: 'card-root', type: 'url', kind: 'url', resource_type: 'report', title: '1280 / 1720 视觉验收', url: 'https://reports.test/visual' },
      // Reader facts may contain long-session history.  The right rail must use
      // only the Summary-selected Delivery projection, never this inventory.
      { id: 'doc::old', card_id: 'card-root', type: 'file', kind: 'markdown', title: '过期历史资料，不应展示' },
    ];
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
        const resourceId = new URL(value, 'http://stray.test').searchParams.get('resource');
        const resource = readerResources.find(row => row.id === resourceId);
        return ok({
          state: 'ready', kind: 'remote', resource_id: resourceId,
          reader_resource_id: resourceId,
          url: resource?.url || 'https://code.test/docs/DD-058',
        });
      }
      if (value.includes('/api/delivery-map')) return ok(deliveryMap);
      if (value.includes('/api/reader/resources')) return ok({ card_id: 'card-root', resources: readerResources, state: {} });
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
  await expect(page.locator('.termside .delivery-nav')).toHaveCount(0);
  const nav = page.locator('.termres .dm-rail-foot button', { hasText: '查看交付顺序' });
  await expect(nav).toBeVisible();
  await expect(page.locator('.termres .dm-resource-tab')).toHaveCount(4);
  await expect(page.locator('.termres .dm-resource-tab').nth(0)).toContainText('MR 5');
  await expect(page.locator('.termres .dm-resource-tab').nth(1)).toContainText('文档 1');
  await expect(page.locator('.termres .dm-resource-tab').nth(2)).toContainText('Issue 1');
  await expect(page.locator('.termres .dm-resource-tab').nth(3)).toContainText('工作项 1');
  await expect(page.locator('.termres [data-dm-panel="MR"] .dm-rail-mr')).toHaveCount(5);
  await expect(page.locator('.termres [data-dm-rail-mr="mr::158"]')).toHaveCount(0);
  await expect(page.locator('.termres')).not.toContainText('过期历史资料');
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
  await expect(page.locator('[data-dm-dependency]')).toHaveCount(0);
  await expect(page.locator('.delivery-map-pane')).not.toContainText('待确认');
  await expect(page.locator('.termres .dm-rail-mr')).toHaveCount(5);
  await expect(page.locator('.termres .dm-rail-wave,.termres .dm-rail-group')).toHaveCount(0);
  await expect(page.locator('.termres .dm-dependency-graph .edge')).toHaveCount(5);
  await expect(page.locator('.termres .dm-dependency-graph .node')).toHaveCount(5);
  await expect(page.locator('.termres .dm-signal-set')).toHaveCount(5);
  await expect(page.locator('.termres .dm-rail-mr').first()).toContainText('读取路径生产切换');
  await expect(page.locator('.termres .dm-rail-mr').last()).toContainText('Snapshot 核心模型');

  const projectionRail = page.locator('.termres .dm-rail-mr[data-dm-rail-mr="mr::197"]');
  await expect(projectionRail).toContainText('依赖地图投影');
  await expect(projectionRail.locator('.dm-rail-repo')).toContainText('claude-stray');
  await expect(projectionRail.locator('.dm-mr-status')).toHaveText('待评审');
  await expect(projectionRail.locator('.dm-signal')).toHaveCount(3);
  await projectionRail.locator('.dm-signal').first().hover();
  await expect(page.locator('.dm-hover-tip')).toHaveClass(/show/);
  await expect(page.locator('.dm-hover-tip')).toContainText('3 / 3 通过');
  await page.evaluate(() => { window.__OPENED = []; });
  await projectionRail.locator('.dm-signal').first().click();
  expect(await page.evaluate(() => window.__OPENED)).toEqual([]);
  await projectionRail.locator('.dm-rail-repo').hover();
  await expect(page.locator('.dm-hover-tip')).toContainText('stray/claude-stray');

  await projectionRail.locator('.dm-rail-title').hover();
  await expect(page.locator('.dm-mr-preview')).toHaveClass(/show/, { timeout: 1000 });
  await expect(page.locator('.dm-mr-preview')).toContainText('依赖地图投影');
  await expect(page.locator('.dm-mr-preview')).toContainText('Snapshot 核心模型');
  await expect(page.locator('.dm-mr-preview')).toContainText('跨仓端到端验收');
  await expect(projectionRail).toHaveClass(/relation-source/);
  await expect(page.locator('.termres .dm-dependency-graph .edge.active')).toHaveCount(2);

  const rowLefts = await page.locator('.termres .dm-rail-mr').evaluateAll(rows => rows.map(row => Math.round(row.getBoundingClientRect().left)));
  expect(new Set(rowLefts).size).toBe(1);
  await page.mouse.move(200, 120);
  const mergedRail = page.locator('.termres .dm-rail-mr[data-dm-rail-mr="mr::193"]');
  await expect.poll(() => mergedRail.evaluate(row => Number(getComputedStyle(row).opacity))).toBeLessThanOrEqual(0.5);

  await page.locator('.termres .dm-resource-tab[data-dm-tab="DOC"]').click();
  await expect(page.locator('.termres [data-dm-panel="DOC"]')).toBeVisible();
  await expect(page.locator('.termres [data-dm-panel="DOC"] .dm-flat-row')).toHaveCount(1);
  await page.locator('.termres .dm-resource-tab[data-dm-tab="ISSUE"]').click();
  await expect(page.locator('.termres [data-dm-panel="ISSUE"] .dm-flat-row')).toHaveCount(1);
  await page.locator('.termres .dm-resource-tab[data-dm-tab="WORK"]').click();
  await expect(page.locator('.termres [data-dm-panel="WORK"] .dm-flat-row')).toHaveCount(1);
  await expect(page.locator('.termres [data-dm-panel="WORK"]')).not.toContainText('Provider 读取路径');
  await page.evaluate(() => StrayDeliveryMap.renderInspector());
  await expect(page.locator('.termres .dm-resource-tab[data-dm-tab="WORK"]')).toHaveClass(/on/);
  await expect(page.locator('.termres [data-dm-panel="WORK"]')).toBeVisible();
  await page.locator('.termres .dm-resource-tab[data-dm-tab="MR"]').click();

  await page.evaluate(() => { window.__OPENED = []; });
  await projectionRail.locator('.dm-rail-main').click();
  await expect(page.locator('.readerpane')).toBeHidden();
  expect(await page.evaluate(() => WORKBENCH.readerSnapshot('card-root').active)).toBeNull();
  expect(await page.evaluate(() => window.__OPENED)).toEqual([
    'https://code.test/claude-stray/mr::197',
  ]);
  await expect(page.locator('.delivery-map-pane')).toBeVisible();

  await page.locator('.delivery-map-pane [data-dm-select-mr="mr::158"]').click();
  await page.locator('.delivery-map-pane [data-dm-resource-menu="diff::provider"]').click();
  await expect(page.locator('.dm-resource-menu')).toContainText('打开 / 预览');
  await expect(page.locator('.dm-resource-menu')).toContainText('保留在右翼');
  await expect(page.locator('.dm-resource-menu')).toContainText('移出当前交付');
  await page.keyboard.press('Escape');
  await page.evaluate(() => { window.__OPENED = []; });
  await page.locator('.delivery-map-pane [data-dm-open-resource="doc::58"]').first().click();
  await expect(page.locator('.readerpane')).toBeVisible();
  await expect.poll(() => page.evaluate(() => WORKBENCH.readerSnapshot('card-root').active)).toBe('doc::58');
  await expect(page.locator('.readerframe[data-rid="doc::58"]')).toHaveAttribute('src', 'https://code.test/docs/DD-058');
  expect(await page.evaluate(() => window.__OPENED)).toEqual([]);
  await nav.click();
  await expect(page.locator('.delivery-map-pane')).toBeVisible();

  await page.locator('.termside .tside-item', { hasText: 'Provider 适配' }).click();
  await expect(page.locator('.tside-item.delivery-owner-on')).toContainText('Provider 适配');
  await expect(page.locator('.dm-order-mr.selected')).toContainText('跨仓 Provider 适配');
  await expect(page.locator('.termres .dm-resource-tab[data-dm-tab="MR"]')).toContainText('MR 1');
  await expect(page.locator('.termres [data-dm-panel="MR"] .dm-rail-mr')).toHaveCount(1);
  await expect(page.locator('.termres [data-dm-panel="MR"] .dm-rail-mr')).toContainText('跨仓 Provider 适配');
  await expect(page.locator('.delivery-map-pane')).not.toContainText('!158');
  await expect(page.locator('.termres')).not.toContainText('!158');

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

  await page.evaluate(() => hideReader());
  await page.locator('.termside .tside-h').click();
  await expect(page.locator('.delivery-map-pane')).toBeHidden();
  await expect(page.locator('.termstack')).toBeVisible();
  await expect(page.locator('iframe[data-sid="sid-root"]')).toHaveCount(1);
  expect(pageErrors).toEqual([]);
});
