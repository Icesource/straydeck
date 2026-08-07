const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

test('failed first sync retries the same bounded window in place', async ({ page }) => {
  await page.addInitScript(() => {
    window.__FIRST_SYNC_REQUESTS = [];
    let retrying = false;
    const response = (body, status = 200) => Promise.resolve({
      ok: status >= 200 && status < 300,
      status,
      json: () => Promise.resolve(body),
    });
    window.fetch = (url, options = {}) => {
      const target = String(url);
      if (target.includes('/api/extend-window')) {
        window.__FIRST_SYNC_REQUESTS.push(JSON.parse(options.body));
        retrying = true;
        return response({ ok: true, days: 10 }, 202);
      }
      if (target.includes('/api/data')) {
        return response({
          mindmap: { workspaces: [] }, archived: [], config: { lang: 'en' },
          worker: { agent: 'codex', cli: 'codex', ok: true },
          sync: retrying
            ? { state: 'running', reason: 'Checking recent sessions…', window_days: 10 }
            : { state: 'failed', reason: 'Codex login required', window_days: 10 },
        });
      }
      if (target.includes('/api/live')) return response({ live: {} });
      return response({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  const retry = page.getByRole('button', { name: 'Retry first sync' });
  await expect(retry).toBeVisible();
  await retry.click();

  await page.waitForFunction(() => window.__FIRST_SYNC_REQUESTS.length === 1);
  expect(await page.evaluate(() => window.__FIRST_SYNC_REQUESTS[0])).toEqual({ days: 10 });
  await expect(page.getByText('Checking recent sessions…')).toBeVisible();
});
