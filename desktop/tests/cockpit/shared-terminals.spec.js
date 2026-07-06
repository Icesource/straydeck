// The floating work surface and the big-board terminal view are two cockpit
// webviews of the SAME serve origin. Their "open terminal tabs + active tab" set
// must be shared so opening 5 cards in one shows the same 5 tabs in the other,
// landing on whichever card is active. The set is persisted under
// `strayOpenTerms` — this MUST live in localStorage (shared across same-origin
// WKWebViews via the default WKWebsiteDataStore), NOT sessionStorage (per-webview).
//
// Loads the REAL bin/cockpit.html headless, stubs /api/terminal, opens terminals,
// and asserts the set lands in localStorage (and never sessionStorage).
const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

async function mount(page) {
  await page.addInitScript(() => {
    const okJson = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = (url, opts) => {
      const u = String(url);
      if (u.includes('/api/data')) return okJson({ mindmap: { workspaces: [] }, live: {}, archived: [], config: { lang: 'zh' } });
      if (u.includes('/api/live')) return okJson({ live: {} });
      if (u.includes('/api/terminal')) {
        const sid = JSON.parse(opts.body).sid;
        return okJson({ url: 'about:blank#' + sid, sid, reused: false });
      }
      return okJson({});
    };
    window.EventSource = class { constructor() {} close() {} };
  });
  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof window.openTerminal === 'function');
}

test('open terminals → set persists in shared localStorage (not sessionStorage)', async ({ page }) => {
  await mount(page);
  await page.evaluate(async () => { await window.openTerminal(null, 'card-A'); });
  await page.evaluate(async () => { await window.openTerminal(null, 'card-B'); });

  const saved = await page.evaluate(() => JSON.parse(localStorage.getItem('strayOpenTerms') || 'null'));
  expect(saved).not.toBeNull();
  expect(saved.sids).toEqual(expect.arrayContaining(['card-A', 'card-B']));
  expect(saved.active).toBe('card-B'); // last opened is the active tab

  // must NOT be in sessionStorage (that would keep the two webviews un-shared)
  const inSession = await page.evaluate(() => sessionStorage.getItem('strayOpenTerms'));
  expect(inSession).toBeNull();
});

test('a fresh cockpit restores the same set from localStorage (cross-window unification)', async ({ page }) => {
  // seed the shared store as if another window (the big board) had opened 3 cards
  await page.addInitScript(() => {
    localStorage.setItem('strayOpenTerms', JSON.stringify({ sids: ['c1', 'c2', 'c3'], active: 'c2' }));
  });
  await mount(page);
  // preWarmTerminals (runs on load) probes each saved sid and restores the tabs
  await page.waitForFunction(
    () => document.querySelectorAll('#termModal .termstack iframe').length >= 3,
    { timeout: 6000 },
  );
  const sids = await page.$$eval('#termModal .termstack iframe', els => els.map(f => f.dataset.sid).sort());
  expect(sids).toEqual(['c1', 'c2', 'c3']);
  // and it lands on the saved active card
  const active = await page.$eval('#termModal', m => m.dataset.sid);
  expect(active).toBe('c2');
});
