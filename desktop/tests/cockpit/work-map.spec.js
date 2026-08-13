const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

const now = new Date().toISOString();
const initiatives = [
  { id: 'family-ux', name: '统一 Card 导航', work_state: 'active', agent_activity: 'idle',
    activity_reason: '主卡自身闲置', progress: '三个表面正在验证', current_session_id: 'sid-ux', sessions: ['sid-ux'], last_activity_at: now },
  { id: 'child-board', parent_id: 'family-ux', name: '主看板工作脉络', work_state: 'active', agent_activity: 'running',
    activity_reason: '正在比较宽屏扫描密度', current_session_id: 'sid-board', sessions: ['sid-board'], last_activity_at: now },
  { id: 'child-island', parent_id: 'family-ux', name: '灵动岛当前切片', work_state: 'active', agent_activity: 'needs_user',
    activity_reason: '等待确认 L2 密度', current_session_id: 'sid-island', sessions: ['sid-island'], last_activity_at: now },
  { id: 'family-life', name: 'DD-059 生命周期', work_state: 'active', agent_activity: 'done_unread',
    activity_reason: '边界回归已完成', current_session_id: 'sid-life', sessions: ['sid-life'], last_activity_at: now },
  { id: 'child-stop', parent_id: 'family-life', name: 'Stop 因果边界', work_state: 'active', agent_activity: 'needs_user',
    activity_reason: '缺失样本待确认', current_session_id: 'sid-stop', sessions: ['sid-stop'], last_activity_at: now },
  { id: 'family-reading', name: '阅读队列', work_state: 'active', agent_activity: 'needs_user',
    activity_reason: '选择三篇精读', current_session_id: 'sid-reading', sessions: ['sid-reading'], last_activity_at: now },
];

const snapshot = {
  run_id: 'work-map-browser-contract', state: 'current', memory_revision: 3,
  active_card_id: 'family-ux', focus_card_ids: ['family-ux', 'child-stop', 'family-reading'],
  projects: [{
    project_key: 'claude-stray', summary: '统一、可靠的注意力驾驶舱',
    goals: [{ goal_id: 'goal-cockpit', title: '统一注意力驾驶舱',
      outcome: '沿同一脉络理解全局并进入当前 Card',
      assessment: '结构已收束；当前验证看板、工作面与岛的渐进密度。',
      members: [{ family_id: 'family-ux', role: '重构三个表面的共同信息架构' }] },
    { goal_id: 'goal-lifecycle', title: '可靠的生命周期边界',
      outcome: '所有表面读取同一份 Card 事实',
      assessment: '控制面已完成，保留最后一项缺失样本确认。',
      members: [{ family_id: 'family-life', role: '守住 Card 身份与父子状态边界' }] }],
    independent_family_ids: ['family-reading'],
  }],
  family_assessments: [
    { family_id: 'family-ux', contribution: '统一交互', diagnosis: { kind: 'advancing', text: '正在真实前端验证三表面同构。' } },
    { family_id: 'family-life', contribution: '事实边界', diagnosis: { kind: 'wrapping_up', text: '核心回归已绿，等待最终查看。' } },
    { family_id: 'family-reading', contribution: '资料输入', diagnosis: { kind: 'awaiting_decision', text: '多次打开不代表价值下降；仍需选择精读材料。' } },
  ],
  relations: [{ from_family_id: 'family-life', to_family_id: 'family-ux', type: 'validates', text: '生命周期边界验证子卡状态不会覆盖父卡。' }],
  portfolio_suggestions: [],
};

test.beforeEach(async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.addInitScript(({ initiatives, snapshot }) => {
    localStorage.setItem('cockpit-view-mig', '1');
    localStorage.removeItem('cockpit-workmap-view-mig');
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    const tabs = [
      { sid: 'sid-ux', kind: 'card', card_id: 'family-ux', name: '统一 Card 导航', parent_card_id: '', parent_sid: '', origin_sid: 'sid-ux' },
      { sid: 'sid-stop', kind: 'card', card_id: 'child-stop', name: 'Stop 因果边界', parent_card_id: 'family-life', parent_sid: 'sid-life', origin_sid: 'sid-stop' },
      { sid: 'sid-reading', kind: 'card', card_id: 'family-reading', name: '阅读队列', parent_card_id: '', parent_sid: '', origin_sid: 'sid-reading' },
    ];
    window.fetch = url => {
      const value = String(url);
      if (value.includes('/api/data')) return ok({
        mindmap: { workspaces: [{ name: 'claude-stray', initiatives }] }, archived: [],
        config: { lang: 'zh', mock_scenario: true, work_map_snapshot: snapshot },
      });
      if (value.includes('/api/terminal-tabs')) return ok({ sids: tabs.map(t => t.sid), active: 'sid-ux', tabs });
      if (value.includes('/api/live')) return ok({ live: {} });
      if (value.includes('/api/terminals')) return ok({ terminals: [] });
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  }, { initiatives, snapshot });
  await page.goto(COCKPIT);
  await page.waitForSelector('.wm-overview');
});

