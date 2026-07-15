// DD-044: the 9876 page, the desktop board, and the floating work surface are
// three views of ONE terminal component. "Which webterminals are open" is owned
// by the SERVER (the live ttyd set: /api/terminal adds, /api/terminal-close
// removes), exposed via /api/terminals. Every view restores its tabs from that
// list, so all three show the SAME set — localStorage can't cross the
// browser↔app boundary, the server can. The "active" tab (which card you last
// stopped on) stays best-effort in localStorage.
//
// Loads the REAL bin/cockpit.html headless, stubs the APIs, and asserts the tab
// set is restored from the server list and the active tab from localStorage.
const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

// `serverTerms` seeds what /api/terminals returns (the server-owned open set).
async function mount(page, { serverTerms = [], activeSeed = null } = {}) {
  await page.addInitScript(({ serverTerms, activeSeed }) => {
    window.__SERVER_TERMS = serverTerms;
    if (activeSeed) localStorage.setItem('strayOpenTerms', JSON.stringify({ sids: [], active: activeSeed }));
    const okJson = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = (url, opts) => {
      const u = String(url);
      if (u.includes('/api/data')) return okJson({ mindmap: { workspaces: [] }, live: {}, archived: [], config: { lang: 'zh' } });
      if (u.includes('/api/live')) return okJson({ live: {} });
      if (u.includes('/api/terminals')) return okJson({ terminals: window.__SERVER_TERMS || [] }); // must precede /api/terminal
      if (u.includes('/api/terminal')) {
        const sid = JSON.parse(opts.body).sid;
        return okJson({ url: 'about:blank#' + sid, sid, reused: false });
      }
      return okJson({});
    };
    window.EventSource = class {
      constructor() { this.handlers = {}; window.__ES = this; }
      addEventListener(type, fn) { (this.handlers[type] ||= []).push(fn); }
      emit(type) { for (const fn of this.handlers[type] || []) fn({ data: '[]' }); }
      close() {}
    };
  }, { serverTerms, activeSeed });
  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof window.openTerminal === 'function');
}

test('opening a terminal records the active tab in shared localStorage (not sessionStorage)', async ({ page }) => {
  await mount(page);
  await page.evaluate(async () => { await window.openTerminal(null, 'card-A'); });
  await page.evaluate(async () => { await window.openTerminal(null, 'card-B'); });

  const saved = await page.evaluate(() => JSON.parse(localStorage.getItem('strayOpenTerms') || 'null'));
  expect(saved).not.toBeNull();
  expect(saved.active).toBe('card-B'); // last opened is the active tab (localStorage, shared across app windows)

  // active must NOT live in sessionStorage (that would keep the two webviews un-shared)
  const inSession = await page.evaluate(() => sessionStorage.getItem('strayOpenTerms'));
  expect(inSession).toBeNull();
});

test('a fresh view restores the SAME tab set from the server (/api/terminals), lands on active', async ({ page }) => {
  // as if another view (the big board) had opened 3 cards → they're live ttyds on the server.
  await mount(page, {
    serverTerms: [
      { sid: 'c1', url: 'about:blank#c1' },
      { sid: 'c2', url: 'about:blank#c2' },
      { sid: 'c3', url: 'about:blank#c3' },
    ],
    activeSeed: 'c2',
  });
  // preWarmTerminals (runs on load) restores the tabs from the server list
  await page.waitForFunction(
    () => document.querySelectorAll('#termModal .termstack iframe').length >= 3,
    { timeout: 6000 },
  );
  const sids = await page.$$eval('#termModal .termstack iframe', els => els.map(f => f.dataset.sid).sort());
  expect(sids).toEqual(['c1', 'c2', 'c3']);
  // lands on the localStorage-remembered active card
  const active = await page.$eval('#termModal', m => m.dataset.sid);
  expect(active).toBe('c2');
});

test('no live terminals on the server → nothing restored', async ({ page }) => {
  await mount(page, { serverTerms: [] });
  await page.waitForTimeout(1200); // let preWarmTerminals run
  const n = await page.$$eval('#termModal .termstack iframe', els => els.length);
  expect(n).toBe(0);
});

test('an existing view reconciles additions and removals from server truth', async ({ page }) => {
  await mount(page, { serverTerms: [{ sid: 'card-A', url: 'about:blank#A' }] });
  await page.waitForFunction(() => document.querySelectorAll('#termModal iframe').length === 1);
  await page.evaluate(async () => {
    window.__SERVER_TERMS = [{ sid: 'card-B', url: 'about:blank#B' }];
    await window.syncOpenTerminals();
  });
  expect(await page.$$eval('#termModal iframe', els => els.map(f => f.dataset.sid))).toEqual(['card-B']);
});

test('terminal SSE event reconciles a hidden/existing view without waiting for polling', async ({ page }) => {
  await mount(page, { serverTerms: [{ sid: 'card-A', url: 'about:blank#A' }] });
  await page.waitForFunction(() => document.querySelectorAll('#termModal iframe').length === 1);
  await page.evaluate(() => {
    window.__SERVER_TERMS = [];
    window.__ES.emit('terminals');
  });
  await page.waitForFunction(() => document.querySelectorAll('#termModal iframe').length === 0);
});

test('addTerm is idempotent — same sid twice → ONE iframe (no split-screen)', async ({ page }) => {
  // Regression: concurrent open paths (openTerminal checks the dup-guard BEFORE its
  // await, preWarmTerminals restores the same set) could both append an iframe for
  // one sid → setActiveTerm shows both (dataset.sid matches) → side-by-side split.
  await mount(page);
  await page.evaluate(() => {
    window.addTerm('dupe', 'about:blank#dupe', true);
    window.addTerm('dupe', 'about:blank#dupe', true); // the racing second add
  });
  const n = await page.$$eval('#termModal .termstack iframe[data-sid="dupe"]', els => els.length);
  expect(n).toBe(1);
});
