const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

test('archived cards keep the status cell so the board row columns stay aligned', async ({ page }) => {
  await page.addInitScript(() => {
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    const archived = [{
      ws_name: 'hsf-workspace',
      archived_at: new Date().toISOString(),
      init: {
        id: 'archived-card',
        name: 'HSF Tracer 链路追踪排查',
        level: 2,
        origin_session: 'archived-session',
        sessions: ['archived-session'],
        progress: '问题已经定位并完成验证',
      },
    }];
    window.fetch = url => String(url).includes('/api/data')
      ? ok({ mindmap: { workspaces: [] }, archived, config: { lang: 'zh' } })
      : ok({ live: {}, terminals: [] });
    window.EventSource = class { addEventListener() {} close() {} };
  });
  await page.goto(COCKPIT);
  await page.waitForFunction(() => document.querySelector('.row[data-band="archived"]'));
  await page.locator('.band[data-band="archived"]').evaluate(band => band.classList.remove('collapsed'));

  const layout = await page.locator('.row[data-band="archived"]').evaluate(row => {
    const icon = row.querySelector(':scope > .sic');
    const name = row.querySelector(':scope > .name');
    const badge = row.querySelector('.lv.arch');
    return {
      childCount: row.children.length,
      iconWidth: icon?.getBoundingClientRect().width || 0,
      nameWidth: name?.getBoundingClientRect().width || 0,
      title: name?.querySelector('.t')?.textContent || '',
      badgeWidth: badge?.getBoundingClientRect().width || 0,
      badgeHeight: badge?.getBoundingClientRect().height || 0,
    };
  });

  expect(layout.childCount).toBe(5);
  expect(layout.iconWidth).toBeGreaterThanOrEqual(12);
  expect(layout.nameWidth).toBeGreaterThanOrEqual(168);
  expect(layout.title).toBe('HSF Tracer 链路追踪排查');
  expect(layout.badgeWidth).toBeGreaterThan(40);
  expect(layout.badgeHeight).toBeLessThan(24);
});
