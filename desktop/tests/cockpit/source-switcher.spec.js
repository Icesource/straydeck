const { test, expect } = require('@playwright/test');
const fs = require('fs');
const path = require('path');

const HTML = fs.readFileSync(path.resolve(__dirname, '../../../bin/cockpit.html'), 'utf8');
const WORKBENCH = fs.readFileSync(path.resolve(__dirname, '../../../bin/workbench-state.js'), 'utf8');
const WORKLINE_UI = fs.readFileSync(path.resolve(__dirname, '../../../bin/workline-ui.js'), 'utf8');
const LOCAL = 'http://local-stray.test:9876/';
const REMOTE = 'http://mac-mini.test:9876/';

test.use({ viewport: { width: 1512, height: 945 } });

async function routeStray(page) {
  await page.route(/http:\/\/(local-stray|mac-mini)\.test:9876\/.*/, route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/workbench-state.js') {
      return route.fulfill({ status: 200, contentType: 'application/javascript', body: WORKBENCH });
    }
    if (url.pathname === '/workline-ui.js') {
      return route.fulfill({ status: 200, contentType: 'application/javascript', body: WORKLINE_UI });
    }
    if (url.pathname === '/ping') {
      return route.fulfill({
        status: 200,
        headers: { 'Access-Control-Allow-Origin': '*' },
        contentType: 'application/json',
        body: JSON.stringify({ service: 'claude-stray', runtime: { source_digest: url.hostname === 'mac-mini.test' ? 'mini-build-1234' : 'local-build-1234' } }),
      });
    }
    if (route.request().resourceType() === 'document') {
      return route.fulfill({ status: 200, contentType: 'text/html', body: HTML });
    }
    return route.fulfill({ status: 204, body: '' });
  });
  await page.addInitScript(() => {
    const realFetch = window.fetch.bind(window);
    const ok = value => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(value) });
    window.__SOURCE_FETCHES = [];
    window.fetch = (url, options) => {
      const value = String(url);
      if (value.includes('/ping')) return realFetch(url, options);
      window.__SOURCE_FETCHES.push(value);
      if (value.includes('/api/data')) return ok({ mindmap: { workspaces: [] }, archived: [], config: { lang: 'zh' } });
      if (value.includes('/api/live')) return ok({ live: {} });
      return ok({});
    };
    window.EventSource = class {
      constructor(url) { window.__EVENT_SOURCE_URL = String(url); }
      addEventListener() {}
      close() {}
    };
  });
}

async function answerPrompt(page, value) {
  await page.waitForSelector('#cfDlg #cfIn');
  await page.fill('#cfDlg #cfIn', value);
  await page.click('#cfDlg #cfYes');
}

test('registers a Mac mini, verifies /ping, and navigates the whole page to that source', async ({ page }) => {
  await routeStray(page);
  await page.goto(LOCAL);
  await expect(page.locator('#sourceBtn .source-name')).toHaveText('local-stray.test');

  await page.click('#sourceBtn');
  await page.click('#sourceAdd');
  await answerPrompt(page, 'Mac mini');
  await answerPrompt(page, REMOTE + '?k=mini-token');
  await expect(page.locator('.source-row-name', { hasText: 'Mac mini' })).toBeVisible();
  await expect(page.locator('.source-row-host', { hasText: 'mini-build-1234'.slice(0, 8) })).toBeVisible();

  await page.locator('.source-row', { hasText: 'Mac mini' }).click();
  await page.waitForURL(url => url.origin === new URL(REMOTE).origin);
  expect(new URL(page.url()).searchParams.get('k')).toBe('mini-token');
  await expect(page.locator('#sourceBtn .source-name')).toHaveText('Mac mini');
  await page.waitForFunction(() => window.__SOURCE_FETCHES.some(url => url.includes('/api/data')));
  const remoteTraffic = await page.evaluate(() => ({
    fetches: window.__SOURCE_FETCHES.filter(url => url.includes('/api/')),
    events: window.__EVENT_SOURCE_URL,
  }));
  expect(remoteTraffic.fetches.every(url => new URL(url).origin === 'http://mac-mini.test:9876')).toBe(true);
  expect(new URL(remoteTraffic.events).origin).toBe('http://mac-mini.test:9876');

  await page.click('#sourceBtn');
  await expect(page.locator('.source-row')).toHaveCount(2);
  await expect(page.locator('.source-row.current .source-row-name')).toHaveText('Mac mini');
  await expect(page.locator('.source-row', { hasText: 'local-stray.test' })).toBeVisible();
});

test('does not register or navigate to a host whose /ping is not Stray', async ({ page }) => {
  await routeStray(page);
  await page.route('http://not-stray.test:9876/ping', route => route.fulfill({
    status: 200,
    headers: { 'Access-Control-Allow-Origin': '*' },
    contentType: 'application/json',
    body: JSON.stringify({ service: 'something-else' }),
  }));
  await page.goto(LOCAL);
  await page.click('#sourceBtn');
  await page.click('#sourceAdd');
  await answerPrompt(page, 'Wrong host');
  await answerPrompt(page, 'http://not-stray.test:9876/');

  await expect(page.locator('#toast')).toContainText('目标不是 Stray');
  expect(new URL(page.url()).origin).toBe(new URL(LOCAL).origin);
  await page.click('#sourceBtn');
  await expect(page.locator('.source-row', { hasText: 'Wrong host' })).toHaveCount(0);
});