test('Work Map is a single hierarchy of project, optional goal and Card family', async ({ page }) => {
  await expect(page.locator('#viewtog button[data-v="project"]')).toHaveText('工作脉络');
  await expect(page.locator('.atlas-grid')).toHaveCount(0);
  await expect(page.locator('.wm-project')).toHaveCount(1);
  await expect(page.locator('.wm-goal')).toHaveCount(2);
  await expect(page.locator('.wm-family')).toHaveCount(3);
  await expect(page.locator('.wm-independent-label')).toHaveText('独立任务 · 不强行套目标');
  await expect(page.locator('.wm-goal[data-goal-id="goal-cockpit"]')).toContainText('统一注意力驾驶舱');
  await expect(page.locator('.wm-goal[data-goal-id="goal-cockpit"]')).toContainText('结构已收束');
  await expect(page.locator('.wm-family[data-family-id="family-ux"]')).toContainText('重构三个表面的共同信息架构');
  await expect(page.locator('.wm-relation')).toContainText('子卡状态不会覆盖父卡');
  await expect(page.getByText(/重要度|now|later/)).toHaveCount(0);
  expect(await page.locator('.wm-project').evaluate(el => getComputedStyle(el).columnCount)).toBe('auto');

  // Goals explain the hierarchy but never hide navigation. Every family and
  // every child status is visible before opening any progress detail.
  await expect(page.locator('.wm-goal-body')).toHaveCount(2);
  for (const body of await page.locator('.wm-goal-body').all()) await expect(body).toBeVisible();
  await expect(page.locator('.wm-goal-chev')).toHaveCount(0);
  const ux = page.locator('.wm-family[data-family-id="family-ux"]');
  await expect(ux.locator('.wm-family-detail')).toBeHidden();
  await expect(ux.locator('.wm-child-chip')).toHaveCount(2);
  await expect(ux.locator('.wm-child-chip[data-card-id="child-board"]')).toContainText('AI 在跑');
  await expect(ux.locator('.wm-child-chip[data-card-id="child-island"]')).toContainText('等你');
  await expect(ux.locator('.wm-diag-pill')).toHaveText('推进');

  // Parent own activity stays idle even though a child is running.
  expect(await page.evaluate(() => ({ root: findRowForSid('sid-ux').band, child: findRowForSid('sid-board').band })))
    .toEqual({ root: 'idle', child: 'running' });
  await ux.locator('.wm-family-toggle').click();
  await expect(ux.locator('.wm-family-detail')).toBeVisible();
});

test('a collapsed family still opens any child in one click', async ({ page }) => {
  const family = page.locator('.wm-family[data-family-id="family-ux"]');
  await expect(family.locator('.wm-family-detail')).toBeHidden();
  await family.locator('.wm-child-chip[data-card-id="child-island"]').click();
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'sid-island');
});

test('work surface has one visible navigator and reaches another family child in one click', async ({ page }) => {
  await page.evaluate(async () => {
    await serverTerminalTabs();
    WORKBENCH.dispatch({ type: 'TABS_REPLACE', sids: ['sid-ux', 'sid-stop', 'sid-reading'], active: 'sid-ux' });
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    const modal = getTermModal(); _revealTerm(modal); setActiveTerm('sid-ux');
  });
  await expect(page.locator('.termtabs')).toBeHidden();
  await expect(page.locator('.ttab')).toHaveCount(3); // durable stream remains intact
  await expect(page.locator('.surface-card-title')).toBeVisible();
  await expect(page.locator('.termside .ws-kicker')).toHaveText('CURRENT WORKSET');
  await expect(page.locator('.termside .family-nav-group')).toHaveCount(3);
  await expect(page.locator('.termside .ws-nav-meta')).toContainText('3 / 5 张工作 Card');
  await expect(page.locator('.family-nav-group[data-family-id="family-life"] .family-nav-root')).toContainText('DD-059 生命周期');
  const target = page.locator('.family-nav-group[data-family-id="family-life"] .tside-item', { hasText: 'Stop 因果边界' });
  await expect(target).toBeVisible();
  await target.click({ force: true });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'sid-stop');
  expect(await page.evaluate(() => findRowForSid('sid-life').band)).toBe('done_unread');
});

test('single-column work map remains scannable at laptop and wide widths', async ({ page }) => {
  for (const width of [1280, 1440, 1728, 2560]) {
    await page.setViewportSize({ width, height: 900 });
    const geometry = await page.locator('.wm-project').evaluate(el => {
      const project = el.getBoundingClientRect(), goal = el.querySelector('.wm-goal').getBoundingClientRect();
      return { projectWidth: Math.round(project.width), goalWidth: Math.round(goal.width), display: getComputedStyle(el).display };
    });
    expect(geometry.goalWidth).toBeGreaterThan(geometry.projectWidth * .9);
    expect(geometry.display).not.toBe('grid');
  }
});
