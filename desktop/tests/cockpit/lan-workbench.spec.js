const { test, expect } = require('@playwright/test');
const fs = require('fs');
const path = require('path');

const HTML = fs.readFileSync(path.resolve(__dirname, '../../../bin/cockpit.html'), 'utf8');
const TARGET_URL = 'http://stray.test/?k=lan-token';

test('LAN browser enters and exits the same V3-light workbench without losing token', async ({ page }) => {
  await page.route('http://stray.test/**', route => {
    if (route.request().resourceType() === 'document') return route.fulfill({ status: 200, contentType: 'text/html', body: HTML });
    return route.fulfill({ status: 204, body: '' });
  });
  await page.addInitScript(() => {
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = (url, opts = {}) => {
      const u = String(url);
      if (u.includes('/api/data')) return ok({ mindmap: { workspaces: [{ name: 'ws', initiatives: [{ id: 'lan-card-id', name: 'LAN 工作面', sessions: ['lan-card'], session: 'lan-card', agent: 'codex', status: 'active', artifacts: [] }] }] }, archived: [], config: { lang: 'zh' } });
      if (u.includes('/api/live')) return ok({ live: {} });
      if (u.includes('/api/reader/resources')) return ok({ card_id: 'lan-card-id', resources: [{ id: 'lan-doc', type: 'file', kind: 'markdown', title: 'LAN.md', subtitle: 'docs/LAN.md', status: '会话相关' }], state: {} });
      if (u.includes('/api/terminal-tabs')) return ok({ sids: ['lan-card'], active: 'lan-card' });
      if (u.includes('/api/terminals')) return ok({ terminals: [{ sid: 'lan-card', url: 'about:blank#lan-card' }] });
      if (u.includes('/api/terminal')) return ok({ url: 'about:blank#lan-card', sid: 'lan-card', reused: true });
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(TARGET_URL);
  await page.waitForFunction(() => typeof window.openTerminal === 'function');
  await page.evaluate(() => window.openTerminal(null, 'lan-card'));
  await page.waitForURL(/workbench=1.*#surface=lan-card/);
  expect(new URL(page.url()).searchParams.get('k')).toBe('lan-token');
  await page.waitForFunction(() => document.body.classList.contains('web-surface-mode'));
  await expect(page.locator('.termbox')).toBeVisible();
  await expect(page.locator('.termside')).toBeVisible();
  await expect(page.locator('.termres')).toBeVisible();

  await page.evaluate(() => window.hideTerm());
  await page.waitForURL(url => !url.searchParams.has('workbench') && !url.hash);
  expect(new URL(page.url()).searchParams.get('k')).toBe('lan-token');
});
