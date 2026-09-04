const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');
test.use({ viewport: { width: 1600, height: 900 } });

async function mount(page) {
  await page.addInitScript(() => {
    window.__OPENED = [];
    window.__OPEN_TARGET_FETCHES = 0;
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    const card = { id: 'card-1', name: 'MR 登录', agent: 'codex', status: 'active', level: 1, sessions: ['sid-1'], artifacts: [] };
    const remote = { id: 'rid-mr', card_id: 'card-1', type: 'url', kind: 'url', resource_type: 'mr', title: '登录态 MR', subtitle: 'repo · !1', status: 'open', url: 'https://code.example/mr/1' };
    const remoteDoc = { id: 'rid-doc', card_id: 'card-1', type: 'url', kind: 'url', resource_type: 'doc', title: '远程设计文档', status: 'open', url: 'https://docs.example/design/1' };
    const delivery = {
      root_card_id: 'card-1', map_state: 'ready', candidate_revision: 'one',
      summary: '登录态 MR', deliveries: [], resources: [{
        id: 'rid-mr', type: 'MR', title: '登录态 MR', status: 'open',
        repo: 'repo', repo_full: 'group/repo', url: remote.url,
        open_target: { state: 'ready', kind: 'remote', url: remote.url },
      }],
      unplaced_mrs: [{
        id: 'rid-mr', type: 'MR', title: '登录态 MR', status: 'open',
        repo: 'repo', repo_full: 'group/repo', url: remote.url,
        open_target: { state: 'ready', kind: 'remote', url: remote.url },
        merged: false, tone: 'warn', owner_card_ids: ['card-1'],
        gates: {
          ci: { state: 'unknown' }, review: { state: 'unknown' },
          comments: { state: 'unknown' },
        },
      }],
    };
    window.fetch = url => {
      const u = String(url);
      if (u.includes('/api/data')) return ok({ mindmap: { workspaces: [{ name: 'ws', initiatives: [card] }] }, archived: [], config: { lang: 'zh' } });
      if (u.includes('/api/reader/resources')) return ok({ card_id: 'card-1', resources: [remote, remoteDoc], state: {} });
      if (u.includes('/api/delivery-map/open-target')) {
        window.__OPEN_TARGET_FETCHES += 1;
        return ok({
          state: 'ready', kind: 'remote', resource_id: remote.id,
          reader_resource_id: remote.id, url: remote.url,
        });
      }
      if (u.includes('/api/delivery-map')) return ok(delivery);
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
  await expect(page.locator('.dm-rail-mr', { hasText: '登录态 MR' })).toBeVisible();
}

test('browser mode opens an MR in a normal browser tab', async ({ page }) => {
  await mount(page);
  await page.locator('.dm-rail-mr', { hasText: '登录态 MR' }).click();
  expect(await page.evaluate(() => window.__OPENED)).toEqual([
    ['https://code.example/mr/1', '_blank', 'noopener'],
  ]);
  await expect(page.locator('.readerpane')).toBeHidden();
  await expect(page.locator('.readerframe')).toHaveCount(0);
  await expect(page.locator('.readertab')).toHaveCount(0);
});

test('the fallback resource rail also sends an MR to the browser', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => {
    window.__OPENED = [];
    openReaderResource('rid-mr', 'https://code.example/mr/1/resolved');
  });
  expect(await page.evaluate(() => window.__OPENED)).toEqual([
    ['https://code.example/mr/1/resolved', '_blank', 'noopener'],
  ]);
  await expect(page.locator('.readerpane')).toBeHidden();
  await expect(page.locator('.readertab')).toHaveCount(0);
});

test('a persisted MR Reader tab is retired without reopening either surface', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => {
    window.__OPENED = [];
    restoreReader('card-1', {
      open: ['rid-mr'], active: 'rid-mr', mode: 'split', ratio: .52,
    });
  });
  expect(await page.evaluate(() => WORKBENCH.readerSnapshot('card-1'))).toEqual({
    open: [], active: null, mode: 'split', ratio: .52,
  });
  expect(await page.evaluate(() => window.__OPENED)).toEqual([]);
  await expect(page.locator('.readerpane')).toBeHidden();
});

