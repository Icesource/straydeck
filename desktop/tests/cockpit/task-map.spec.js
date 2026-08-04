const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');
test.use({ viewport: { width: 1920, height: 1080 } });

test('Task Map is a real workbench mode with distinct navigation, typed groups and open inspector', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(String(error)));
  await page.addInitScript(() => {
    const ok = body => Promise.resolve({
      ok: true, status: 200, json: () => Promise.resolve(body),
    });
    const root = {
      id: 'card-root', name: 'HSF 研发推进', agent: 'codex', status: 'active',
      sessions: ['sid-root'], session: 'sid-root', progress: '正在推进 Mixed-SAR。',
      next_step: '修复 Mini Mock CI。', artifacts: [],
      last_activity_at: new Date().toISOString(),
    };
    const child = {
      id: 'card-child', name: 'HSF Ops Mini Mock', agent: 'codex', status: 'active',
      sessions: ['sid-child'], session: 'sid-child', parent_session_id: 'sid-root',
      progress: 'MR 已创建。', artifacts: [], last_activity_at: new Date().toISOString(),
    };
    const resources = [{
      id: 'mr-mock', card_id: 'card-child', type: 'url', resource_type: 'mr',
      map_type: 'MR', map_kind: 'mr', ref_id: '193', display_id: 'MR !193',
      display_title: 'hsfops-mini · Mini Mock 参数透传', repo: 'hsfops-mini',
      url: 'https://code.example/hsfops-mini/merge_requests/193',
      status: 'CI failed', status_bucket: 'bad', role: 'implementation',
      phase: 'implementation',
      reason: '子卡的实际 MR，会阻塞跨版本 E2E。', evidence_strength: 'hard',
      disposition: 'current_delivery', workstream_id: 'mock', order_hint: 1,
      depends_on: [], owners: [{ id: 'card-child', name: 'HSF Ops Mini Mock', is_root: false, session_id: 'sid-child' }],
      merge_gate: { comments: 'unknown', blocking_ci: 'failed', review_evidence: 'present', ready: false },
    }, {
      id: 'issue', card_id: 'card-root', type: 'url', resource_type: 'issue',
      map_type: 'ISSUE', map_kind: 'issue', ref_id: '18396', display_id: 'ISSUE #18396',
      display_title: '序列化参数语义与兼容边界',
      url: 'https://work.example/issue/18396', status: 'open', status_bucket: 'pending',
      role: 'requirement', reason: '定义参数语义和验收边界。',
      phase: 'requirement',
      evidence_strength: 'medium', disposition: 'current_delivery', workstream_id: 'mock',
      depends_on: [], owners: [{ id: 'card-root', name: 'HSF 研发推进', is_root: true, session_id: 'sid-root' }],
    }, {
      id: 'doc', card_id: 'card-root', type: 'file', kind: 'markdown',
      map_type: 'DOC', map_kind: 'doc', display_title: 'Mixed-SAR 双向兼容设计',
      status: '会话相关', status_bucket: 'unknown', role: 'design_basis',
      phase: 'documentation',
      reason: '实现和评审共同引用的设计依据。', evidence_strength: 'medium',
      disposition: 'current_delivery', workstream_id: 'mock', depends_on: [],
      owners: [{ id: 'card-root', name: 'HSF 研发推进', is_root: true, session_id: 'sid-root' }],
    }];
    const map = {
      schema_version: 1, map_state: 'ready', root_card: { id: 'card-root', name: 'HSF 研发推进', is_root: true, session_id: 'sid-root' },
      cards: [
        { id: 'card-root', name: 'HSF 研发推进', is_root: true, session_id: 'sid-root', resource_count: 2 },
        { id: 'card-child', name: 'HSF Ops Mini Mock', is_root: false, session_id: 'sid-child', resource_count: 1 },
      ],
      title: 'Mixed-SAR 双向兼容', summary: '跨多个仓库完成运行时和 Mini Mock 适配。',
      focus: '先修复 Mini Mock 卡点 CI。', generated_at: '2026-07-31T10:00:00Z',
      resources,
      relations: [{
        from: 'doc', to: 'issue', type: 'documents',
        reason: '设计文档说明需求边界。', confidence: 'high',
      }, {
        from: 'mr-mock', to: 'issue', type: 'implements',
        reason: 'MR 落实需求定义。', confidence: 'high',
      }, {
        from: 'mr-mock', to: 'doc', type: 'depends_on',
        reason: '实现评审依赖设计边界。', confidence: 'medium',
      }],
      groups: [
        { type: 'MR', count: 1, summary: '跨仓库代码交付', stats: { bad: 1 }, resource_ids: ['mr-mock'] },
        { type: 'ISSUE', count: 1, summary: '需求和验收边界', stats: { pending: 1 }, resource_ids: ['issue'] },
        { type: 'DOC', count: 1, summary: '设计与评审依据', stats: { unknown: 1 }, resource_ids: ['doc'] },
      ],
      attention_resource_ids: ['mr-mock'],
      stages: [
        { name: '需求', resource_types: ['ISSUE'], count: 1, status: '1 项推进中', tone: 'pending' },
        { name: '实现', resource_types: ['MR'], count: 1, status: '1 项需要处理', tone: 'bad' },
        { name: '验证', resource_types: ['REPORT'], count: 0, status: '暂无资源', tone: 'muted' },
        { name: '文档', resource_types: ['DOC'], count: 1, status: '1 项推进中', tone: 'pending' },
        { name: '发布', resource_types: ['CR', 'DEPLOY'], count: 0, status: '暂无资源', tone: 'muted' },
      ],
      merge_plan: { levels: [{ label: '1', resource_ids: ['mr-mock'], confirmed: false }], independent_resource_ids: [], completed_resource_ids: [], basis: 'ai-proposed' },
      research_groups: [], diagnostics: { candidate_count: 12, current_count: 3, process_count: 0, research_count: 0, excluded_count: 9 },
    };
    window.__COPIED = '';
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: text => { window.__COPIED = text; return Promise.resolve(); } },
    });
    window.fetch = (url) => {
      const value = String(url);
      if (value.includes('/api/data')) return ok({
        mindmap: { workspaces: [{ name: 'ws', initiatives: [root, child] }] },
        archived: [], config: { lang: 'zh' },
      });
      if (value.includes('/api/live')) return ok({ live: {} });
      if (value.includes('/api/task-map')) return ok(map);
      if (value.includes('/api/reader/resources')) return ok({ card_id: 'card-root', resources: [], state: {} });
      if (value.includes('/api/terminals')) return ok({ terminals: [{ sid: 'sid-root', url: 'about:blank' }] });
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof window.setActiveTerm === 'function' && window.StrayTaskMap);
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

  const nav = page.locator('.tm-nav');
  await expect(nav).toContainText('资源总览');
  await expect(nav).not.toHaveClass(/tside-item/);
  await expect(nav.locator('svg rect')).toHaveCount(4);
  await page.waitForFunction(() => document.querySelector('.termbox').getAnimations()
    .every(animation => animation.playState === 'finished'));
  const shellGeometry = () => page.evaluate(() => {
    const rect = selector => {
      const box = document.querySelector(selector).getBoundingClientRect();
      return ['left', 'top', 'width', 'height'].map(key => Math.round(box[key]));
    };
    return { left: rect('.termside'), center: rect('.termbox'), right: rect('.termres') };
  });
  const terminalGeometry = await shellGeometry();
  await nav.click();

  await expect(page.locator('.task-map-pane')).toBeVisible();
  await expect(page.locator('.termstack')).toBeHidden();
  await expect(page.locator('.termidentity')).toBeHidden();
  await expect(page.locator('.task-map-pane h1')).toHaveText('资源总览');
  await expect(page.locator('.tm-scope')).toContainText('HSF 研发推进');
  await expect(page.locator('.tm-brand')).toHaveCount(0);
  await expect(page.locator('.tm-group')).toHaveCount(3);
  await expect(page.locator('.tm-group.mr')).toContainText('MR');
  await expect(page.locator('.tm-group.issue')).toContainText('ISSUE');
  await expect(page.locator('.tm-group.doc')).toContainText('DOC');
  await expect(page.locator('.tm-inspector')).toBeVisible();
  await expect(page.locator('.tm-inspector-head')).toContainText('MR 详情');
  await expect(page.locator('.tm-inspector')).toContainText('hsfops-mini · Mini Mock 参数透传');
  await expect(page.locator('.tm-inspector')).toContainText('卡点 CI 失败');
  await expect(page.locator('.tm-inspector')).toContainText('评论 待检查');
  await expect(page.locator('.tm-inspector')).toContainText('为什么需要关注');
  await expect(page.locator('.tm-inspector')).toContainText('合并前检查');
  await expect(page.locator('.tm-inspector')).toContainText('由谁推进');
  await expect(page.locator('.tm-inspector')).toContainText('其他资源');
  await expect(page.locator('.tm-inspector')).not.toContainText('强证据');
  await expect(page.locator('.tm-inspector')).toContainText('依赖关系');
  await expect(page.locator('.tm-inspector')).toContainText('实现 序列化参数语义与兼容边界');
  await expect(page.locator('[data-tm-enter-card]')).toHaveText('进入负责子卡');
  await expect(page.locator('[data-tm-enter-card]')).toBeEnabled();

  await expect(page.locator('.tm-group.mr')).toHaveAttribute('open', '');
  await expect(page.locator('.tm-group.mr .tm-overview-mr-row')).toContainText('MR !193');
  await expect(page.locator('.tm-group.mr .tm-overview-mr-row')).toContainText('卡点 CI 失败');
  await expect(page.locator('.tm-group.mr .tm-gate.gate-comments.pending')).toContainText('评论 待检查');
  await expect(page.locator('.tm-group.mr .tm-gate.gate-ci.bad')).toContainText('卡点 CI 失败');
  await expect(page.locator('.tm-group.mr .tm-gate.gate-review.ok')).toContainText('评审 已有意见');
  await expect(page.locator('.tm-group.mr [data-tm-copy]')).toBeVisible();
  await expect(page.locator('.tm-wing-group.mr')).toBeVisible();
  await expect(page.locator('.termside .tm-side-foot')).toContainText('点击子卡');
  await expect(page.locator('.tm-state')).toHaveCount(0);
  await expect(page.locator('.tm-inspect-id')).not.toContainText('https://');
  await expect.poll(shellGeometry).toEqual(terminalGeometry);
  await expect.poll(() => page.evaluate(() => {
    const box = document.querySelector('.termbox').getBoundingClientRect();
    const rail = document.querySelector('.termres').getBoundingClientRect();
    const side = document.querySelector('.termside').getBoundingClientRect();
    return Math.max(
      Math.abs(box.top - rail.top),
      Math.abs(box.height - rail.height),
      Math.abs(box.top - side.top),
      Math.abs(box.height - side.height),
    );
  })).toBeLessThanOrEqual(1);
  const typography = await page.evaluate(() => ({
    heroSize: getComputedStyle(document.querySelector('.tm-hero h1')).fontSize,
    navWeight: getComputedStyle(document.querySelector('.tm-nav-copy b')).fontWeight,
    resourceTitleSize: getComputedStyle(document.querySelector('.tm-overview-copy > b')).fontSize,
    inspectorSize: getComputedStyle(document.querySelector('.tm-inspect h3')).fontSize,
  }));
  expect(typography).toEqual({ heroSize: '30px', navWeight: '600', resourceTitleSize: '12.5px', inspectorSize: '18px' });
  if (process.env.STRAY_CAPTURE) {
    await page.screenshot({ path: '/tmp/stray-task-map-real-cockpit.png' });
  }
  await page.locator('[data-tm-mode="flow"]').click();
  await expect(page.locator('.tm-flow-stage')).toHaveCount(3);
  await expect(page.locator('.tm-flow-stage').nth(0)).toContainText('需求');
  await expect(page.locator('.tm-flow-stage').nth(1)).toContainText('设计 / 文档');
  await expect(page.locator('.tm-flow-stage').nth(2)).toContainText('实现');
  await expect(page.locator('.tm-flow-node.mr')).toContainText('实现 序列化参数语义与兼容边界');
  await expect(page.locator('.tm-flow-node.doc')).toContainText('说明 序列化参数语义与兼容边界');
  if (process.env.STRAY_CAPTURE) {
    await page.screenshot({ path: '/tmp/stray-task-map-flow.png' });
  }
  await page.locator('[data-tm-mode="mr"]').click();
  await expect(page.locator('.tm-merge-level')).toContainText('Mini Mock 参数透传');
  await page.locator('[data-tm-copy]').click();
  await expect.poll(() => page.evaluate(() => window.__COPIED)).toContain('https://code.example/hsfops-mini/merge_requests/193');
  expect(await page.evaluate(() => window.__COPIED)).toContain('卡点 CI 失败');

  await page.locator('.termside .tside-item', { hasText: 'HSF Ops Mini Mock' }).click();
  await expect(page.locator('.tm-owner-note')).toContainText('HSF Ops Mini Mock');
  await expect(page.locator('.tside-item.tm-owner-on')).toContainText('HSF Ops Mini Mock');

  // The main-card title remains a Card/terminal entry. Returning there must
  // leave the Task Map without closing or recreating the terminal.
  await page.locator('.termside .tside-h').click();
  await expect(page.locator('.task-map-pane')).toBeHidden();
  await expect(page.locator('.termstack')).toBeVisible();
  await expect(page.locator('iframe[data-sid="sid-root"]')).toHaveCount(1);
  await expect(page.locator('.termres .tm-compact-flow')).toBeVisible();
  await expect(page.locator('.termres .tm-compact-stage')).toHaveCount(3);
  await expect(page.locator('.termres .tm-compact-node.mr')).toContainText('实现 序列化参数语义与兼容边界');
  if (process.env.STRAY_CAPTURE) {
    await page.screenshot({ path: '/tmp/stray-task-map-compact-rail.png' });
  }
  await expect.poll(shellGeometry).toEqual(terminalGeometry);
  expect(pageErrors).toEqual([]);
});
