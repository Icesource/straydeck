const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');
test.use({ viewport: { width: 1720, height: 950 } });

for (const delayed of ['', 'reader', 'map']) {
  test(`new MR facts refresh a warm child rail${delayed ? ' during an older ' + delayed + ' request' : ''}`, async ({ page }) => {
    const errors = [];
    page.on('pageerror', error => errors.push(String(error)));
    await page.addInitScript(() => {
      const ok = body => Promise.resolve({ ok: true, status: 200, json: async () => body });
      const root = { id: 'root', name: 'Root', sessions: ['root-sid'], artifacts: [], status: 'active' };
      const child = { id: 'child', name: 'Warmup', sessions: ['child-sid'], parent_session_id: 'root-sid', artifacts: [], status: 'active' };
      const mr = ref => ({ type: 'mr', ref_id: ref, title: 'Review ' + ref,
        url: 'https://code.test/team/repo/codereview/' + ref });
      child.artifacts = [mr('10000000')];
      window.__ADD_MRS = () => child.artifacts.push(...[1, 2, 3, 4].map(i => mr(String(10000000 + i))));
      window.__COUNTS = { reader: 0, map: 0 };
      window.__HOLD = '';
      window.fetch = url => {
        const u = String(url);
        if (u.includes('/api/data')) return ok({ mindmap: { workspaces: [{ name: 'ws', initiatives: [root, child] }] }, archived: [], config: {} });
        if (u.includes('/api/live')) return ok({ live: {} });
        if (u.includes('/api/terminals')) return ok({ terminals: [{ sid: 'child-sid', url: 'about:blank' }] });
        const kind = u.includes('/api/reader/resources') ? 'reader' : u.includes('/api/delivery-map') ? 'map' : '';
        if (!kind) return ok({});
        window.__COUNTS[kind]++;
        const resources = child.artifacts.map(a => ({ ...a, id: a.ref_id, card_id: 'child',
          type: 'url', resource_type: 'mr', owner_card_ids: ['child'] }));
        const body = kind === 'reader' ? { card_id: 'child', resources, state: {} } : {
          root_card_id: 'root', requested_card_id: 'child', map_state: 'updating',
          // An unchanged AI snapshot still projects newly known MRs as unplaced.
          candidate_revision: 'old-ai-snapshot', deliveries: [],
          resources: resources.map(r => ({ ...r, type: 'MR' })),
          unplaced_mrs: resources.map(r => ({ ...r, type: 'MR', gates: {} })),
        };
        if (window.__HOLD === kind) {
          window.__HOLD = '';
          return new Promise(resolve => { window.__RELEASE = () => resolve(ok(body)); });
        }
        return ok(body);
      };
      window.EventSource = class { addEventListener() {} close() {} };
    });
    await page.goto(COCKPIT);
    await page.waitForFunction(() => typeof window.setActiveTerm === 'function' && window.StrayDeliveryMap);
    await page.evaluate(async () => {
      document.documentElement.classList.add('surface-host');
      document.body.classList.add('surface-mode');
      await loadData();
      const modal = getTermModal(), frame = addTerm('child-sid', 'about:blank', true);
      frame.dataset.ready = '1';
      _revealTerm(modal);
      setActiveTerm('child-sid');
    });
    const rail = page.locator('.termres');
    await expect(rail.locator('.dm-rail-mr')).toHaveCount(1);
    // Freeze time: neither the 30s poll nor the 25s map cache may fix the test.
    await page.clock.pauseAt(new Date());
    if (delayed) {
      await page.evaluate(kind => {
        window.__HOLD = kind;
        const row = findRowForSid('child-sid'), res = document.querySelector('.termres');
        if (kind === 'reader') loadReaderResources(row, res, []);
        else {
          DELIVERY_RAIL_CACHE.child.at = 0;
          loadDeliveryRailProjection(row, res, []);
        }
      }, delayed);
      await page.waitForFunction(() => typeof window.__RELEASE === 'function');
    }
    await page.evaluate(async () => { window.__ADD_MRS(); await loadData(); });
    if (delayed) await page.evaluate(() => window.__RELEASE());
    await expect(rail.locator('.dm-rail-mr')).toHaveCount(5);
    await expect(rail.locator('[data-dm-tab="MR"]')).toContainText('MR 5');
    for (const ref of ['10000001', '10000002', '10000003', '10000004']) {
      await expect(rail.locator(`[data-dm-rail-mr="${ref}"]`)).toBeVisible();
    }
    const counts = await page.evaluate(() => window.__COUNTS);
    await page.evaluate(async () => { await loadData(); await loadData(); });
    expect(await page.evaluate(() => window.__COUNTS)).toEqual(counts);
    expect(errors).toEqual([]);
  });
}