test('an installed companion does not capture the system-browser MR route', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => {
    window.__COMPANION_MESSAGES = [];
    const runtime = {
      lastError: null,
      sendMessage(id, message, callback) { window.__COMPANION_MESSAGES.push({ id, message }); callback({ ok: true, reused: true }); },
    };
    // System Chrome exposes a non-configurable window.chrome while bundled
    // Chromium may not expose it at all. Mock only the runtime surface so this
    // contract test is portable across both runners.
    if (window.chrome) Object.defineProperty(window.chrome, 'runtime', { configurable: true, value: runtime });
    else Object.defineProperty(window, 'chrome', { configurable: true, value: { runtime } });
    STRAY_COMPANION = true;
  });
  await page.locator('.dm-rail-mr', { hasText: '登录态 MR' }).click();
  const sent = await page.evaluate(() => window.__COMPANION_MESSAGES);
  expect(sent).toHaveLength(0);
  expect(await page.evaluate(() => window.__OPENED)).toEqual([
    ['https://code.example/mr/1', '_blank', 'noopener'],
  ]);
  await expect(page.locator('.readerpane')).toBeHidden();
});

test('Mac desktop sends an MR to the system opener instead of its native webview', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => {
    window.__TAURI_INVOKES = [];
    window.__TAURI__ = { core: { invoke(command, args) {
      window.__TAURI_INVOKES.push({ command, args }); return Promise.resolve();
    } } };
  });
  await page.locator('.dm-rail-mr', { hasText: '登录态 MR' }).click();
  await expect.poll(() => page.evaluate(() => window.__TAURI_INVOKES)).toContainEqual({
    command: 'plugin:opener|open_url', args: { url: 'https://code.example/mr/1' },
  });
  expect(await page.evaluate(() => window.__OPEN_TARGET_FETCHES)).toBe(0);
  expect(await page.evaluate(() => window.__TAURI_INVOKES
    .some(x => x.command === 'open_resource_viewer'))).toBe(false);
  await expect(page.locator('.readerpane')).toBeHidden();
});

test('Mac desktop still embeds a non-review remote page in the reader bounds', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => {
    window.__TAURI_INVOKES = [];
    window.__NATIVE_EPOCH = 0;
    window.__NATIVE_BOUNDS = null;
    window.__TAURI__ = { core: { invoke(command, args) {
      window.__TAURI_INVOKES.push({ command, args });
      if (command === 'open_resource_viewer') {
        window.__NATIVE_EPOCH = args.requestId;
        window.__NATIVE_BOUNDS = { x: args.x, y: args.y, width: args.width, height: args.height };
      }
      if (command === 'position_resource_viewer' && args.requestId === window.__NATIVE_EPOCH) {
        window.__NATIVE_BOUNDS = { x: args.x, y: args.y, width: args.width, height: args.height };
      }
      return Promise.resolve();
    } } };
    openReaderResource('rid-doc');
  });
  await expect.poll(() => page.evaluate(() => window.__TAURI_INVOKES.find(x => x.command === 'open_resource_viewer'))).toEqual(expect.objectContaining({
    command: 'open_resource_viewer', args: expect.objectContaining({ url: 'https://docs.example/design/1' }),
  }));
  const args = await page.evaluate(() => window.__TAURI_INVOKES.find(x => x.command === 'open_resource_viewer').args);
  expect(args.width).toBeGreaterThan(300); expect(args.height).toBeGreaterThan(300);
  expect(args.x).toBeGreaterThan(0); expect(args.y).toBeGreaterThan(0);
  await expect(page.locator('.readerframe')).toHaveCount(0);
  await expect(page.locator('.readerpane')).toBeVisible();
  await expect(page.locator('.readertab')).toContainText('远程设计文档');
  const splitBounds = await page.evaluate(() => window.__NATIVE_BOUNDS);
  await page.locator('.readeractions button', { hasText: '聚焦' }).click();
  // Mirror the native epoch guard instead of trusting that a position command
  // was merely emitted. A stale request id is accepted by the JS mock call but
  // ignored by the real Tauri child WebView, leaving it stuck at split width.
  await expect.poll(() => page.evaluate(() => window.__NATIVE_BOUNDS?.width || 0))
    .toBeGreaterThan(splitBounds.width * 1.5);
  const focused = await page.evaluate(() => window.__NATIVE_BOUNDS);
  expect(focused.x).toBeLessThan(splitBounds.x);
  await page.locator('.readeractions button', { hasText: '聚焦' }).click();
  await expect.poll(() => page.evaluate(() => window.__NATIVE_BOUNDS?.width || 0))
    .toBeLessThan(focused.width * .8);
  await page.evaluate(() => { addTerm('other-card', 'about:blank', true); setActiveTerm('other-card'); });
  await expect.poll(() => page.evaluate(() => window.__TAURI_INVOKES.some(x => x.command === 'hide_resource_viewer'))).toBe(true);
  await expect(page.locator('.readerpane')).toBeHidden();
});

