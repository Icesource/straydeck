const { test, expect } = require('@playwright/test');
const fs = require('fs');
const path = require('path');

const HTML = fs.readFileSync(path.resolve(__dirname, '../../../bin/cockpit.html'), 'utf8');
const WORKBENCH_STATE = fs.readFileSync(path.resolve(__dirname, '../../../bin/workbench-state.js'), 'utf8');
const WORKLINE_UI = fs.readFileSync(path.resolve(__dirname, '../../../bin/workline-ui.js'), 'utf8');
const WORKSET = fs.readFileSync(path.resolve(__dirname, '../../island/workset.js'), 'utf8');
const DELIVERY_MAP = fs.readFileSync(path.resolve(__dirname, '../../../bin/delivery-map-ui.js'), 'utf8');

test.use({ viewport: { width: 1512, height: 945 } });

test('choose an older AI reply without selecting terminal text', async ({ page }) => {
  await page.route('http://stray.test/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    if (route.request().resourceType() === 'document') return route.fulfill({ status: 200, contentType: 'text/html', body: HTML });
    if (pathname === '/workbench-state.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: WORKBENCH_STATE });
    if (pathname === '/workline-ui.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: WORKLINE_UI });
    if (pathname.endsWith('/workset.js')) return route.fulfill({ status: 200, contentType: 'application/javascript', body: WORKSET });
    if (pathname === '/delivery-map-ui.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: DELIVERY_MAP });
    return route.fulfill({ status: 204, body: '' });
  });
  await page.addInitScript(() => {
    const replies = [];
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = (url, options = {}) => {
      const pathname = new URL(String(url), location.href).pathname;
      if (pathname === '/api/data') return ok({ mindmap: { workspaces: [{ name: 'ws', initiatives: [{ id: 'card-one', name: '走读', sessions: ['sid-one'], session: 'sid-one', agent: 'codex', status: 'active', artifacts: [] }] }] }, archived: [], config: { lang: 'zh' } });
      if (pathname === '/api/live') return ok({ live: {} });
      if (pathname === '/api/terminal-tabs') return ok({ sids: ['sid-one'], active: 'sid-one' });
      if (pathname === '/api/terminals') return ok({ terminals: [{ sid: 'sid-one', url: 'about:blank#sid-one' }] });
      if (pathname === '/api/terminal') return ok({ url: 'about:blank#sid-one', sid: 'sid-one', reused: true });
      if (pathname === '/api/marked-replies') return ok({ card_id: 'card-one', replies });
      if (pathname === '/api/marked-replies/candidates') {
        const { offset = 0 } = JSON.parse(options.body || '{}');
        return ok({ matched: false, conversation_id: 'conv-one', next_offset: offset ? null : 1,
          candidates: offset ? [{ source_index: 8, preview: '先看入口，然后看状态机' }]
            : [{ source_index: 12, preview: '较新的回复' }] });
      }
      if (pathname === '/api/marked-replies/mark') {
        if (!replies.length) replies.push({ id: 'reply-one', card_id: 'card-one',
          text: '## 阅读顺序\n\n先看入口，然后看**状态机**。\n\n```js\nconst next = 1;\n```\n\n<img src=x onerror=alert(1)>',
          created_at: '2026-09-23T12:00:00Z' });
        return ok({ reply: replies[0] });
      }
      if (pathname === '/api/marked-replies/unmark') { replies.splice(0); return ok({ removed: true }); }
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto('http://stray.test/');
  await page.waitForFunction(() => typeof window.openTerminal === 'function');
  await page.evaluate(() => window.openTerminal(null, 'sid-one'));
  await expect(page.locator('.term-mark-btn')).toBeVisible();
  await page.locator('.term-mark-btn').click();
  await expect(page.locator('.marked-choice')).toHaveCount(1);
  await page.locator('.marked-more').click();
  await expect(page.locator('.marked-choice')).toHaveCount(2);
  await page.locator('.marked-choice').last().click();
  await expect(page.locator('.marked-panel')).toBeVisible();
  await expect(page.locator('.marked-item h2')).toHaveText('阅读顺序');
  await expect(page.locator('.marked-item pre code')).toHaveText('const next = 1;');
  await expect(page.locator('.marked-item pre .tok-kw')).toHaveText('const');
  await expect(page.locator('.marked-item strong')).toHaveText('状态机');
  await expect(page.locator('.marked-item img')).toHaveCount(0);
  await page.locator('.marked-panel-head button').click();
  await expect(page.locator('.marked-panel')).toBeHidden();
  await page.locator('.marked-open-btn').click();
  await expect(page.locator('.marked-item .readerdoc')).toContainText('先看入口，然后看状态机');
  await page.locator('.marked-item button').click();
  await expect(page.locator('.marked-open-btn')).toBeHidden();
});
