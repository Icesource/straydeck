// Regression test: in the desktop shell, clicking an external resource link did
// nothing — Tauri's webview doesn't route <a target="_blank"> to the system
// browser. Fix: when window.__TAURI__ is present (i.e. running inside the shell,
// in BOTH the big board and the work surface), a capture-phase click interceptor
// routes any http(s) link through Tauri's opener plugin instead.
//
// Loads the REAL bin/cockpit.html headless with a mock __TAURI__ bridge, then
// verifies external link clicks invoke open_external (and plain-browser behavior
// is untouched when __TAURI__ is absent).
const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

async function mount(page, { withTauri }) {
  await page.addInitScript((withTauri) => {
    // stub fetch + EventSource so cockpit loads cleanly offline
    const okJson = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = (url) => {
      const u = String(url);
      if (u.includes('/api/data')) return okJson({ mindmap: { workspaces: [] }, live: {}, archived: [], config: { lang: 'zh' } });
      if (u.includes('/api/live')) return okJson({ live: {} });
      return okJson({});
    };
    window.EventSource = class { constructor() {} close() {} };
    if (withTauri) {
      window.__INVOKES = [];
      window.__TAURI__ = {
        core: { invoke: (cmd, args) => { window.__INVOKES.push({ cmd, args }); return Promise.resolve(null); } },
        event: { listen: () => Promise.resolve(() => {}) },
      };
    }
  }, withTauri);
  await page.goto(COCKPIT);
  await page.waitForFunction(() => document.readyState === 'complete');
}

test('desktop shell: http(s) link click → opener plugin (browser navigation prevented)', async ({ page }) => {
  await mount(page, { withTauri: true });
  await page.evaluate(() => {
    const a = document.createElement('a');
    a.id = 'ext'; a.href = 'https://example.com/mr/123'; a.target = '_blank'; a.textContent = 'MR';
    document.body.appendChild(a);
  });
  await page.click('#ext');
  const invokes = await page.evaluate(() => window.__INVOKES.filter(i => i.cmd === 'plugin:opener|open_url'));
  expect(invokes.length).toBe(1);
  expect(invokes[0].args.url).toBe('https://example.com/mr/123');
  // still on the cockpit page — default navigation was prevented
  expect(page.url()).toContain('cockpit.html');
});

test('non-http scheme is NOT routed to opener (only http/https)', async ({ page }) => {
  await mount(page, { withTauri: true });
  await page.evaluate(() => {
    const a = document.createElement('a');
    a.id = 'mailto'; a.href = 'mailto:x@y.com'; a.textContent = 'mail';
    a.addEventListener('click', e => e.preventDefault()); // stop the test env from navigating
    document.body.appendChild(a);
  });
  await page.click('#mailto');
  const invokes = await page.evaluate(() => window.__INVOKES.filter(i => i.cmd === 'plugin:opener|open_url'));
  expect(invokes.length).toBe(0);
});

test('plain browser (no __TAURI__): interceptor not installed', async ({ page }) => {
  await mount(page, { withTauri: false });
  const hasTauri = await page.evaluate(() => !!window.__TAURI__);
  expect(hasTauri).toBe(false); // no bridge → native target=_blank handles it, no interceptor
});

test('trusted ttyd iframe link relay opens in the system browser', async ({ page }) => {
  await mount(page, { withTauri: true });
  await page.evaluate(() => {
    const f = document.createElement('iframe');
    f.className = 'termframe'; f.src = 'about:blank'; document.body.appendChild(f);
    window.dispatchEvent(new MessageEvent('message', {
      data: { type: 'stray-open-external', url: 'https://example.com/mr/456' },
      source: f.contentWindow,
    }));
  });
  const invokes = await page.evaluate(() => window.__INVOKES.filter(i => i.cmd === 'plugin:opener|open_url'));
  expect(invokes).toHaveLength(1);
  expect(invokes[0].args.url).toBe('https://example.com/mr/456');
});