test('a resolved non-review target stays in the native Reader and can change URL', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => {
    window.__TAURI_INVOKES = [];
    window.__TAURI__ = { core: { invoke(command, args) {
      window.__TAURI_INVOKES.push({ command, args }); return Promise.resolve();
    } } };
    openReaderResource('rid-doc', 'https://docs.example/design/1/review-version');
  });
  await expect.poll(() => page.evaluate(() => window.__TAURI_INVOKES
    .find(x => x.command === 'open_resource_viewer')?.args?.url)).toBe('https://docs.example/design/1/review-version');

  await page.evaluate(() => {
    window.__TAURI_INVOKES = [];
    openReaderResource('rid-doc', 'https://docs.example/design/1/canonical-version');
  });
  await expect.poll(() => page.evaluate(() => window.__TAURI_INVOKES
    .find(x => x.command === 'open_resource_viewer')?.args?.url)).toBe('https://docs.example/design/1/canonical-version');
  expect(await page.evaluate(() => window.__OPENED)).toEqual([]);
  await expect(page.locator('.readerpane')).toBeVisible();
});

test('a delayed remote page cannot reappear after switching to another card', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => {
    window.__TAURI_INVOKES = [];
    window.__NATIVE_VISIBLE = false;
    window.__NATIVE_EPOCH = 0;
    window.__TAURI__ = { core: { invoke(command, args) {
      window.__TAURI_INVOKES.push({ command, args });
      if (command === 'open_resource_viewer') return new Promise(resolve => {
        window.__RESOLVE_OLD_PAGE = () => {
          if (args.requestId >= window.__NATIVE_EPOCH) { window.__NATIVE_EPOCH = args.requestId; window.__NATIVE_VISIBLE = true; }
          resolve();
        };
      });
      if (command === 'hide_resource_viewer' && args.requestId >= window.__NATIVE_EPOCH) {
        window.__NATIVE_EPOCH = args.requestId; window.__NATIVE_VISIBLE = false;
      }
      return Promise.resolve();
    } } };
    openReaderResource('rid-doc');
  });
  await expect.poll(() => page.evaluate(() => typeof window.__RESOLVE_OLD_PAGE)).toBe('function');
  await page.evaluate(() => { addTerm('other-card', 'about:blank#other', true); setActiveTerm('other-card'); });

  const ids = await page.evaluate(() => {
    const open = window.__TAURI_INVOKES.find(x => x.command === 'open_resource_viewer');
    const hide = window.__TAURI_INVOKES.findLast?.(x => x.command === 'hide_resource_viewer') || window.__TAURI_INVOKES.filter(x => x.command === 'hide_resource_viewer').at(-1);
    return { open: open.args.requestId, hide: hide.args.requestId };
  });
  expect(ids.hide).toBeGreaterThan(ids.open);
  await page.evaluate(() => window.__RESOLVE_OLD_PAGE());
  await page.waitForTimeout(50);
  expect(await page.evaluate(() => NATIVE_RESOURCE_ID)).toBe('');
  expect(await page.evaluate(() => window.__NATIVE_VISIBLE)).toBe(false);
  await expect(page.locator('.readerpane')).toBeHidden();
});

test('closing a workbench hides its native resource before dismissing the surface', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => {
    window.__TAURI_INVOKES = [];
    window.__TAURI__ = { core: { invoke(command, args) {
      window.__TAURI_INVOKES.push({ command, args }); return Promise.resolve();
    } } };
    openReaderResource('rid-doc');
  });
  await expect.poll(() => page.evaluate(() => window.__TAURI_INVOKES.some(x => x.command === 'open_resource_viewer'))).toBe(true);
  await page.evaluate(() => hideTerm());
  await expect.poll(() => page.evaluate(() => window.__TAURI_INVOKES.some(x => x.command === 'hide_resource_viewer'))).toBe(true);
  await expect(page.locator('#termModal')).toBeHidden();
});
