const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');
test.use({ viewport: { width: 1600, height: 900 } });

async function mount(page) {
  await page.addInitScript(() => {
    window.__OPENED = [];
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    const card = { id: 'card-1', name: 'MR 登录', agent: 'codex', status: 'active', level: 1, sessions: ['sid-1'], artifacts: [] };
    const remote = { id: 'rid-mr', card_id: 'card-1', type: 'url', kind: 'url', resource_type: 'mr', title: '登录态 MR', subtitle: 'repo · !1', status: 'open', url: 'https://code.example/mr/1' };
    window.fetch = url => {
      const u = String(url);
      if (u.includes('/api/data')) return ok({ mindmap: { workspaces: [{ name: 'ws', initiatives: [card] }] }, archived: [], config: { lang: 'zh' } });
      if (u.includes('/api/reader/resources')) return ok({ card_id: 'card-1', resources: [remote], state: {} });
      if (u.includes('/api/terminals')) return ok({ terminals: [{ sid: 'sid-1', url: 'about:blank' }] });
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
    window.open = (...args) => { window.__OPENED.push(args); return { focus() {} }; };
  });
  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof window.setActiveTerm === 'function');
  await page.evaluate(async () => {
    document.documentElement.classList.add('surface-host'); document.body.classList.add('surface-mode');
    await loadData(); const modal = getTermModal(); addTerm('sid-1', 'about:blank', true); _revealTerm(modal); setActiveTerm('sid-1');
  });
  await expect(page.locator('.reader-res', { hasText: '登录态 MR' })).toBeVisible();
}

test('without companion a remote resource reuses one top-level popup, never an iframe', async ({ page }) => {
  await mount(page);
  await page.locator('.reader-res', { hasText: '登录态 MR' }).click();
  const opened = await page.evaluate(() => window.__OPENED);
  expect(opened[0][0]).toBe('https://code.example/mr/1');
  expect(opened[0][1]).toBe('stray-resource-viewer');
  await expect(page.locator('.readerpane')).toBeHidden();
  await expect(page.locator('.readerframe')).toHaveCount(0);
});

test('with companion a remote resource is handed to the pinned extension', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => {
    window.__COMPANION_MESSAGES = [];
    Object.defineProperty(window, 'chrome', { configurable: true, value: { runtime: {
      lastError: null,
      sendMessage(id, message, callback) { window.__COMPANION_MESSAGES.push({ id, message }); callback({ ok: true, reused: true }); },
    } } });
    STRAY_COMPANION = true;
  });
  await page.locator('.reader-res', { hasText: '登录态 MR' }).click();
  const sent = await page.evaluate(() => window.__COMPANION_MESSAGES);
  expect(sent).toHaveLength(1);
  expect(sent[0].id).toBe('ahpahkdclnbgheabippiejdelgdpbcdd');
  expect(sent[0].message).toMatchObject({ type: 'stray-companion-open', url: 'https://code.example/mr/1' });
  expect(await page.evaluate(() => window.__OPENED)).toEqual([]);
  await expect(page.locator('.readerframe')).toHaveCount(0);
});

test('Mac desktop hands a remote resource to its reusable native viewer', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => {
    window.__TAURI_INVOKES = [];
    window.__TAURI__ = { core: { invoke(command, args) {
      window.__TAURI_INVOKES.push({ command, args }); return Promise.resolve();
    } } };
  });
  await page.locator('.reader-res', { hasText: '登录态 MR' }).click();
  await expect.poll(() => page.evaluate(() => window.__TAURI_INVOKES)).toEqual([{
    command: 'open_resource_viewer',
    args: { url: 'https://code.example/mr/1', title: '登录态 MR' },
  }]);
  expect(await page.evaluate(() => window.__OPENED)).toEqual([]);
  await expect(page.locator('.readerframe')).toHaveCount(0);
});
