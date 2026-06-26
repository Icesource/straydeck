// Sandboxed UI tests for the menu-bar popover (DD-044). Loads the REAL
// popover/index.html in headless Chromium and mocks the only thing tying it to
// native — the `window.__TAURI__` bridge (core.invoke + event.listen). No real
// screen, no mouse: this is the Playwright dev/test loop recreated for the
// desktop shell's web layer. The native Rust side is covered by `cargo test`.
const { test, expect } = require('@playwright/test');
const path = require('path');

const POPOVER = 'file://' + path.resolve(__dirname, '../../popover/index.html');
const SHOTS = path.resolve(__dirname, '__screens__');

const BANDS = {
  needs: 2,
  running: 2,
  idle: 1,
  needs_cards: [
    { sid: 'sid-merge', title: 'DD-031 子卡合并闭环', reason: '等你确认合并到主卡' },
    { sid: 'sid-cr', title: 'CR 评论自动评审', reason: '等你拍板触发词' },
  ],
};

// Inject the mock bridge BEFORE the popover's own script runs, then load it.
// Exposes window.__mockCalls (every invoke) + window.__emit(name,payload) so a
// test can drive the live `bands-changed` event exactly as the Rust feed would.
async function mount(page, bands) {
  await page.addInitScript((bands) => {
    window.__mockCalls = [];
    window.__listeners = {};
    window.__TAURI__ = {
      core: {
        invoke: (cmd, args) => {
          window.__mockCalls.push({ cmd, args: args || null });
          if (cmd === 'get_bands') return Promise.resolve(bands);
          return Promise.resolve(null);
        },
      },
      event: {
        listen: (name, cb) => {
          window.__listeners[name] = cb;
          return Promise.resolve(() => {});
        },
      },
    };
    window.__emit = (name, payload) =>
      window.__listeners[name] && window.__listeners[name]({ payload });
  }, bands);
  await page.goto(POPOVER);
  // wait for the initial get_bands render to settle
  await page.waitForFunction(() => Array.isArray(window.__mockCalls) &&
    window.__mockCalls.some((c) => c.cmd === 'get_bands'));
}

test('renders band chips + the 等你 cards from get_bands', async ({ page }) => {
  await mount(page, BANDS);
  await expect(page.locator('#cNeeds b')).toHaveText('2');
  await expect(page.locator('#cRun b')).toHaveText('2');
  await expect(page.locator('#cIdle b')).toHaveText('1');
  // warm chip highlighted when needs>0
  await expect(page.locator('#cNeeds')).toHaveClass(/on/);

  const rows = page.locator('.row');
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0).locator('.name')).toHaveText('DD-031 子卡合并闭环');
  await expect(rows.nth(0).locator('.reason')).toHaveText('等你确认合并到主卡');
  await expect(rows.nth(1).locator('.name')).toHaveText('CR 评论自动评审');

  await page.screenshot({ path: path.join(SHOTS, 'needs.png') });
});

test('clicking a card invokes focus_card with that card sid', async ({ page }) => {
  await mount(page, BANDS);
  await page.locator('.row', { hasText: 'CR 评论自动评审' }).click();
  const calls = await page.evaluate(() => window.__mockCalls);
  expect(calls).toContainEqual({ cmd: 'focus_card', args: { sid: 'sid-cr' } });
});

test('card terminal button invokes open_terminal, not focus_card', async ({ page }) => {
  await mount(page, BANDS);
  await page.locator('.row', { hasText: 'DD-031 子卡合并闭环' }).locator('.term').click();
  const calls = await page.evaluate(() => window.__mockCalls);
  const call = calls.find((c) => c.cmd === 'open_terminal');
  expect(call).toBeTruthy();
  expect(call.args.sid).toBe('sid-merge');
  expect(call.args.title).toBe('DD-031 子卡合并闭环'); // card title threaded for the window title
  // stopPropagation: clicking the terminal button must NOT also jump into the card
  expect(calls.some((c) => c.cmd === 'focus_card')).toBeFalsy();
});

test('footer button invokes open_dashboard', async ({ page }) => {
  await mount(page, BANDS);
  await page.locator('#openBtn').click();
  const calls = await page.evaluate(() => window.__mockCalls);
  expect(calls.some((c) => c.cmd === 'open_dashboard')).toBeTruthy();
});

test('all-quiet shows the calm empty state, no rows', async ({ page }) => {
  await mount(page, { needs: 0, running: 0, idle: 4, needs_cards: [] });
  await expect(page.locator('.empty')).toBeVisible();
  await expect(page.locator('.row')).toHaveCount(0);
  await expect(page.locator('#cNeeds')).not.toHaveClass(/on/);
  await page.screenshot({ path: path.join(SHOTS, 'empty.png') });
});

test('live bands-changed event re-renders (feed → popover)', async ({ page }) => {
  await mount(page, BANDS);
  await expect(page.locator('.row')).toHaveCount(2);

  await page.evaluate(() =>
    window.__emit('bands-changed', {
      needs: 1,
      running: 0,
      idle: 3,
      needs_cards: [{ sid: 'solo', title: '只剩一个', reason: '等你' }],
    }));

  await expect(page.locator('.row')).toHaveCount(1);
  await expect(page.locator('#cNeeds b')).toHaveText('1');
  await expect(page.locator('.row .name')).toHaveText('只剩一个');
});

test('escapes card titles (no HTML injection)', async ({ page }) => {
  await mount(page, {
    needs: 1, running: 0, idle: 0,
    needs_cards: [{ sid: 's', title: '<img src=x onerror=alert(1)>', reason: '<b>x</b>' }],
  });
  // the angle brackets must render as text, not as an element
  await expect(page.locator('.row .name')).toHaveText('<img src=x onerror=alert(1)>');
  await expect(page.locator('.row .name img')).toHaveCount(0);
});
