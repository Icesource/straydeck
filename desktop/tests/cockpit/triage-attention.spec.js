const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

const initiatives = [
  { id: 'focus-blocked', name: '真机阻塞卡', work_state: 'active', agent_activity: 'needs_user',
    activity_reason: '缺少真机环境', current_session_id: 'sid-blocked', sessions: ['sid-blocked'], attention_phase: 'needs_user' },
  { id: 'review', name: '完成结果卡', work_state: 'active', agent_activity: 'done_unread',
    current_session_id: 'sid-review', sessions: ['sid-review'], attention_phase: 'done_unread' },
  { id: 'root', name: '灵动岛主卡', work_state: 'active', agent_activity: 'running',
    current_session_id: 'sid-root', sessions: ['sid-root'], attention_phase: 'running' },
  { id: 'child', parent_id: 'root', name: 'L2 方向选择', work_state: 'active', agent_activity: 'needs_user',
    current_session_id: 'sid-child', sessions: ['sid-child'], attention_phase: 'needs_user' },
  { id: 'running', name: '后台性能验证', work_state: 'active', agent_activity: 'running',
    current_session_id: 'sid-running', sessions: ['sid-running'], attention_phase: 'running' },
  { id: 'reading', name: '阅读队列', work_state: 'active', agent_activity: 'needs_user',
    current_session_id: 'sid-reading', sessions: ['sid-reading'], attention_phase: 'needs_user' },
];

const snapshot = {
  run_id: 'triage-browser-contract', state: 'current',
  global_summary: '先处理真实阻塞，再查看完成结果；后台运行项不打断。',
  active_card_id: 'focus-blocked',
  focus_card_ids: ['focus-blocked', 'review', 'child', 'running', 'reading'],
  items: [
    { card_id: 'focus-blocked', lane: 'now', rank: 0, rationale: '4 次查看未推进，但真机环境仍是有效阻塞' },
    { card_id: 'review', lane: 'now', rank: 1, rationale: '结果已完成，查看后可释放工作' },
    { card_id: 'child', lane: 'now', rank: 2, rationale: '这项决策阻塞后续实现' },
    { card_id: 'running', lane: 'keep', rank: 0, rationale: 'AI 正在运行，不打断用户' },
    { card_id: 'root', lane: 'keep', rank: 1, rationale: '主卡 own running 保持不变' },
    { card_id: 'reading', lane: 'later', rank: 0, rationale: '打开 5 次未推进且没有 deadline 或依赖', focus_suggestion: 'remove' },
  ],
};

test('DD-060 is an invisible lens over lifecycle bands and the five-Card focus set', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.addInitScript(({ initiatives, snapshot }) => {
    localStorage.setItem('cockpit-view-mig', '1');
    localStorage.setItem('cockpit-view', 'attention');
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    const tabs = snapshot.focus_card_ids.map(cardId => {
      const card = initiatives.find(item => item.id === cardId);
      return { sid: card.current_session_id, kind: 'card', card_id: card.id, name: card.name,
        parent_card_id: card.parent_id || '', parent_sid: card.parent_id === 'root' ? 'sid-root' : '', origin_sid: card.current_session_id };
    });
    window.fetch = url => {
      const value = String(url);
      if (value.includes('/api/data')) return ok({
        mindmap: { workspaces: [{ name: 'stray', initiatives }] }, archived: [],
        config: { lang: 'zh', mock_scenario: true, triage_snapshot: snapshot },
      });
      if (value.includes('/api/terminal-tabs')) return ok({
        sids: tabs.map(tab => tab.sid), active: 'sid-blocked', tabs,
      });
      if (value.includes('/api/live')) return ok({ live: {} });
      if (value.includes('/api/terminals')) return ok({ terminals: [] });
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  }, { initiatives, snapshot });

  await page.goto(COCKPIT);
  await page.waitForSelector('.band[data-band="needs_you"]');
  await expect(page.locator('.triage-shell')).toHaveCount(0);
  await expect(page.getByText('AI 判断')).toHaveCount(0);
  await expect(page.getByText('聚焦台')).toHaveCount(0);
  const visibleNeeds = page.locator('.band[data-band="needs_you"] > .rows > .family-board-item');
  await expect(visibleNeeds).toHaveCount(1);
  await expect(visibleNeeds.nth(0)).toContainText('真机阻塞卡');
  await expect(page.locator('.band[data-band="needs_you"] .attention-tail-toggle')).toHaveText('另外 1 张');
  await expect(page.locator('.band[data-band="needs_you"] .attention-tail-rows')).toBeHidden();
  await page.locator('.band[data-band="needs_you"] .attention-tail-toggle').click();
  await expect(page.locator('.band[data-band="needs_you"] .attention-tail-rows')).toContainText('阅读队列');
  expect(await page.evaluate(() => findRowForSid('sid-root').children.map(card => card.name))).toContain('L2 方向选择');
  await expect(page.locator('.row[data-id="focus-blocked"]')).toHaveAttribute('title', /4 次查看未推进/);
  expect(await page.evaluate(() => document.documentElement.scrollHeight)).toBeLessThanOrEqual(900);

  // Opening is a navigation intent, not an immediate AI downgrade.
  await page.locator('.row[data-id="focus-blocked"]').click();
  await expect(page.locator('.row[data-id="focus-blocked"]')).toHaveAttribute('data-attention-lane', 'now');

  await page.evaluate(async () => {
    await serverTerminalTabs();
    WORKBENCH.dispatch({
      type: 'TABS_REPLACE',
      sids: ['sid-blocked', 'sid-review', 'sid-child', 'sid-running', 'sid-reading'],
      active: 'sid-blocked',
    });
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    const modal = getTermModal(); _revealTerm(modal); setActiveTerm('sid-blocked');
  });
  await expect(page.locator('.termtabs')).toBeVisible();
  await expect(page.locator('.ttab')).toHaveCount(5);
  await expect(page.locator('.termside .ws-nav-title')).toHaveText('真机阻塞卡');
  await expect(page.locator('.termside .family-nav-group')).toHaveCount(1);
  await expect(page.locator('.termside .family-nav-group.current .fn-name')).toHaveText('真机阻塞卡');
  // The child's focus tab opens it directly; its rail then reveals the complete
  // family without filling the current rail with unrelated focus Cards.
  await page.locator('.ttab', { hasText: 'L2 方向选择' }).click({ force: true });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'sid-child');
  await expect(page.locator('.termside .tside-item', { hasText: 'L2 方向选择' })).toBeVisible();
  // Root own running survives the child selection.
  expect(await page.evaluate(() => findRowForSid('sid-root').band)).toBe('running');
});
