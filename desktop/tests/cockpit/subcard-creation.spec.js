const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');
const family = page => page.locator('.termside [data-family-id="card::parent"]');

async function mount(page, withCardId = true) {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.addInitScript(withCardId => {
    const ok = body => Promise.resolve({ ok: true, status: 200, json: async () => body });
    const parent = {
      id: 'card::parent', name: '主卡', agent: 'codex', status: 'active',
      sessions: ['parent'], current_session_id: 'parent', attention_phase: 'needs_user',
      code_location: { worktree: '/repo' }, artifacts: [],
    };
    window.__child = (id, sid = id) => ({
      ...parent, id: 'card::' + id, name: '新子卡 · ' + id,
      sessions: [sid], current_session_id: sid,
      parent_id: parent.id, parent_session_id: 'parent',
    });
    window.__rows = [parent, window.__child('source')];
    window.__requests = [];
    window.fetch = (url, options = {}) => {
      const value = String(url);
      if (value.endsWith('/ping')) return ok({ subcard_context_fork: true });
      if (value.includes('/api/data')) return ok({
        mindmap: { workspaces: [{ name: 'repo', initiatives: window.__rows }] },
        archived: [], config: { lang: 'zh' },
      });
      if (value.includes('/api/new-session')) return new Promise(resolve => {
        const index = window.__requests.length;
        const id = 'created-' + index;
        window.__requests.push({
          body: JSON.parse(options.body), id,
          finish: () => resolve(ok({ url: 'about:blank#' + id, token: id,
            ...(withCardId ? { card_id: 'card::' + id } : {}), name: '新子卡 · ' + id })),
        });
      });
      if (value.includes('/api/terminal-tabs')) return ok({ sids: [], active: '', tabs: [] });
      if (value.includes('/api/terminals')) return ok({ terminals: [] });
      if (value.includes('/api/live')) return ok({ live: {} });
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  }, withCardId);
  await page.goto(COCKPIT);
  await page.evaluate(async () => {
    await loadData();
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    const modal = getTermModal();
    addTerm('parent', 'about:blank', true).dataset.ready = '1';
    _revealTerm(modal);
    setActiveTerm('parent');
  });
  await expect(family(page)).toBeVisible();
}

async function begin(page, parent = 'parent') {
  await page.evaluate(parent => { void spawnSubcardFromUI(null, parent, parent === 'card::source'); }, parent);
  await expect.poll(() => page.evaluate(() => __requests.length)).toBeGreaterThan(0);
}

async function finish(page, index = 0) {
  await page.evaluate(index => __requests[index].finish(), index);
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'created-' + index);
  // Keep inspecting the parent while a newly opened child's read model is delayed.
  await page.evaluate(() => setActiveTerm('parent'));
}

for (const withCardId of [true, false]) {
test(`a child published before the create response replaces its pending row: Card id ${withCardId}`, async ({ page }) => {
  await mount(page, withCardId);
  await begin(page);
  await page.evaluate(async () => {
    __rows.push(__child('created-0'));
    await loadData();
    renderTermSide('parent');
  });
  await finish(page);
  await expect(family(page).locator('[data-card-id="card::created-0"]')).toHaveCount(1);
  await expect(family(page).locator('.pending')).toHaveCount(0);
  await expect(family(page).locator('.fn-count')).toHaveText('2 子');
});
}

test('pending children reconcile independently by Card identity across route changes', async ({ page }) => {
  await mount(page);
  await begin(page);
  await finish(page);
  await expect(family(page).locator('.pending')).toHaveCount(1);
  await begin(page);
  await expect.poll(() => page.evaluate(() => __requests.length)).toBe(2);
  await finish(page, 1);
  await expect(family(page).locator('.pending')).toHaveCount(2);
  await page.evaluate(async () => {
    __rows.push(__child('unrelated'));
    await loadData(); renderTermSide('parent');
  });
  await expect(family(page).locator('.pending')).toHaveCount(2);
  await page.evaluate(async () => {
    __rows.push(__child('created-0', 'bound-conversation-0'));
    await loadData(); renderTermSide('parent');
  });
  await expect(family(page).locator('.pending')).toHaveCount(1);
  await expect(family(page).locator('.pending')).toContainText('created-1');
  await page.evaluate(async () => {
    __rows = __rows.filter(row => row.id !== 'card::source');
    __rows.push(__child('created-1', 'bound-conversation-1'));
    await loadData(); renderTermSide('parent');
  });
  await expect(family(page).locator('.pending')).toHaveCount(0);
  await expect(family(page).locator('.fn-count')).toHaveText('3 子');
  // A later membership reduction must not resurrect an already consumed placeholder.
  await page.evaluate(async () => {
    __rows = __rows.filter(row => row.id === 'card::parent');
    await loadData(); renderTermSide('parent');
  });
  await expect(family(page).locator('.pending')).toHaveCount(0);
});

test('a context-inheriting child keeps its pending row under the source family', async ({ page }) => {
  await mount(page);
  await begin(page, 'card::source');
  await finish(page);
  await expect(family(page).locator('.pending')).toHaveCount(1);
  await page.evaluate(async () => {
    __rows.push(__child('created-0'));
    await loadData(); renderTermSide('parent');
  });
  await expect(family(page).locator('.pending')).toHaveCount(0);
  await expect(family(page).locator('[data-card-id="card::created-0"]')).toHaveCount(1);
});
