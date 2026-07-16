const { test, expect } = require('@playwright/test');
const fs = require('fs');
const path = require('path');

const HTML = fs.readFileSync(path.resolve(__dirname, '../../../bin/cockpit.html'), 'utf8');
const TARGET_URL = 'http://stray.test/?k=lan-token';

test('LAN browser overlays the same V3-light workbench without leaving the board', async ({ page }) => {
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
      if (u.includes('/api/upload-image')) return ok({ ok: true, path: '/Users/bby/Code/claude-stray/cache/uploads/win-shot.png' });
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
  await expect(page).toHaveURL(TARGET_URL);
  expect(new URL(page.url()).searchParams.get('k')).toBe('lan-token');
  await page.waitForFunction(() => document.body.classList.contains('board-surface-mode'));
  await expect(page.locator('.board')).toBeVisible();
  await expect(page.locator('.termbox')).toBeVisible();
  await expect(page.locator('.termside')).toBeVisible();
  await expect(page.locator('.termres')).toBeVisible();
  const terminalFrame = page.locator('iframe.termframe[data-sid="lan-card"]');
  await terminalFrame.evaluate(frame => { frame.contentWindow.term = { paste(text){ frame.contentWindow.__PASTED = text; }, focus(){} }; });
  await page.locator('.term-image-input').setInputFiles({ name: 'win-shot.png', mimeType: 'image/png', buffer: Buffer.from([0x89,0x50,0x4e,0x47,0x0d,0x0a,0x1a,0x0a]) });
  await expect.poll(() => terminalFrame.evaluate(frame => frame.contentWindow.__PASTED || '')).toContain('/Users/bby/Code/claude-stray/cache/uploads/win-shot.png');

  await page.evaluate(() => window.hideTerm());
  await expect(page.locator('#termModal')).toBeHidden();
  await expect(page.locator('body')).not.toHaveClass(/surface-mode/);
  expect(new URL(page.url()).searchParams.get('k')).toBe('lan-token');
});
