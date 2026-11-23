// DD-044: the 9876 page, the desktop board, and the floating work surface are
// three views of ONE terminal component. User tab intent is persisted by the
// server (/api/terminal-tabs); live ttyds (/api/terminals) are only connections.
// A ttyd is created only by an explicit open action; a dead ttyd must never erase
// the user's durable tab intent.
// Every view therefore restores the same durable tab set and lazily connects the
// card the user actually selects.
//
// Loads the REAL bin/cockpit.html headless, stubs the APIs, and asserts the tab
// set is restored from the server list and the active tab from localStorage.
const { test, expect } = require('@playwright/test');
const path = require('path');
const fs = require('fs');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

test('remote work surface capability grants the native input handshake commands', async () => {
  const root=path.resolve(__dirname,'../..','..');
  const capability=JSON.parse(fs.readFileSync(path.join(root,'desktop/src-tauri/capabilities/remote.json'),'utf8'));
  const build=fs.readFileSync(path.join(root,'desktop/src-tauri/build.rs'),'utf8');
  for(const command of ['request_work_surface_input','work_surface_focus_diagnostics']){
    expect(build).toContain(`"${command}"`);
    expect(capability.permissions).toContain('allow-'+command.replaceAll('_','-'));
  }
});

test('dashboard refresh never auto-creates ttyds for attention cards', async () => {
  const source=fs.readFileSync(path.resolve(__dirname,'../../../bin/cockpit.html'),'utf8');
  expect(source).not.toContain('preWarmAttention');
  expect(source).not.toContain('_preWarmed');
});

test('steady work surface and resource polling back off without delaying pending AI work', async ({ page }) => {
  await mount(page);
  const delays = await page.evaluate(() => {
    document.body.classList.remove('surface-mode');
    const board = dataPollDelay();
    document.body.classList.add('surface-mode');
    const surface = dataPollDelay();
    READER_CARDS.pending = { resources: [{ enrichment_state: 'pending' }] };
    READER_CARDS.ready = { resources: [{ enrichment_state: 'ready' }] };
    return {
      board,
      surface,
      pending: readerPollDelay('pending'),
      ready: readerPollDelay('ready'),
    };
  });
  expect(delays).toEqual({ board: 15000, surface: 60000, pending: 4000, ready: 30000 });
});

test('a reused native surface refreshes when its host presents it', async ({ page }) => {
  await mount(page);
  const before = await page.evaluate(() => window.__DATA_URLS.length);
  await page.evaluate(() => window.dispatchEvent(new Event('stray:foreground')));
  await expect.poll(() => page.evaluate(() => window.__DATA_URLS.length)).toBeGreaterThan(before);
});

test('a failed render does not mark the snapshot as successfully displayed', async ({ page }) => {
  await mount(page);
  const result = await page.evaluate(() => {
    const previous = lastSig;
    DATA.counts = { ...DATA.counts, render_retry_probe: 1 };
    const pending = dataSig();
    const original = window.renderCurrent;
    window.renderCurrent = () => { throw new Error('fixture render failure'); };
    let failed = false;
    try { refreshUI(true); } catch (_) { failed = true; }
    const afterFailure = lastSig;
    window.renderCurrent = original;
    refreshUI();
    return { failed, previous, pending, afterFailure, afterRetry: lastSig };
  });
  expect(result.failed).toBe(true);
  expect(result.afterFailure).toBe(result.previous);
  expect(result.afterRetry).toBe(result.pending);
});

test('only the visible terminal may report a slow first frame', async ({ page }) => {
  await mount(page);
  const state = await page.evaluate(() => {
    const modal = window.getTermModal();
    modal.dataset.sid = 'visible-card';
    const visible = document.createElement('iframe');
    visible.dataset.sid = 'visible-card';
    const background = document.createElement('iframe');
    background.dataset.sid = 'background-card';
    background.className = 'off';
    modal.querySelector('.termstack').append(visible, background);
    return {
      visible: window.isForegroundTermFrame(visible),
      background: window.isForegroundTermFrame(background),
    };
  });
  expect(state).toEqual({ visible: true, background: false });
});

test('cold views use authoritative attention until their live snapshot arrives', async ({ page }) => {
  await mount(page);
  const bands = await page.evaluate(() => {
    LIVE = {};
    const init = {
      sessions: ['shared-session'], status: 'done',
      attention_phase: 'running', attention_reason: 'Agent 正在执行',
      attention_since: '2026-08-04T09:00:00+00:00',
    };
    const cold = bandFor(init);
    LIVE = { 'shared-session': {
      status: 'done_unread', status_since: '2026-08-04T09:01:00+00:00',
    } };
    const live = bandFor(init);
    return { cold, live };
  });
  expect(bands.cold).toMatchObject({ band: 'running' });
  expect(bands.live).toMatchObject({ band: 'done_unread' });
});

test('resumed cards use only the current session attention', async ({ page }) => {
  await mount(page);
  const band = await page.evaluate(() => {
    LIVE = {
      'origin-session': {
        status: 'done_unread', status_since: '2026-08-10T01:00:00+00:00',
      },
      'current-session': {
        status: 'running', status_since: '2026-08-10T02:00:00+00:00',
      },
    };
    return bandFor({
      sessions: ['origin-session'],
      current_session_id: 'current-session',
      attention_phase: 'running',
      status: 'done',
    });
  });

  expect(band).toMatchObject({ band: 'running' });
});

test('newer revisioned SSE activity updates an authoritative Card immediately', async ({ page }) => {
  await mount(page);
  const bands = await page.evaluate(() => {
    const init = {
      id: 'card::main', work_state: 'active', agent_activity: 'needs_user',
      activity_reason: 'next_step', card_revision: 7,
      current_session_id: 'main-session', sessions: ['main-session'],
    };
    MINDMAP = {workspaces: [{name: 'stray', initiatives: [init]}]};
    LIVE = {};
    buildRows();
    const before = DATA.allRows[0].band;
    window.__ES.onmessage({data: JSON.stringify({ 'main-session': {
      card_id: 'card::main', card_revision: 8, status: 'running',
      status_since: '2026-08-12T06:14:43.495Z',
    } })});
    const fresh = DATA.allRows[0].band;
    init.agent_activity = 'running';
    init.card_revision = 9;
    window.__ES.onmessage({data: JSON.stringify({ 'main-session': {
      card_id: 'card::main', card_revision: 8, status: 'done_unread',
      status_since: '2026-08-12T06:10:00.000Z',
    } })});
    const stale = DATA.allRows[0].band;
    window.__ES.onmessage({data: JSON.stringify({ 'main-session': {
      card_id: 'card::other', card_revision: 10, status: 'done_unread',
      status_since: '2026-08-12T06:20:00.000Z',
    } })});
    const mismatched = DATA.allRows[0].band;
    return {before, fresh, stale, mismatched};
  });
  expect(bands).toEqual({
    before: 'needs_you', fresh: 'running', stale: 'running', mismatched: 'running',
  });
});

// `serverTerms` seeds what /api/terminals returns (the server-owned open set).
async function mount(page, { serverTerms = [], activeSeed = null, tabState = null, deferredSid = null, deferredRestore = false, deferredTabs = false, hash = '', nativeSurface = false, newSessionResponse = null, chatResponse = null } = {}) {
  await page.addInitScript(({ serverTerms, activeSeed, tabState, deferredSid, deferredRestore, deferredTabs, nativeSurface, newSessionResponse, chatResponse }) => {
    window.__SERVER_TERMS = serverTerms;
    window.__TAB_STATE = tabState || { sids: serverTerms.map(t => t.sid), active: activeSeed || '' };
    window.__TERMINAL_CALLS = [];
    window.__SEND_CALLS = [];
    window.__CHAT_CALLS = 0;
    window.__CHAT_REFRESH_CALLS = [];
    window.__DATA_URLS = [];
    window.__REFRESH_CALLS = [];
    window.__ADAPTER_REFRESH_CALLS = [];
    if (nativeSurface) {
      window.__NATIVE_CALLS = [];
      window.__NATIVE_EVENTS = {};
      window.__TAURI__ = {
        core: { invoke: (cmd, args) => {
          window.__NATIVE_CALLS.push({ cmd, args });
          if (cmd === 'request_work_surface_input') queueMicrotask(() => window.__NATIVE_EVENTS['work-surface-input-ready']?.({ payload: { generation: 1 } }));
          return Promise.resolve();
        } },
        event: { listen: (name, fn) => { window.__NATIVE_EVENTS[name] = fn; return Promise.resolve(() => delete window.__NATIVE_EVENTS[name]); } },
      };
    }
    if (activeSeed) localStorage.setItem('strayOpenTerms', JSON.stringify({ sids: [], active: activeSeed }));
    const okJson = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = (url, opts) => {
      const u = String(url);
      if (u.includes('/api/data')) { window.__DATA_URLS.push(u); return okJson({ mindmap: { workspaces: [] }, live: {}, archived: [], config: { lang: 'zh' } }); }
      if (u.includes('/api/live')) return okJson({ live: {} });
      if (u.includes('/api/chat')) {
        const body = JSON.parse((opts && opts.body) || '{}');
        if (body.refresh) {
          window.__CHAT_REFRESH_CALLS.push(body.agent);
          return okJson({ url: 'about:blank#refreshed-chat-resident', sid: 'chat-resident', agent: body.agent, status: 'needs_you' });
        }
        window.__CHAT_CALLS++;
        return okJson(chatResponse || { url: 'about:blank#chat-resident', sid: 'chat-resident', reused: true });
      }
      if (u.includes('/api/new-session')) {
        const response = newSessionResponse || { url: 'about:blank#new-card', token: 'new-card' };
        const route = response.sid || response.token;
        // Production publishes the ttyd and authoritative active-card state
        // before /api/new-session returns. Mirror that boundary so a later
        // reconciliation can expose token/sid routing mistakes.
        if (route && response.url && !window.__SERVER_TERMS.some(t => t.sid === route)) {
          window.__SERVER_TERMS.push({ sid: route, url: response.url });
        }
        if (route && !window.__TAB_STATE.sids.includes(route)) window.__TAB_STATE.sids.push(route);
        if (route) window.__TAB_STATE.active = route;
        return okJson(response);
      }
      if (u.includes('/api/send')) {
        window.__SEND_CALLS.push(JSON.parse((opts && opts.body) || '{}'));
        return okJson({ ok: true });
      }
      if (u.includes('/api/terminal-tabs')) {
        const b = JSON.parse((opts && opts.body) || '{}');
        if (b.action === 'open' || b.action === 'activate') { if (!window.__TAB_STATE.sids.includes(b.sid)) window.__TAB_STATE.sids.push(b.sid); window.__TAB_STATE.active = b.sid; }
        if (b.action === 'close') window.__TAB_STATE.sids = window.__TAB_STATE.sids.filter(s => s !== b.sid);
        if (deferredTabs && !b.action) return new Promise(resolve => { window.__RESOLVE_TABS = () => resolve({ ok: true, status: 200, json: () => Promise.resolve(window.__TAB_STATE) }); });
        return okJson(window.__TAB_STATE);
      }
      if (u.includes('/api/terminals')) {
        if (deferredRestore) return new Promise(resolve => { window.__RESOLVE_RESTORE = () => resolve({ ok: true, status: 200, json: () => Promise.resolve({ terminals: window.__SERVER_TERMS || [] }) }); });
        return okJson({ terminals: window.__SERVER_TERMS || [] });
      } // must precede /api/terminal
      if (u.includes('/api/terminal-refresh')) {
        const sid = JSON.parse(opts.body).sid; window.__REFRESH_CALLS.push(sid);
        return okJson({ url: 'about:blank#refreshed-' + sid, sid, reused: false });
      }
      if (u.includes('/api/terminal-adapter-refresh')) {
        const sid = JSON.parse(opts.body).sid; window.__ADAPTER_REFRESH_CALLS.push(sid);
        return okJson({ url: 'about:blank#adapter-' + sid, sid, renderer: 'canvas', adapter_refreshed: true });
      }
      if (u.includes('/api/terminal')) {
        const sid = JSON.parse(opts.body).sid;
        window.__TERMINAL_CALLS.push(sid);
        if (sid === deferredSid) return new Promise(resolve => { window.__RESOLVE_TERM = () => resolve({ ok: true, status: 200, json: () => Promise.resolve({ url: 'about:blank#' + sid, sid, reused: false }) }); });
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
  }, { serverTerms, activeSeed, tabState, deferredSid, deferredRestore, deferredTabs, nativeSurface, newSessionResponse, chatResponse });
  await page.goto(COCKPIT + hash);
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

test('a hibernated card opens read-only history and requires Continue before terminal input', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => {
    DATA = {
      counts: {},
      rows: [],
      allRows: [{
        id: 'card::sleeping',
        name: '已休眠卡片',
        session: 'sleeping-session',
        sessions: ['sleeping-session'],
        work_state: 'completed',
        runtime_policy: 'hibernated',
      }],
    };
    window.__CONTINUE_CALLS = [];
    const originalFetch = window.fetch;
    const okJson = body => Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve(body),
    });
    window.fetch = (url, opts) => {
      const value = String(url);
      if (value.includes('/api/transcript')) {
        return okJson({ turns: [{ role: 'user', text: '保留的历史' }] });
      }
      if (value.includes('/api/continue-card')) {
        window.__CONTINUE_CALLS.push(JSON.parse(opts.body));
        DATA.allRows[0].work_state = 'active';
        DATA.allRows[0].runtime_policy = 'active';
        return okJson({ ok: true, work_state: 'active', runtime_policy: 'active' });
      }
      return originalFetch(url, opts);
    };
  });

  await page.evaluate(async () => { await window.openTerminal(null, 'sleeping-session'); });
  await expect(page.locator('#histModal')).toBeVisible();
  await expect(page.locator('#histModal .histbody')).toContainText('保留的历史');
  await expect(page.locator('#histModal .histfoot')).toContainText('只读历史');
  await expect(page.locator('#histInput')).toHaveCount(0);
  expect(await page.evaluate(() => window.__TERMINAL_CALLS)).toEqual([]);

  await page.getByRole('button', { name: '继续' }).click();
  await expect.poll(() => page.evaluate(() => window.__CONTINUE_CALLS.length)).toBe(1);
  await expect.poll(() => page.evaluate(() => window.__TERMINAL_CALLS)).toContain('sleeping-session');
});

test('explicit hibernation outranks stale live status without folding legacy AI completion', async ({ page }) => {
  await mount(page);
  const bands = await page.evaluate(() => {
    LIVE = {
      'explicit-session': { status: 'running' },
      'legacy-session': { status: 'running' },
    };
    return {
      explicitComplete: bandFor({
        sessions: ['explicit-session'], work_state: 'completed',
        runtime_policy: 'hibernated', status: 'active',
      }).band,
      explicitPark: bandFor({
        sessions: ['explicit-session'], work_state: 'parked',
        runtime_policy: 'hibernated', status: 'active',
        parked_until: '2030-01-01T00:00:00Z',
      }).band,
      legacyAiComplete: bandFor({
        sessions: ['legacy-session'], work_state: 'completed',
        runtime_policy: 'active', status: 'done',
      }).band,
    };
  });

  expect(bands).toEqual({
    explicitComplete: 'done',
    explicitPark: 'parked',
    legacyAiComplete: 'running',
  });
});

test('open workbench identifies only its active sid for targeted git refresh', async ({ page }) => {
  await mount(page);
  await page.evaluate(async () => {
    await window.openTerminal(null, 'hot-card');
    await window.loadData();
  });
  expect(await page.evaluate(() => window.__DATA_URLS.some(u => u.includes('active_sid=hot-card')))).toBe(true);
});

test('a fresh view restores every durable tab but connects only the active terminal', async ({ page }) => {
  // as if another view (the big board) had opened 3 cards → they're live ttyds on the server.
  await mount(page, {
    serverTerms: [
      { sid: 'c1', url: 'about:blank#c1' },
      { sid: 'c2', url: 'about:blank#c2' },
      { sid: 'c3', url: 'about:blank#c3' },
    ],
    activeSeed: 'c2',
  });
  await page.waitForFunction(() => document.querySelector('iframe[data-sid="c2"]'), { timeout: 6000 });
  const sids = await page.$$eval('#termModal .termstack iframe', els => els.map(f => f.dataset.sid).sort());
  expect(sids).toEqual(['c2']);
  expect(await page.$$eval('#termModal .ttab', els => els.map(t => t.dataset.sid))).toEqual(['c1', 'c2', 'c3']);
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

test('prewarmed ttyds never become user tabs; dead views detach without losing saved intent', async ({ page }) => {
  await mount(page, { serverTerms: [{ sid: 'card-A', url: 'about:blank#A' }] });
  await page.waitForFunction(() => document.querySelectorAll('#termModal iframe').length === 1);
  await page.evaluate(async () => {
    window.__SERVER_TERMS = [{ sid: 'card-B', url: 'about:blank#B' }];
    await window.syncOpenTerminals();
  });
  expect(await page.$$eval('#termModal iframe', els => els.map(f => f.dataset.sid))).toEqual([]);
  expect(await page.$$eval('.ttab', els => els.map(t => t.textContent).join(' '))).toContain('card-A');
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

test('a delayed terminal snapshot cannot resurrect or replace the tab clicked after it started', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'card-A', url: 'about:blank#A' }],
    tabState: { sids: ['card-A'], active: 'card-A' },
  });
  await page.waitForFunction(() => document.querySelector('iframe[data-sid="card-A"]'));
  await page.evaluate(() => {
    serverTerminals = () => new Promise(resolve => {
      window.__RESOLVE_STALE_SYNC = () => resolve([{ sid: 'ghost-card', url: 'about:blank#ghost' }]);
    });
    serverTerminalTabs = () => Promise.resolve({ sids: ['ghost-card'], active: 'ghost-card' });
    void syncOpenTerminals();
  });
  await page.evaluate(async () => { await window.openTerminal(null, 'clicked-later'); });
  await page.evaluate(() => window.__RESOLVE_STALE_SYNC());
  await page.waitForTimeout(50);

  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'clicked-later');
  await expect(page.locator('.ttab.on')).toHaveAttribute('title', /clicked-later/);
  await expect(page.locator('iframe[data-sid="clicked-later"]')).toHaveCount(1);
  await expect(page.locator('iframe[data-sid="ghost-card"]')).toHaveCount(0);
  expect((await page.locator('.ttab').allTextContents()).join(' ')).not.toContain('ghost-card');
});

test('a slow terminal open may finish in background but cannot steal the newer active card', async ({ page }) => {
  await mount(page, { deferredSid: 'slow-A' });
  await page.evaluate(() => { void window.openTerminal(null, 'slow-A'); });
  await expect.poll(() => page.evaluate(() => window.__TERMINAL_CALLS)).toContain('slow-A');
  await page.evaluate(async () => { await window.openTerminal(null, 'fast-B'); });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'fast-B');
  await page.evaluate(() => window.__RESOLVE_TERM());
  await page.waitForTimeout(50);

  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'fast-B');
  await expect(page.locator('.ttab.on')).toHaveAttribute('title', /fast-B/);
  await expect(page.locator('iframe[data-sid="slow-A"]')).toHaveCount(1);
  await expect(page.locator('iframe[data-sid="fast-B"]')).toHaveCount(1);
});

test('Codex rollover keeps the stable Card title instead of showing the new sid', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'rollover-sid', url: 'about:blank#rollover' }],
    tabState: {
      sids: ['rollover-sid'], active: 'rollover-sid',
      tabs: [{
        sid: 'rollover-sid', kind: 'card', card_id: 'card::stable-game',
        name: 'Clockwork Folktale 游戏项目', agent: 'codex',
        parent_card_id: '', parent_sid: '',
      }],
    },
  });
  await page.evaluate(async () => {
    await window.serverTerminalTabs();
    const modal = window.getTermModal();
    WORKBENCH.dispatch({ type: 'TABS_REPLACE', sids: ['rollover-sid'], active: 'rollover-sid' });
    modal.dataset.sid = 'rollover-sid';
    window.renderTermTabs('rollover-sid');
    window.renderTermIdentity('rollover-sid');
  });

  await expect(page.locator('.ttab')).toContainText('Clockwork Folkta…');
  await expect(page.locator('.termidentity')).toContainText('Clockwork Folktale 游戏项目');
  await expect(page.locator('.ttab')).not.toContainText('rollover');
});

test('Codex root rollover keeps its stable Card child rail visible', async ({ page }) => {
  await mount(page, {
    tabState: {
      sids: ['root-current'], active: 'root-current',
      tabs: [{
        sid: 'root-current', kind: 'card', card_id: 'card::root',
        name: 'stray 长期主卡', agent: 'codex', parent_card_id: '', parent_sid: '',
      }],
    },
  });

  await page.evaluate(() => {
    const child = (id, name, sid) => ({
      id, name, session: sid, sessions: [sid], parent_id: 'card::root',
      parent_session_id: 'root-original', band: 'idle', agent: 'codex', children: [],
    });
    const root = {
      id: 'card::root', name: 'stray 长期主卡', session: 'root-original',
      sessions: ['root-original'], band: 'idle', agent: 'codex',
      children: [
        child('card::child-a', '外部资源设计重做', 'child-a-original'),
        child('card::child-b', '机动卡', 'child-b-original'),
      ],
    };
    DATA = { counts: { idle: 1 }, rows: [root], allRows: [root, ...root.children] };
    learnTerminalCards(window.__TAB_STATE);
    const modal = getTermModal();
    modal.dataset.sid = 'root-current';
    renderTermSide('root-current');
  });

  await expect(page.locator('.termside')).toBeVisible();
  await expect(page.locator('.termside')).toContainText('stray 长期主卡');
  await expect(page.locator('.termside')).toContainText('外部资源设计重做');
  await expect(page.locator('.termside')).toContainText('机动卡');
  await expect(page.locator('.family-nav-group.current .fn-count')).toHaveText('2 子');
});

test('rapid cross-window intents are independently sent with causal timestamps', async ({ page }) => {
  await mount(page);
  await page.evaluate(async () => {
    await WORKBENCH.queued('terminal-tabs');
    const originalFetch = window.fetch;
    window.__INTENT_ORDER = [];
    window.fetch = (url, opts) => {
      const body = JSON.parse((opts && opts.body) || '{}');
      if (String(url).includes('/api/terminal-tabs') && body.action) {
        window.__INTENT_ORDER.push(body);
        if (body.action === 'open') return new Promise(resolve => {
          window.__RESOLVE_INTENT_OPEN = () => resolve({ ok: true, json: () => Promise.resolve({}) });
        });
      }
      return originalFetch(url, opts);
    };
    persistTermIntent('open', 'ordered-card');
    window.__CLOSE_INTENT = persistTermIntent('close', 'ordered-card');
  });
  await expect.poll(() => page.evaluate(() => window.__INTENT_ORDER.length)).toBe(2);
  const intents = await page.evaluate(() => window.__INTENT_ORDER);
  expect(intents.map(x => x.action)).toEqual(['open', 'close']);
  expect(intents[1].issuedAt).toBeGreaterThanOrEqual(intents[0].issuedAt);
  await page.evaluate(async () => { window.__RESOLVE_INTENT_OPEN(); await window.__CLOSE_INTENT; });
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

test('saved tabs render dormant, only clicked tab resumes, and loading lives inside it immediately', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'live-A', url: 'about:blank#A' }, { sid: 'prewarm-ghost', url: 'about:blank#ghost' }],
    tabState: { sids: ['live-A', 'sleep-B', 'sleep-C'], active: 'live-A' },
    deferredSid: 'sleep-B',
  });
  await page.waitForFunction(() => document.querySelectorAll('.ttab').length === 3);
  expect(await page.evaluate(() => window.__TERMINAL_CALLS)).toEqual([]);
  expect((await page.locator('.ttab').allTextContents()).join(' ')).not.toContain('prewarm-ghost');

  // Deliberately leave the resume request pending: the assertion below is for
  // the loading state that must be visible while openTerminal is still running.
  await page.evaluate(() => { void window.openTerminal(null, 'sleep-B'); });
  await expect(page.locator('.ttab.on')).toContainText('sleep-B');
  await expect(page.locator('.term-loading')).toBeVisible();
  await expect(page.locator('.term-loading .tl-sub')).toContainText('阶段 1/3');
  await expect(page.locator('iframe[data-sid="sleep-B"][data-pending]')).toHaveCount(1);
  await expect.poll(() => page.evaluate(() => window.__TERMINAL_CALLS)).toContain('sleep-B');
  // Another work surface/prewarm wins the race and publishes a live ttyd. This
  // view must bind that URL into its existing pending iframe, not stay loading.
  await page.evaluate(async () => { window.__SERVER_TERMS = [{ sid: 'sleep-B', url: 'about:blank#other-view' }]; await window.syncOpenTerminals(); });
  await page.waitForFunction(() => !document.querySelector('iframe[data-sid="sleep-B"]')?.dataset.pending);
  await page.evaluate(() => window.__RESOLVE_TERM());
});

test('an optimistic pending iframe without a real owner cannot block terminal restore', async ({ page }) => {
  await mount(page, { tabState: { sids: ['stale-pending'], active: 'stale-pending' } });
  await page.evaluate(async () => {
    addPendingTerm('stale-pending');
    // Once the open succeeds the next reconciliation should see that ttyd.
    window.__SERVER_TERMS = [{ sid: 'stale-pending', url: 'about:blank#stale-pending' }];
    await openTerminal(null, 'stale-pending');
  });
  expect(await page.evaluate(() => window.__TERMINAL_CALLS.filter(x => x === 'stale-pending').length)).toBe(1);
  await expect(page.locator('iframe[data-sid="stale-pending"]')).toHaveCount(1);
  await expect(page.locator('iframe[data-sid="stale-pending"]')).not.toHaveAttribute('data-pending', '1');
});

test('terminal failure stays in the requested tab, explains the error, and retries explicitly', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'neighbour', url: 'about:blank#neighbour' }],
    tabState: { sids: ['neighbour'], active: 'neighbour' },
  });
  await page.evaluate(async () => {
    const baseFetch = window.fetch;
    window.fetch = (url, opts) => {
      const body = JSON.parse((opts && opts.body) || '{}');
      if (String(url).endsWith('/api/terminal') && body.sid === 'broken-card') {
        return Promise.resolve({
          ok: false,
          status: 404,
          json: () => Promise.resolve({ error: 'terminal not found', hint: '现有 holder 暂时没有 ttyd adapter' }),
        });
      }
      return baseFetch(url, opts);
    };
    await window.openTerminal(null, 'broken-card');
    window.fetch = baseFetch;
  });

  await expect(page.locator('.ttab.on')).toHaveAttribute('title', /broken-card/);
  await expect(page.locator('.term-loading')).toHaveClass(/is-error/);
  await expect(page.locator('.term-loading .tl-msg')).toContainText('终端未能启动');
  await expect(page.locator('.term-loading .tl-sub')).toContainText('holder');
  await expect(page.locator('.term-loading .tl-action')).toBeVisible();
  const failedTabs = await page.evaluate(() => WORKBENCH.tabs());
  expect(failedTabs.sids).toContain('broken-card');
  expect(failedTabs.active).toBe('broken-card');

  // Live-terminal reconciliation may remove an iframe, but it must never turn
  // transport failure into navigation to the nearest healthy tab.
  await page.evaluate(async () => {
    window.__SERVER_TERMS = [{ sid: 'neighbour', url: 'about:blank#neighbour' }];
    window.__TAB_STATE = { sids: ['neighbour', 'broken-card'], active: 'broken-card' };
    await window.syncOpenTerminals();
  });
  expect(await page.evaluate(() => WORKBENCH.tabs().active)).toBe('broken-card');
  await expect(page.locator('.ttab.on')).toHaveAttribute('title', /broken-card/);

  await page.locator('.term-loading .tl-action').click();
  await expect.poll(() => page.evaluate(() => window.__TERMINAL_CALLS.filter(s => s === 'broken-card').length)).toBeGreaterThan(0);
  await expect(page.locator('iframe[data-sid="broken-card"]')).toHaveCount(1);
});

test('desktop board terminal click routes to the one native worksurface, never an inline Opt 3 modal', async ({ page }) => {
  await mount(page);
  await page.evaluate(async () => {
    document.querySelector('#termModal')?.remove(); window.__NATIVE_CALLS=[];
    window.__TAURI__={core:{invoke:(cmd,args)=>{window.__NATIVE_CALLS.push({cmd,args});return Promise.resolve();}}};
    await window.openTerminal(null,'native-card');
  });
  expect(await page.evaluate(() => window.__NATIVE_CALLS)).toEqual([{cmd:'open_work_surface',args:{sid:'native-card',view:'terminal',name:'',band:''}}]);
  await expect(page.locator('#termModal')).toHaveCount(0);
});

test('a Tauri bridge arriving after Opt 3 prewarm relinquishes all inline terminal sockets', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'card-A', url: 'about:blank#A' }],
    tabState: { sids: ['card-A'], active: 'card-A' },
  });
  await page.waitForFunction(() => document.querySelector('iframe[data-sid="card-A"]'));
  await page.evaluate(async () => {
    window.__TAURI__={core:{invoke:()=>Promise.resolve()}};
    await window.syncOpenTerminals();
  });
  await expect(page.locator('#termModal iframe.termframe')).toHaveCount(0);
  await expect(page.locator('#termModal')).toBeHidden();
});

test('desktop native IPC rejection falls back to the V3 workbench, never legacy modal geometry', async ({ page }) => {
  await mount(page);
  await page.evaluate(async () => {
    document.querySelector('#termModal')?.remove();
    window.__TAURI__={core:{invoke:()=>Promise.reject(new Error('remote IPC denied'))}};
    await window.openTerminal(null,'fallback-card');
  });
  await expect(page.locator('#termModal')).toBeVisible();
  await expect(page.locator('iframe[data-sid="fallback-card"]')).toHaveCount(1);
  await expect(page.locator('body')).toHaveClass(/surface-mode/);
  await expect(page.locator('body')).toHaveClass(/board-surface-mode/);
  expect(await page.locator('.ttab.on').evaluate(el => getComputedStyle(el).height)).toBe('40px');
  expect(await page.evaluate(() => window.__TERMINAL_CALLS)).toContain('fallback-card');
});

test('desktop chat and new-session terminals use the same native worksurface host', async ({ page }) => {
  await mount(page);
  await page.evaluate(async () => {
    window.__NATIVE_CALLS=[];
    window.__TAURI__={core:{invoke:(cmd,args)=>{window.__NATIVE_CALLS.push({cmd,args});return Promise.resolve();}}};
    await window.openChat(null);
    await window.startNewSession('/tmp',{agent:'claude'});
  });
  expect(await page.evaluate(() => window.__NATIVE_CALLS)).toEqual([
    {cmd:'open_work_surface',args:{sid:'chat-resident',view:'existing',name:'闲聊',band:'idle'}},
    {cmd:'open_work_surface',args:{sid:'new-card',view:'existing',name:'新会话',band:'running'}},
  ]);
  await expect(page.locator('#termModal')).toHaveCount(0);
});

test('creating a child in the native surface preserves its transparent host', async ({ page }) => {
  await mount(page, {
    nativeSurface: true, hash: '#surface=card-A',
    serverTerms: [{ sid: 'card-A', url: 'about:blank#A' }],
    tabState: { sids: ['card-A'], active: 'card-A' },
  });
  await expect(page.locator('html')).toHaveClass(/surface-host/);
  await page.evaluate(() => window.startNewSession('/tmp', { parent: 'card-A', agent: 'codex' }));
  await expect(page.locator('#termModal')).toBeVisible();
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'new-card');
  await expect(page.locator('html')).toHaveClass(/surface-host/);
  await expect(page.locator('body')).not.toHaveClass(/board-surface-mode/);
  await expect(page.locator('.topbar')).toBeHidden();
  expect(await page.locator('body').evaluate(body => getComputedStyle(body).backgroundColor)).toBe('rgba(0, 0, 0, 0)');
});

test('new-task suggestions collapse generated worktrees to reusable project roots', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => {
    DATA = { ...DATA, allRows: [{
      code_location: {
        is_worktree: true,
        worktree: '/tmp/custom-linked-worktree',
        main_repo: '/code/custom-project',
      },
    }] };
    LOCATIONS = {
      nativeOne: { cwd: '/code/hsf-workspace/.claude/worktrees/task-a64367' },
      nativeTwo: { cwd: '/code/hsf-workspace/.claude/worktrees/task-befd9b/packages/api' },
      custom: { cwd: '/tmp/custom-linked-worktree/packages/web' },
      ordinary: { cwd: '/code/personal-investment-plan' },
    };
    newSession();
  });

  await expect(page.locator('#nsCwd')).toHaveValue('/code/hsf-workspace');
  expect(await page.locator('#nsDlg .nschip').evaluateAll(chips =>
    chips.map(chip => chip.dataset.cwd))).toEqual([
    '/code/hsf-workspace',
    '/code/custom-project',
    '/code/personal-investment-plan',
  ]);
  await expect(page.locator('#nsDlg')).not.toContainText('.claude/worktrees');
});

test('a persisted typed chat tab resumes through chat instead of Card terminal', async ({ page }) => {
  await mount(page, {
    tabState: {
      sids: ['chat-resident'], active: 'chat-resident',
      tabs: [{ sid: 'chat-resident', kind: 'chat', agent: 'codex' }],
    },
  });
  const learned = await page.evaluate(async () => {
    localStorage.removeItem('strayChatSid');
    CHAT_SID = null;
    await serverTerminalTabs();
    addPendingTerm('chat-resident');
    await openTerminal(null, 'chat-resident');
    return CHAT_SID;
  });
  expect(learned).toBe('chat-resident');
  expect(await page.evaluate(() => window.__CHAT_CALLS)).toBe(1);
  expect(await page.evaluate(() => window.__TERMINAL_CALLS)).toEqual([]);
  const frame = page.locator('.termstack iframe[data-sid="chat-resident"]');
  await expect(frame).toHaveAttribute('src', 'about:blank#chat-resident');
  await expect(frame).not.toHaveAttribute('data-pending');
});

test('oldest resident chat stays open after restoring and syncing more than twelve tabs', async ({ page }) => {
  const sids = ['chat-resident', ...Array.from({ length: 12 }, (_, i) => 'card-' + i)];
  await mount(page, {
    hash: '#surface=card-11',
    serverTerms: sids.map(sid => ({ sid, url: 'about:blank#' + sid })),
    tabState: {
      sids, active: 'card-11',
      tabs: [{ sid: 'chat-resident', kind: 'chat', agent: 'codex' }],
    },
  });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'card-11');
  await page.evaluate(async () => {
    await openChat(null);
    await syncOpenTerminals();
  });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'chat-resident');
  const frame = page.locator('.termstack iframe[data-sid="chat-resident"]');
  await expect(frame).toHaveAttribute('src', 'about:blank#chat-resident');
  await expect(frame).toBeVisible();
  expect(await page.evaluate(async () => {
    await restoreOpenTerminals('chat-resident');
    _termsSave();
    return { tabs: WORKBENCH.tabs(), saved: JSON.parse(localStorage.getItem('strayOpenTerms')) };
  })).toEqual({
    tabs: { sids, active: 'chat-resident' },
    saved: { sids, active: 'chat-resident' },
  });
  // Restoring navigation must not eagerly attach every background terminal.
  await expect(page.locator('.termstack iframe')).toHaveCount(2);
  expect(await page.evaluate(() => window.__TERMINAL_CALLS)).toEqual([]);
});

test('resident chat stays inside the workset navigator without masquerading as a Card', async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 1080 });
  await mount(page, {
    serverTerms: [
      { sid: 'card-session', url: 'about:blank#card' },
      { sid: 'chat-resident', url: 'about:blank#chat' },
    ],
    tabState: {
      sids: ['card-session', 'chat-resident'], active: 'chat-resident',
      tabs: [
        { sid: 'card-session', kind: 'card', card_id: 'card::root', name: '普通 Card', agent: 'codex' },
        { sid: 'chat-resident', kind: 'chat', agent: 'codex' },
      ],
    },
  });
  await page.evaluate(async () => {
    await loadData();
    const root = {
      id: 'card::root', name: '普通 Card', ws: 'stray', agent: 'codex',
      session: 'card-session', sessions: ['card-session'], band: 'idle', children: [],
    };
    DATA = { counts: {}, rows: [root], allRows: [root] };
    LIVE = { 'chat-resident': { status: 'running', status_since: '2026-08-14T08:00:00Z', agent: 'codex' } };
    await serverTerminalTabs();
    WORKBENCH.dispatch({ type: 'TABS_REPLACE', sids: ['card-session', 'chat-resident'], active: 'chat-resident' });
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    const modal = getTermModal();
    const card = addTerm('card-session', 'about:blank#card', true); card.dataset.ready = '1';
    const chat = addTerm('chat-resident', 'about:blank#chat', true); chat.dataset.ready = '1';
    _revealTerm(modal); setActiveTerm('chat-resident');
  });

  await expect(page.locator('.termside')).toBeVisible();
  await expect(page.locator('.termside .family-nav-group')).toHaveCount(2);
  await expect(page.locator('.termside .session-nav-group')).toHaveAttribute('data-session-kind', 'chat');
  await expect(page.locator('.termside .session-nav-group')).toHaveClass(/current/);
  await expect(page.locator('.termside .session-nav-group')).toContainText('闲聊');
  await expect(page.locator('.termside .session-nav-group')).toContainText('处理中');
  await expect(page.locator('.ttab[data-sid="chat-resident"] .tt-status')).toHaveClass(/running/);
  await expect(page.locator('.termside .ws-nav-meta')).toContainText('2 / 5 个工作项 · 1 个 family');
  await expect(page.locator('.surface-card-title')).toHaveText('会话/闲聊');
  await expect(page.locator('.termidentity')).toContainText('webterminal · 闲聊');
  await expect(page.locator('.termres')).toBeVisible();
  await expect(page.locator('.termres')).toContainText('会话资源');
  await expect(page.locator('.termres')).toContainText('暂无关联资源');

  await page.locator('.termside .family-nav-root', { hasText: '普通 Card' }).click({ force: true });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'card-session');
  await expect(page.locator('.termside .session-nav-group')).not.toHaveClass(/current/);
  await page.locator('.termside .session-nav-group .family-nav-root').click({ force: true });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'chat-resident');
  expect(await page.locator('.termside .session-nav-group').getAttribute('data-card-id')).toBeNull();
});

test('idle resident chat stays ready and can restart on the current CLI', async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 1080 });
  await mount(page, {
    serverTerms: [{ sid: 'chat-resident', url: 'about:blank#chat' }],
    tabState: {
      sids: ['chat-resident'], active: 'chat-resident',
      tabs: [{ sid: 'chat-resident', kind: 'chat', agent: 'codex' }],
    },
  });
  await page.evaluate(async () => {
    await serverTerminalTabs();
    LIVE = { 'chat-resident': { status: 'idle', agent: 'codex' } };
    WORKBENCH.dispatch({ type: 'TABS_REPLACE', sids: ['chat-resident'], active: 'chat-resident' });
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    const modal = getTermModal();
    const chat = addTerm('chat-resident', 'about:blank#chat', true);
    chat.dataset.ready = '1';
    _revealTerm(modal);
    setActiveTerm('chat-resident');
  });

  const chat = page.locator('.termside .session-nav-group');
  await expect(chat).toHaveClass(/chat-ready/);
  await expect(chat).toHaveCSS('opacity', '1');
  await expect(chat).toContainText('待你输入');
  await chat.locator('.family-nav-root').hover();
  await expect(chat.locator('.ts-reload')).toBeVisible();
  await page.evaluate(() => { window.confirmBox = async () => true; });
  await chat.locator('.ts-reload').click();

  expect(await page.evaluate(() => window.__CHAT_REFRESH_CALLS)).toEqual(['codex']);
  expect(await page.evaluate(() => window.__REFRESH_CALLS)).toEqual([]);
  await expect(page.locator('iframe[data-sid="chat-resident"]')).toHaveAttribute('src', /refreshed-chat-resident/);
});

test('opening unread resident chat applies its durable acknowledgement immediately', async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 1080 });
  await mount(page, {
    serverTerms: [
      { sid: 'card-session', url: 'about:blank#card' },
      { sid: 'chat-resident', url: 'about:blank#chat' },
    ],
    tabState: {
      sids: ['card-session', 'chat-resident'], active: 'card-session',
      tabs: [
        { sid: 'card-session', kind: 'card', card_id: 'card::root', name: '普通 Card', agent: 'codex' },
        { sid: 'chat-resident', kind: 'chat', agent: 'codex' },
      ],
    },
    chatResponse: {
      url: 'about:blank#chat', sid: 'chat-resident', reused: true,
      status: 'needs_you', status_since: '2026-08-31T08:00:00Z', status_revision: 3,
    },
  });
  await page.evaluate(async () => {
    await loadData();
    const root = {
      id: 'card::root', name: '普通 Card', ws: 'stray', agent: 'codex',
      session: 'card-session', sessions: ['card-session'], band: 'idle', children: [],
    };
    DATA = { counts: {}, rows: [root], allRows: [root] };
    LIVE = { 'chat-resident': {
      status: 'done_unread', status_since: '2026-08-31T07:59:00Z', agent: 'codex',
    } };
    await serverTerminalTabs();
    WORKBENCH.dispatch({
      type: 'TABS_REPLACE', sids: ['card-session', 'chat-resident'], active: 'card-session',
    });
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    const modal = getTermModal();
    const card = addTerm('card-session', 'about:blank#card', true);
    card.dataset.ready = '1';
    _revealTerm(modal);
    setActiveTerm('card-session');
  });

  const chat = page.locator('.termside .session-nav-group');
  await expect(chat).toContainText('结果待查看');
  await chat.locator('.family-nav-root').click({ force: true });
  await expect(chat).toContainText('待你处理');
  await expect(chat.locator('.sic')).toHaveClass(/ndot/);
  expect(await page.evaluate(() => LIVE['chat-resident'].status)).toBe('needs_you');
});

test('a fresh Claude card routes its first prompt to the pre-minted sid, never the previous card', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'DD-048', url: 'about:blank#old' }],
    tabState: { sids: ['DD-048'], active: 'DD-048' },
    deferredRestore: true,
    newSessionResponse: {
      url: 'about:blank#fresh-claude',
      token: 'new-launch-only',
      sid: 'fresh-claude',
      agent: 'claude',
    },
  });
  await page.waitForFunction(() => typeof window.__RESOLVE_RESTORE === 'function');
  await page.evaluate(async () => {
    await window.startNewSession('/tmp', { agent: 'claude', name: 'fresh' });
  });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'fresh-claude');
  // The page-load restore for DD-048 finishes only after the new card is
  // active. Its late result must preserve the durable tab without attaching a
  // competing background xterm.
  await page.evaluate(() => window.__RESOLVE_RESTORE());
  await expect(page.locator('iframe[data-sid="DD-048"]')).toHaveCount(0);
  await expect(page.locator('.ttab[data-sid="DD-048"]')).toHaveCount(1);
  await expect(page.locator('iframe[data-sid="fresh-claude"]')).not.toHaveClass(/off/);
  await expect(page.locator('iframe[data-sid="new-launch-only"]')).toHaveCount(0);
  expect(await page.evaluate(() => WORKBENCH.tabs().active)).toBe('fresh-claude');
});

test('a fresh Codex card sends its deferred first task through the launch token', async ({ page }) => {
  await mount(page, {
    newSessionResponse: {
      url: 'about:blank#new-codex',
      token: 'new-codex',
      agent: 'codex',
      prompt_pending: true,
    },
  });

  await page.evaluate(async () => {
    await window.startNewSession('/tmp', {
      agent: 'codex', name: 'fresh', prompt: '完成这项任务',
    });
  });

  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'new-codex');
  expect(await page.evaluate(() => window.__SEND_CALLS)).toEqual([
    { sid: 'new-codex', text: '完成这项任务' },
  ]);
});

test('captured Codex sid stays active when its token iframe is reconciled', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'old-card', url: 'about:blank#old' }],
    tabState: { sids: ['old-card'], active: 'old-card' },
    newSessionResponse: {
      url: 'about:blank#new-fresh-token',
      token: 'new-fresh-token',
      agent: 'codex',
    },
  });
  await page.evaluate(async () => {
    await window.openTerminal(null, 'old-card');
    await window.startNewSession('/tmp', { agent: 'codex', name: 'fresh' });
    window.__SERVER_TERMS = [
      { sid: 'old-card', url: 'about:blank#old' },
      // Production keeps the launch-token ttyd route while the compatibility
      // identity changes to the captured rollout SID.
      { sid: 'fresh-sid', url: 'about:blank#/term/new-fresh-token/' },
    ];
    window.__TAB_STATE = {
      sids: ['old-card', 'fresh-sid'],
      active: 'fresh-sid',
    };
    await window.syncOpenTerminals();
  });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'fresh-sid');
  await expect(page.locator('iframe[data-sid="fresh-sid"]')).not.toHaveClass(/off/);
  await expect(page.locator('iframe[data-sid="old-card"]')).toHaveClass(/off/);
  expect(await page.evaluate(() => WORKBENCH.tabs().active)).toBe('fresh-sid');
});

test('blank Codex foreground survives authoritative tab changes until SessionStart rekeys it', async ({ page }) => {
  await mount(page, {
    serverTerms: [
      { sid: 'old-active', url: 'about:blank#old' },
      { sid: 'new-binding-token', url: 'about:blank#new-binding-token' },
    ],
    tabState: {
      sids: ['old-active', 'new-binding-token'],
      active: 'new-binding-token',
    },
    hash: '#surface=new-binding-token',
  });
  await page.waitForFunction(() => document.querySelector('#termModal')?.dataset.sid === 'new-binding-token');
  await page.waitForFunction(() => _surfaceRequestAckStamp > 0);

  await page.evaluate(async () => {
    // A different view/poll can publish an older bound Card while this Codex
    // launch still has only a token. The blank foreground must remain the input
    // owner until SessionStart supplies its real SID.
    window.__TAB_STATE = {
      sids: ['old-active', 'new-binding-token'],
      active: 'old-active',
    };
    await window.syncOpenTerminals();
    await window.syncOpenTerminals();
  });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'new-binding-token');
  expect(await page.evaluate(() => WORKBENCH.tabs().active)).toBe('new-binding-token');

  await page.evaluate(async () => {
    window.__SERVER_TERMS = [
      { sid: 'old-active', url: 'about:blank#old' },
      { sid: 'captured-sid', url: 'about:blank#/term/new-binding-token/' },
    ];
    window.__TAB_STATE = {
      sids: ['old-active', 'captured-sid'],
      active: 'old-active',
    };
    await window.syncOpenTerminals();
  });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'captured-sid');
  await expect.poll(() => page.evaluate(() => window.__TAB_STATE.active)).toBe('captured-sid');
  await page.waitForFunction(() => _surfaceRequestedSid === '');

  // Once the real SID command is acknowledged, normal cross-view authority is
  // restored; the binding lease must not become another permanent state owner.
  await page.evaluate(async () => {
    window.__TAB_STATE.active = 'old-active';
    await window.syncOpenTerminals();
  });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'old-active');
});

test('native surface keeps the explicitly clicked card active over persisted active state', async ({ page }) => {
  await mount(page, {
    serverTerms: [
      { sid: 'old-active', url: 'about:blank#old' },
      { sid: 'clicked-card', url: 'about:blank#clicked' },
    ],
    tabState: { sids: ['old-active', 'clicked-card'], active: 'old-active' },
    hash: '#surface=clicked-card',
  });
  await page.waitForFunction(() => document.querySelector('#termModal')?.dataset.sid === 'clicked-card', null, { timeout: 6000 });
  await page.evaluate(async () => { await window.syncOpenTerminals(); });
  expect(await page.$eval('#termModal', m => m.dataset.sid)).toBe('clicked-card');
  await expect(page.locator('iframe[data-sid="clicked-card"]')).not.toHaveClass(/off/);
});

test('an unacknowledged foreground click cannot flash or fall back to stale active state', async ({ page }) => {
  await mount(page, {
    serverTerms: [
      { sid: 'old-active', url: 'about:blank#old' },
      { sid: 'clicked-card', url: 'about:blank#clicked' },
    ],
    tabState: { sids: ['old-active', 'clicked-card'], active: 'old-active' },
  });
  await page.waitForFunction(() => document.querySelector('iframe[data-sid="old-active"]'));

  const observed = await page.evaluate(async () => {
    const baseFetch = window.fetch;
    window.fetch = (url, opts) => {
      const body = JSON.parse((opts && opts.body) || '{}');
      if (String(url).includes('/api/terminal-tabs')
          && body.action === 'open' && body.sid === 'clicked-card') {
        return new Promise(resolve => {
          window.__RESOLVE_CLICK_INTENT = () => {
            window.__TAB_STATE.active = 'clicked-card';
            resolve({
              ok: true,
              status: 200,
              json: () => Promise.resolve(window.__TAB_STATE),
            });
          };
        });
      }
      return baseFetch(url, opts);
    };

    await window.surfaceOpen('clicked-card');
    const modal = document.querySelector('#termModal');
    const changes = [];
    const observer = new MutationObserver(() => changes.push(modal.dataset.sid));
    observer.observe(modal, { attributes: true, attributeFilter: ['data-sid'] });
    await window.syncOpenTerminals();
    observer.disconnect();
    const result = {
      active: modal.dataset.sid,
      workbenchActive: WORKBENCH.tabs().active,
      changes,
    };
    window.__RESOLVE_CLICK_INTENT();
    await new Promise(resolve => setTimeout(resolve, 0));
    // Once serve has ordered the click, a genuinely newer command from another
    // surface must be allowed to close it; foreground protection is bounded to
    // the unacknowledged request rather than becoming a second authority.
    window.__TAB_STATE = { sids: ['old-active'], active: 'old-active' };
    window.__SERVER_TERMS = [{ sid: 'old-active', url: 'about:blank#old' }];
    await window.syncOpenTerminals();
    result.afterNewerClose = modal.dataset.sid;
    return result;
  });

  expect(observed.active).toBe('clicked-card');
  expect(observed.workbenchActive).toBe('clicked-card');
  expect(observed.changes).not.toContain('old-active');
  expect(observed.afterNewerClose).toBe('old-active');
});

test('a blank Codex tab can be closed before its first prompt and reopened from its card', async ({ page }) => {
  await mount(page, {
    serverTerms: [
      { sid: 'old-card', url: 'about:blank#old' },
      { sid: 'new-blank-token', url: 'about:blank#new-blank-token' },
    ],
    tabState: {
      sids: ['old-card', 'new-blank-token'],
      active: 'new-blank-token',
    },
  });
  await page.waitForFunction(() => document.querySelector('iframe[data-sid="new-blank-token"]'));

  await page.evaluate(async () => {
    await window.endTermOne(null, 'new-blank-token');
    window.__SERVER_TERMS = [{ sid: 'old-card', url: 'about:blank#old' }];
    await window.surfaceOpen('new-blank-token');
  });
  await expect.poll(() => page.evaluate(() => window.__TERMINAL_CALLS)).toContain('new-blank-token');

  await page.evaluate(async () => {
    window.__SERVER_TERMS = [
      { sid: 'old-card', url: 'about:blank#old' },
      { sid: 'new-blank-token', url: 'about:blank#reattached-blank-token' },
    ];
    await window.syncOpenTerminals();
    await window.syncOpenTerminals();
  });

  expect(await page.evaluate(() => window.__TAB_STATE)).toMatchObject({
    sids: expect.arrayContaining(['new-blank-token']),
    active: 'new-blank-token',
  });
  expect(await page.evaluate(() => WORKBENCH.tabs().active)).toBe('new-blank-token');
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'new-blank-token');
  await expect(page.locator('iframe[data-sid="new-blank-token"]')).toHaveCount(1);
  await expect(page.locator('iframe[data-sid="new-blank-token"]')).not.toHaveClass(/off/);
});

test('native surface shows the clicked tab immediately while terminal restore is still pending', async ({ page }) => {
  await mount(page, {
    hash: '#surface=slow-card',
    deferredRestore: true,
  });

  // The server has deliberately not answered /api/terminals yet. Navigation UI
  // must still exist now, instead of appearing only when the ttyd is ready.
  await expect(page.locator('#termModal')).toBeVisible();
  await expect(page.locator('.ttab.on')).toHaveAttribute('title', /slow-card/);
  await expect(page.locator('iframe[data-sid="slow-card"][data-pending]')).toHaveCount(1);
  await expect(page.locator('.term-loading')).toBeVisible();
  expect(await page.evaluate(() => typeof window.__RESOLVE_RESTORE)).toBe('function');

  await page.evaluate(() => window.__RESOLVE_RESTORE());
  await expect.poll(() => page.evaluate(() => window.__TERMINAL_CALLS)).toContain('slow-card');
});

test('native surface attaches a live ttyd before the durable tab queue finishes', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'live-card', url: 'about:blank#live' }],
    tabState: { sids: ['live-card'], active: 'live-card' },
    hash: '#surface=live-card',
    deferredTabs: true,
  });
  await page.waitForFunction(() => typeof window.__RESOLVE_TABS === 'function');
  await expect(page.locator('iframe[data-sid="live-card"]')).not.toHaveAttribute('data-pending', '1');
  await expect(page.locator('iframe[data-sid="live-card"]')).toHaveAttribute('src', 'about:blank#live');
  // Registry/iframe attachment is only phase 2. Keep the veil until xterm/tmux
  // produces actual content, so users never see an unexplained black gap.
  await expect(page.locator('.term-loading')).toBeVisible();
  await expect(page.locator('.term-loading .tl-sub')).toContainText('阶段 3/3');
  await page.waitForFunction(() => document.querySelector('iframe[data-sid="live-card"]')?.contentWindow?.location.hash==='#live');
  await page.evaluate(() => {
    const frame=document.querySelector('iframe[data-sid="live-card"]'),w=frame.contentWindow;
    w.term={rows:1,options:{},buffer:{active:{viewportY:0,length:1,getLine:()=>({translateToString:()=> 'prompt ready'})}}};
    // about:blank#live is a fragment-only navigation, so Chromium correctly
    // emits no load event. Real /term/<sid>/ navigation does; dispatch its
    // equivalent here to start bindTermFrame's readiness observer.
    frame.dispatchEvent(new Event('load'));
  });
  await expect(page.locator('iframe[data-sid="live-card"]')).toHaveAttribute('data-ready', '1');
  await expect(page.locator('.term-loading')).toBeHidden();
  expect(await page.evaluate(() => window.__TERMINAL_CALLS)).toEqual([]);
  await page.evaluate(() => window.__RESOLVE_TABS());
});

test('a cold foreground terminal starts before durable tab restore finishes', async ({ page }) => {
  await mount(page, {
    serverTerms: [],
    tabState: { sids: [], active: '' },
    deferredTabs: true,
    hash: '#surface=cold-card',
  });
  await expect.poll(() => page.evaluate(() => window.__TERMINAL_CALLS)).toContain('cold-card');
  // The restore request is intentionally unresolved: terminal startup must not
  // be downstream of navigation persistence from another window.
  expect(await page.evaluate(() => typeof window.__RESOLVE_TABS)).toBe('function');
});

test('a refused newborn ttyd is a retryable transport error, not a terminal frame', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'new-refused', url: 'about:blank#refused' }],
    tabState: { sids: ['new-refused'], active: 'new-refused' },
    hash: '#surface=new-refused',
  });
  await page.waitForFunction(() => document.querySelector('iframe[data-sid="new-refused"]'));
  await page.evaluate(() => {
    const frame = document.querySelector('iframe[data-sid="new-refused"]');
    frame.contentDocument.body.textContent =
      '{"error": "terminal connect failed: [Errno 61] Connection refused"}';
    frame.dispatchEvent(new Event('load'));
  });

  await expect(page.locator('iframe[data-sid="new-refused"]')).toHaveCount(0);
  await expect(page.locator('.term-loading')).toHaveClass(/is-error/);
  await expect(page.locator('.term-loading .tl-msg')).toContainText('新会话终端未能启动');
  await expect(page.locator('.term-loading .tl-action')).toBeVisible();
  expect(await page.evaluate(() => WORKBENCH.tabs().sids)).toContain('new-refused');
});

test('fresh Opt 1 keeps background tabs cold after the requested terminal paints', async ({ page }) => {
  await mount(page, {
    serverTerms: [
      { sid: 'visible-card', url: 'about:blank#visible' },
      { sid: 'background-card', url: 'about:blank#background' },
    ],
    tabState: { sids: ['visible-card', 'background-card'], active: 'visible-card' },
    hash: '#surface=visible-card',
  });
  await page.waitForFunction(() => document.querySelector('iframe[data-sid="visible-card"]')?.contentWindow?.location.hash==='#visible');
  // Initial loadData, prewarm and terminal sync may all run while the visible
  // card is cold. None may create the competing background tmux client yet.
  await page.waitForTimeout(800);
  await expect(page.locator('iframe[data-sid="background-card"]')).toHaveCount(0);
  await page.evaluate(() => {
    const frame=document.querySelector('iframe[data-sid="visible-card"]');
    frame.contentWindow.term={rows:1,options:{},buffer:{active:{viewportY:0,length:1,getLine:()=>({translateToString:()=> 'visible first frame'})}}};
    frame.dispatchEvent(new Event('load'));
  });
  await expect(page.locator('iframe[data-sid="visible-card"]')).toHaveAttribute('data-ready', '1');
  await page.waitForTimeout(400);
  await expect(page.locator('iframe[data-sid="background-card"]')).toHaveCount(0);
  await expect(page.locator('.ttab[data-sid="background-card"]')).toHaveClass(/cold/);
});

test('every explicitly opened terminal stays warm while cold startup remains lazy', async ({ page }) => {
  const terms = ['c1', 'c2', 'c3', 'c4'].map(sid => ({ sid, url: `about:blank#${sid}` }));
  await mount(page, {
    serverTerms: terms,
    tabState: { sids: terms.map(t => t.sid), active: 'c1' },
    activeSeed: 'c1',
  });
  await page.waitForFunction(() => document.querySelector('iframe[data-sid="c1"]'));
  for (const sid of ['c2', 'c3', 'c4']) {
    await page.evaluate(async value => { await window.openTerminal(null, value); }, sid);
  }
  await expect(page.locator('#termModal .termstack iframe')).toHaveCount(4);
  expect(await page.$$eval('#termModal .ttab', els => els.map(t => t.dataset.sid))).toEqual(['c1', 'c2', 'c3', 'c4']);
  await expect(page.locator('.ttab[data-sid="c4"]')).toHaveClass(/on/);

  const preserved = await page.evaluate(async () => {
    const before = new Map([...document.querySelectorAll('#termModal .termstack iframe')]
      .map(frame => [frame.dataset.sid, frame]));
    for (const sid of ['c1', 'c2', 'c3', 'c4', 'c1']) await window.openTerminal(null, sid);
    await window.syncOpenTerminals();
    return [...before].every(([sid, frame]) =>
      document.querySelector(`#termModal .termstack iframe[data-sid="${sid}"]`) === frame);
  });
  expect(preserved).toBe(true);
  await expect(page.locator('#termModal .termstack iframe')).toHaveCount(4);
  await expect(page.locator('.term-loading')).toBeHidden();
});

test('clicking a card already rendered in Opt 1 is a pure activation with no loading flash', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'live-card', url: 'about:blank#live' }],
    tabState: { sids: ['live-card'], active: 'live-card' },
    hash: '#surface=live-card',
  });
  await page.waitForFunction(() => document.querySelector('iframe[data-sid="live-card"]')?.contentWindow?.location.hash==='#live');
  await page.evaluate(() => {
    const frame=document.querySelector('iframe[data-sid="live-card"]');
    frame.contentWindow.term={rows:1,options:{},buffer:{active:{viewportY:0,length:1,getLine:()=>({translateToString:()=> 'already painted'})}}};
    frame.dispatchEvent(new Event('load'));
    window.__LIVE_FRAME=frame;
  });
  await expect(page.locator('iframe[data-sid="live-card"]')).toHaveAttribute('data-ready', '1');
  await expect(page.locator('.term-loading')).toBeHidden();
  await page.evaluate(async () => { await window.surfaceOpen('live-card'); });
  expect(await page.evaluate(() => document.querySelector('iframe[data-sid="live-card"]')===window.__LIVE_FRAME)).toBe(true);
  await expect(page.locator('.term-loading')).toBeHidden();
  expect(await page.evaluate(() => window.__TERMINAL_CALLS)).toEqual([]);
});

test('native workbench owns its dim backdrop and backdrop click always dismisses it', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'card-A', url: 'about:blank#A' }],
    activeSeed: 'card-A',
    hash: '#surface=card-A',
    nativeSurface: true,
  });
  await page.waitForFunction(() => document.querySelector('#termModal')?.dataset.sid === 'card-A', null, { timeout: 6000 });
  const background = await page.locator('#termModal').evaluate(el => getComputedStyle(el).backgroundColor);
  expect(background).not.toBe('rgba(0, 0, 0, 0)');
  await page.mouse.click(2, 2);
  await expect.poll(() => page.evaluate(() => window.__NATIVE_CALLS.some(x => x.cmd === 'peek_work_surface'))).toBe(true);
});

test('clicking either complete workbench rail and webterminal content never dismisses Opt 1', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'card-A', url: 'about:blank#A' }],
    activeSeed: 'card-A',
    hash: '#surface=card-A',
    nativeSurface: true,
  });
  await page.waitForFunction(() => document.querySelector('#termModal')?.dataset.sid === 'card-A', null, { timeout: 6000 });
  await page.evaluate(() => {
    const left=document.querySelector('.termside');left.hidden=false;left.innerHTML='<div class="tside-context">family header</div>';
    const right=document.querySelector('.termres');right.hidden=false;right.innerHTML='<div class="reader-rail-head">rail header</div>';
  });
  await page.locator('.termidentity').click();
  await page.locator('.termidentity').click();
  await page.evaluate(() => {
    const left=document.querySelector('.termside'),right=document.querySelector('.termres');
    left.hidden=false;left.innerHTML='<div class="tside-context">family header</div>';
    right.hidden=false;right.innerHTML='<div class="reader-rail-head">rail header</div>';
    // The dismissal listener is capture-phase mousedown. Dispatch the complete
    // click sequence against both the container background and its header so a
    // bubble-only click test cannot accidentally miss this regression.
    for(const target of [
      left,
      left.querySelector('.tside-context'),
      right,
      right.querySelector('.reader-rail-head'),
      ...['resource-notifications','ri-panel'].map(className=>{const el=document.createElement('section');el.className=className;document.getElementById('termModal').append(el);return el;}),
    ]) for(const type of ['pointerdown','mousedown','mouseup','click'])
      target.dispatchEvent(new MouseEvent(type,{bubbles:true}));
  });
  await page.evaluate(() => {
    const frame=document.querySelector('iframe[data-sid="card-A"]');
    frame?.dispatchEvent(new MouseEvent('mousedown',{bubbles:true}));
    frame?.dispatchEvent(new MouseEvent('click',{bubbles:true}));
  });
  expect(await page.evaluate(() => window.__NATIVE_CALLS.filter(x => x.cmd === 'peek_work_surface'))).toEqual([]);
  await expect(page.locator('#termModal')).toBeVisible();
});

test('clicking the generated-image preview closes only the lightbox, not Opt 1', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'card-A', url: 'about:blank#A' }],
    activeSeed: 'card-A',
    hash: '#surface=card-A',
    nativeSurface: true,
  });
  await page.waitForFunction(() => document.querySelector('#termModal')?.dataset.sid === 'card-A', null, { timeout: 6000 });
  await page.evaluate(() => {
    const lightbox=document.querySelector('.shotbox');
    lightbox.innerHTML='<img alt="generated preview" src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==">';
    lightbox.hidden=false;
  });
  await page.locator('.shotbox img').click();
  await expect(page.locator('.shotbox')).toBeHidden();
  expect(await page.evaluate(() => window.__NATIVE_CALLS.filter(x => x.cmd === 'peek_work_surface'))).toEqual([]);
  await expect(page.locator('#termModal')).toBeVisible();
});

test('generated-image filmstrip uses stable cached thumbnails and loads originals on demand', async ({ page }) => {
  let releaseImages;
  const imageGate = new Promise(resolve => { releaseImages = resolve; });
  await page.route('**/*', async route => {
    if (!route.request().url().includes('/api/artifact?')) return route.continue();
    await imageGate;
    return route.fulfill({
      status: 200,
      contentType: 'image/gif',
      body: Buffer.from('R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==', 'base64'),
    });
  });
  await mount(page, {
    serverTerms: [{ sid: 'runtime-sid', url: 'about:blank#A' }],
    activeSeed: 'runtime-sid',
  });
  await page.evaluate(() => {
    const baseFetch = window.fetch;
    TERMINAL_CARD_META.set('runtime-sid',{card_id:'card::stable'});
    window.fetch = (url, options) => String(url).includes('/api/sent-files?')
      ? (window.__SENT_FILES_URL=String(url),Promise.resolve({ ok: true, json: () => Promise.resolve({ card_id:'card::stable', sent_files: [{
          caption: 'generated',
          source_sid: 'durable-conversation-sid',
          paths: ['/tmp/one.png', '/tmp/two.png'],
          revisions: { '/tmp/one.png': 'rev-one', '/tmp/two.png': 'rev-two' },
        }] }) }))
      : baseFetch(url, options);
    const modal = getTermModal();
    modal.dataset.sid = 'runtime-sid';
    renderTermShots('runtime-sid', true);
  });

  const shots = page.locator('.termshots .ts-shot');
  await expect(shots).toHaveCount(2);
  expect(await page.evaluate(() => window.__SENT_FILES_URL)).toContain('card_id=card%3A%3Astable');
  await expect(page.locator('.termshots .ts-lbl')).toContainText('本卡产出');
  const pending = await shots.evaluateAll(nodes => nodes.map(node => ({
    width: node.getBoundingClientRect().width,
    ready: node.classList.contains('ready'),
    src: node.querySelector('img').getAttribute('src'),
  })));
  expect(pending.map(item => item.width)).toEqual([92, 92]);
  expect(pending.every(item => !item.ready)).toBe(true);
  expect(pending[0].src).toContain('sid=durable-conversation-sid');
  expect(pending[0].src).toContain('v=rev-one');
  expect(pending[0].src).toContain('thumb=1');

  releaseImages();
  await expect(shots.filter({ has: page.locator('img') })).toHaveCount(2);
  await expect.poll(() => shots.evaluateAll(nodes => nodes.filter(node => node.classList.contains('ready')).length)).toBe(2);
  await shots.first().click();
  const original = await page.locator('.shotbox img').getAttribute('src');
  expect(original).toContain('sid=durable-conversation-sid');
  expect(original).toContain('v=rev-one');
  expect(original).not.toContain('thumb=1');
});

test('workbench shortcuts switch warm terminals from inside their input without reordering tabs', async ({ page }) => {
  await mount(page, {
    serverTerms: ['card-A', 'card-B', 'card-C'].map(sid => ({ sid, url: 'about:blank#' + sid })),
    tabState: { sids: ['card-A', 'card-B', 'card-C'], active: 'card-A' },
    hash: '#surface=card-A', nativeSurface: true,
  });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'card-A');
  await page.evaluate(async () => {
    await openTerminal(null, 'card-B');
    await openTerminal(null, 'card-C');
    window.__SHORTCUT_FRAMES = [...document.querySelectorAll('.termstack iframe')];
    for (const frame of window.__SHORTCUT_FRAMES) frame.srcdoc = '<textarea class="xterm-helper-textarea"></textarea>';
  });
  await page.waitForFunction(() => window.__SHORTCUT_FRAMES.every(frame => frame.contentDocument?.readyState === 'complete' && frame.contentDocument.querySelector('textarea')));
  await page.evaluate(() => {
    window.__SHORTCUT_LEAKS = [];
    for (const frame of window.__SHORTCUT_FRAMES) {
      frame.contentDocument.addEventListener('keydown', event => {
        if (['Tab', 'ArrowRight', 'ArrowLeft'].includes(event.key)) window.__SHORTCUT_LEAKS.push(event.key);
      });
    }
  });
  for (const [from, shortcut, to] of [
    ['card-C', 'Control+Tab', 'card-B'],
    ['card-B', 'Control+Tab', 'card-C'],
    ['card-C', 'Meta+Alt+ArrowRight', 'card-A'],
    ['card-A', 'Meta+Alt+ArrowRight', 'card-B'],
    ['card-B', 'Meta+Alt+ArrowRight', 'card-C'],
    ['card-C', 'Meta+Alt+ArrowLeft', 'card-B'],
  ]) {
    await page.frameLocator(`iframe[data-sid="${from}"]`).locator('textarea').press(shortcut);
    await expect(page.locator('#termModal')).toHaveAttribute('data-sid', to);
    expect(await page.frameLocator(`iframe[data-sid="${to}"]`).locator('textarea').evaluate(input => input === input.ownerDocument.activeElement)).toBe(true);
  }
  expect(await page.evaluate(() => window.__SHORTCUT_LEAKS)).toEqual([]);
  expect(await page.evaluate(() => WORKBENCH.tabs().sids)).toEqual(['card-A', 'card-B', 'card-C']);
  expect(await page.evaluate(() => window.__SHORTCUT_FRAMES.every(frame => frame.isConnected && document.querySelector(`iframe[data-sid="${frame.dataset.sid}"]`) === frame))).toBe(true);
});

test('workbench shortcuts leave IME, ordinary fields and hidden frames alone', async ({ page }) => {
  await mount(page, {
    serverTerms: ['card-A', 'card-B'].map(sid => ({ sid, url: 'about:blank#' + sid })),
    tabState: { sids: ['card-A', 'card-B'], active: 'card-A' },
    hash: '#surface=card-A', nativeSurface: true,
  });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'card-A');
  await page.evaluate(async () => {
    await openTerminal(null, 'card-B');
    document.querySelector('iframe[data-sid="card-B"]').srcdoc = '<textarea class="xterm-helper-textarea"></textarea>';
  });
  await expect(page.frameLocator('iframe[data-sid="card-B"]').locator('textarea')).toHaveCount(1);
  const ignored = await page.evaluate(() => {
    const active = document.querySelector('iframe[data-sid="card-B"]').contentDocument;
    const input = active.querySelector('textarea');
    const send = (target, options = {}) => target.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', ctrlKey: true, bubbles: true, cancelable: true, ...options }));
    const result = [send(input, { isComposing: true }), send(input, { keyCode: 229 }), send(input, { key: 'c' })];
    for (const options of [
      { key: 'PageDown' },
      { key: 'ArrowRight' },
      { key: 'ArrowRight', ctrlKey: false, metaKey: true },
      { key: 'ArrowRight', ctrlKey: false, altKey: true },
      { key: 'ArrowRight', ctrlKey: false, metaKey: true, altKey: true, shiftKey: true },
      { key: 'ArrowRight', ctrlKey: false, metaKey: true, altKey: true, isComposing: true },
    ]) result.push(send(input, options));
    beginImeComposition();
    result.push(send(input));
    endImeComposition();
    result.push(send(document.querySelector('iframe[data-sid="card-A"]').contentDocument.body));
    const field = document.createElement('input');document.body.appendChild(field);
    result.push(send(field));field.remove();
    return result;
  });
  expect(ignored).toEqual(Array(12).fill(true));
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'card-B');
  // The first header button can be the hidden reply marker. Focus a visible
  // control so the next key belongs to the parent, not the now-hidden iframe.
  await page.locator('.termhead .term-image-btn').focus();
  await page.keyboard.press('Control+Tab');
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'card-A');
  await page.locator('.termhead .term-image-btn').focus();
  await page.keyboard.press('Meta+Alt+ArrowRight');
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'card-B');
});

test('reopening a reused Opt 1 surface restores the xterm input target', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'card-A', url: 'about:blank#A' }],
    activeSeed: 'card-A',
    hash: '#surface=card-A',
    nativeSurface: true,
  });
  await page.waitForFunction(() => document.querySelector('#termModal')?.dataset.sid === 'card-A', null, { timeout: 6000 });
  await page.evaluate(() => {
    const m=document.querySelector('#termModal'),f=m.querySelector('iframe[data-sid="card-A"]');
    f.contentDocument.body.innerHTML='<textarea class="xterm-helper-textarea"></textarea>';
    const ta=f.contentDocument.querySelector('textarea');
    window.__IME_REBIND={focus:0,blur:0};
    ta.addEventListener('focus',()=>window.__IME_REBIND.focus++);
    ta.addEventListener('blur',()=>window.__IME_REBIND.blur++);
    // Reproduce the real WKWebView failure: orderOut drops AppKit's native text
    // input client, but DOM focus remains stale on the helper textarea.
    ta.focus();m.style.display='none';m.style.display='';
    window.restoreWorkSurfaceFocus();
  });
  await expect.poll(() => page.evaluate(() => {
    const f=document.querySelector('iframe[data-sid="card-A"]');
    return f.contentDocument.activeElement?.classList.contains('xterm-helper-textarea');
  })).toBe(true);
  await expect.poll(() => page.evaluate(() => window.__IME_REBIND)).toEqual({focus:2,blur:1});
  await page.waitForTimeout(1300);
  expect(await page.evaluate(() => window.__IME_REBIND)).toEqual({focus:2,blur:1});
});

test('a late Tauri bridge still installs the native input handshake', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'card-A', url: 'about:blank#A' }],
    activeSeed: 'card-A',
    hash: '#surface=card-A',
  });
  await page.evaluate(() => {
    window.__NATIVE_CALLS=[];window.__NATIVE_EVENTS={};
    window.__TAURI__={
      core:{invoke:(cmd,args)=>{window.__NATIVE_CALLS.push({cmd,args});return Promise.resolve();}},
      event:{listen:(name,fn)=>{window.__NATIVE_EVENTS[name]=fn;return Promise.resolve(()=>{});}},
    };
  });
  await expect.poll(() => page.evaluate(() => window.__NATIVE_CALLS.map(x=>x.cmd))).toContain('request_work_surface_input');
  await expect(page.locator('html')).toHaveClass(/surface-host/);
  await expect(page.locator('body')).not.toHaveClass(/board-surface-mode/);
});

test('native input generations reject stale focus and defer during IME composition', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'card-A', url: 'about:blank#A' }],
    activeSeed: 'card-A',
    hash: '#surface=card-A',
    nativeSurface: true,
  });
  await page.waitForFunction(() => document.querySelector('#termModal')?.dataset.sid === 'card-A', null, { timeout: 6000 });
  await page.evaluate(async () => {
    const f=document.querySelector('iframe[data-sid="card-A"]'),d=f.contentDocument;
    d.body.innerHTML='<textarea class="xterm-helper-textarea"></textarea><input id="other">';
    const ta=d.querySelector('textarea'),other=d.querySelector('#other');
    window.__COMPOSITION_FOCUS={focus:0,blur:0};
    ta.addEventListener('focus',()=>window.__COMPOSITION_FOCUS.focus++);
    ta.addEventListener('blur',()=>window.__COMPOSITION_FOCUS.blur++);
    ta.focus();
    onWorkSurfaceInputReady({payload:{generation:5}});
    await new Promise(resolve=>setTimeout(resolve,0));
    other.focus();
    onWorkSurfaceInputReady({payload:{generation:4}});
    await new Promise(resolve=>setTimeout(resolve,0));
    window.__STALE_INPUT_TARGET=d.activeElement.id;
    ta.focus();
    beginImeComposition();
    const before={...window.__COMPOSITION_FOCUS};
    onWorkSurfaceInputReady({payload:{generation:5}});
    await new Promise(resolve=>setTimeout(resolve,0));
    window.__COMPOSING_DID_NOT_REFOCUS=JSON.stringify(before)===JSON.stringify(window.__COMPOSITION_FOCUS);
    endImeComposition();
  });
  expect(await page.evaluate(() => window.__STALE_INPUT_TARGET)).toBe('other');
  expect(await page.evaluate(() => window.__COMPOSING_DID_NOT_REFOCUS)).toBe(true);
  await expect.poll(() => page.evaluate(() => {
    const f=document.querySelector('iframe[data-sid="card-A"]');
    return f.contentDocument.activeElement?.className;
  })).toContain('xterm-helper-textarea');
});

test('surface parent never consumes terminal-shaped dashboard shortcuts', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'card-A', url: 'about:blank#A' }],
    activeSeed: 'card-A',
    hash: '#surface=card-A',
    nativeSurface: true,
  });
  await page.waitForFunction(() => document.querySelector('#termModal')?.dataset.sid === 'card-A', null, { timeout: 6000 });
  const result=await page.evaluate(() => {
    const events=['1','2','3','n','r','c','t','?'].map(key=>{
      const event=new KeyboardEvent('keydown',{key,bubbles:true,cancelable:true});
      document.body.dispatchEvent(event);
      return {key,prevented:event.defaultPrevented};
    });
    return {events,newSessionDialog:!!document.getElementById('nsDlg')};
  });
  expect(result.newSessionDialog).toBe(false);
  expect(result.events.every(event => event.prevented === false)).toBe(true);
});

test('a new Opt 1 generation clears composition state stranded by panel hide', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'card-A', url: 'about:blank#A' }],
    activeSeed: 'card-A',
    hash: '#surface=card-A',
    nativeSurface: true,
  });
  await page.waitForFunction(() => document.querySelector('#termModal')?.dataset.sid === 'card-A', null, { timeout: 6000 });
  await page.evaluate(async () => {
    const f=document.querySelector('iframe[data-sid="card-A"]'),d=f.contentDocument;
    d.body.innerHTML='<textarea class="xterm-helper-textarea"></textarea><input id="other">';
    const ta=d.querySelector('textarea'),other=d.querySelector('#other');
    onWorkSurfaceInputReady({payload:{generation:5}});
    await new Promise(resolve=>setTimeout(resolve,0));
    beginImeComposition();other.focus();
    // Hiding the native panel can strand this flag because compositionend is
    // never delivered. Generation 6 represents the next explicit summon.
    onWorkSurfaceInputReady({payload:{generation:6}});
  });
  await expect.poll(() => page.evaluate(() => {
    const f=document.querySelector('iframe[data-sid="card-A"]');
    return f.contentDocument.activeElement?.className;
  })).toContain('xterm-helper-textarea');
});

test('card refresh keeps the tab but replaces its terminal from latest transcript', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'child-card', url: 'about:blank#stale' }],
    tabState: { sids: ['child-card'], active: 'child-card' },
  });
  await page.waitForFunction(() => document.querySelector('iframe[data-sid="child-card"]'));
  await page.evaluate(async () => { window.confirmBox = async () => true; await window.refreshCardSession(null, 'child-card', '子卡'); });
  expect(await page.evaluate(() => window.__REFRESH_CALLS)).toEqual(['child-card']);
  await expect(page.locator('iframe[data-sid="child-card"]')).toHaveAttribute('src', /refreshed-child-card/);
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('strayOpenTerms')).sids)).toContain('child-card');
  await expect(page.locator('.ttab.on')).toHaveAttribute('title', /child-card/);
});

test('adapter refresh preserves the tab and replaces only its ttyd view', async ({ page }) => {
  await mount(page, {
    serverTerms: [{ sid: 'child-card', url: 'about:blank#stale' }],
    tabState: { sids: ['child-card'], active: 'child-card' },
  });
  await page.waitForFunction(() => document.querySelector('iframe[data-sid="child-card"]'));
  await page.evaluate(async () => {
    window.confirmBox = async () => true;
    await window.refreshTerminalAdapter(null);
  });
  expect(await page.evaluate(() => window.__ADAPTER_REFRESH_CALLS)).toEqual(['child-card']);
  await expect(page.locator('iframe[data-sid="child-card"]')).toHaveAttribute('src', /adapter-child-card/);
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('strayOpenTerms')).sids)).toEqual(['child-card']);
  await expect(page.locator('.ttab.on')).toHaveAttribute('title', /child-card/);
});

test('local reader documents are cached independently across A → B → A', async ({ page }) => {
  await mount(page, { hash: '#surface=reader-card' });
  await page.evaluate(() => {
    const originalFetch=window.fetch;window.__CONTENT_CALLS=[];
    window.fetch=(url,opts)=>{const u=String(url);if(u.includes('/api/reader/content')){const rid=new URL(u).searchParams.get('rid');window.__CONTENT_CALLS.push(rid);return new Promise(resolve=>setTimeout(()=>resolve({ok:true,json:()=>Promise.resolve({text:rid==='doc-a'?'alpha cached':'beta cached',mtime:1})}),80));}return originalFetch(url,opts);};
    DATA.rows=DATA.allRows=[{id:'card::reader-card',session:'reader-card',sessions:['reader-card'],name:'Reader'}];
    const m=getTermModal();m.dataset.sid='reader-card';document.body.classList.add('surface-mode');WORKBENCH.dispatch({type:'TAB_OPEN',sid:'reader-card'});
    READER_ITEMS['doc-a']={id:'doc-a',card_id:'card::reader-card',type:'file',kind:'text',title:'A'};
    READER_ITEMS['doc-b']={id:'doc-b',card_id:'card::reader-card',type:'file',kind:'text',title:'B'};
    openReaderResource('doc-a');
  });
  await expect(page.locator('.readerbody')).toContainText('alpha cached');
  await page.evaluate(() => openReaderResource('doc-b'));
  await expect(page.locator('.readerbody')).toContainText('beta cached');
  await page.evaluate(() => openReaderResource('doc-a'));
  await expect(page.locator('.readerbody')).toContainText('alpha cached');
  expect(await page.evaluate(() => window.__CONTENT_CALLS)).toEqual(['doc-a','doc-b']);
});

test('per-card loading elapsed time survives switching A → B → A', async ({ page }) => {
  await mount(page);
  const elapsed=await page.evaluate(() => {
    const m=getTermModal();document.body.classList.add('surface-mode');
    addPendingTerm('wait-a');setActiveTerm('wait-a');showTermLoading('A','phase','wait-a');
    _termLoadingStates.get('wait-a').started=performance.now()-5200;
    addPendingTerm('wait-b');setActiveTerm('wait-b');showTermLoading('B','phase','wait-b');
    setActiveTerm('wait-a');
    return m.querySelector('.tl-sub').textContent;
  });
  expect(Number.parseFloat(elapsed.match(/([\d.]+)s/)?.[1]||'0')).toBeGreaterThan(5);
});

test('reader focus occupies the complete terminal work area', async ({ page }) => {
  await mount(page, { hash: '#surface=reader-card' });
  const geometry=await page.evaluate(() => {
    DATA.rows=DATA.allRows=[{id:'card::reader-card',session:'reader-card',sessions:['reader-card'],name:'Reader'}];
    const m=getTermModal();m.dataset.sid='reader-card';document.body.classList.add('surface-mode');WORKBENCH.dispatch({type:'TAB_OPEN',sid:'reader-card'});
    READER_ITEMS['doc-focus']={id:'doc-focus',card_id:'card::reader-card',type:'file',kind:'text',title:'Focus'};
    READER_CONTENT.set('doc-focus',{html:'<pre>focus content</pre>',mtime:1});openReaderResource('doc-focus');toggleReaderFocus();
    const work=m.querySelector('.termwork').getBoundingClientRect(),pane=m.querySelector('.readerpane').getBoundingClientRect();
    return {ratio:pane.width/work.width,stack:getComputedStyle(m.querySelector('.termstack')).display};
  });
  expect(geometry.ratio).toBeGreaterThan(.98);
  expect(geometry.stack).toBe('none');
});

test('switching already-open terminal tabs reuses cached resource rails', async ({ page }) => {
  await mount(page);
  const requests=await page.evaluate(() => {
    const originalFetch=window.fetch;window.__RESOURCE_CALLS=0;
    window.fetch=(url,opts)=>{if(String(url).includes('/api/reader/resources'))window.__RESOURCE_CALLS++;return originalFetch(url,opts);};
    DATA.rows=DATA.allRows=[
      {id:'card::a',session:'card-a',sessions:['card-a'],name:'A'},
      {id:'card::b',session:'card-b',sessions:['card-b'],name:'B'},
    ];
    for(const row of DATA.rows)READER_CARDS[row.id]={loaded:true,resources:[],inputSignature:readerInputSignature(row)};
    READER_HTML['card::a']='<div class="reader-rail-scroll">A rail</div>';READER_HTML['card::b']='<div class="reader-rail-scroll">B rail</div>';
    const m=getTermModal();document.body.classList.add('surface-mode');m.style.display='flex';
    setActiveTerm('card-a');setActiveTerm('card-b');setActiveTerm('card-a');
    return window.__RESOURCE_CALLS;
  });
  expect(requests).toBe(0);
  await expect(page.locator('.termres')).toContainText('A rail');
});

test('auxiliary fork tabs share one Card and keep terminal input on the selected conversation', async ({page}) => {
  await page.setViewportSize({width:1500,height:1000});
  await mount(page, {serverTerms:[{sid:'fork-main',url:'about:blank#main'}],tabState:{sids:['fork-main'],active:'fork-main'}});
  await page.evaluate(() => {
    MINDMAP={workspaces:[{name:'fixture',initiatives:[{id:'fork-owner',name:'Fork owner',agent:'codex',sessions:['fork-main'],current_session_id:'fork-main',current_conversation_id:'conversation-main',generation:1,work_state:'active',agent_activity:'needs_user'}]}]};buildRows();
    const original=window.fetch;let sessions=[],selected='';window.__FORK_CALLS=[];
    window.fetch=(url,opts)=>{
      if(!String(url).includes('/api/fork-sessions'))return original(url,opts);
      const body=JSON.parse(opts.body);window.__FORK_CALLS.push(body);
      if(body.action==='create'){sessions=[{id:'fork-fixture',name:'分叉 1',phase:'needs_user'}];selected='fork-fixture';}
      if(body.action==='select'||body.action==='open')selected=body.fork_id;
      return Promise.resolve({ok:true,json:async()=>({card_id:'fork-owner',sessions,selected,fork_id:body.action==='create'?'fork-fixture':body.fork_id,url:['create','open','attach'].includes(body.action)?'about:blank#fork':undefined})});
    };
    const m=getTermModal();enterBoardSurface('fork-main');_revealTerm(m);
    addTerm('fork-main','about:blank#main',true);setActiveTerm('fork-main');
  });
  await page.getByRole('button',{name:'＋ fork'}).click();
  await expect(page.locator('.fork-tabs')).toBeVisible();
  await expect(page.locator('iframe[data-fork="fork-fixture"]')).toBeVisible();
  await page.evaluate(() => {
    const f=activeTerminalFrame();f.contentDocument.body.innerHTML='<textarea class="xterm-helper-textarea"></textarea>';
    f.dataset.ready='1';StrayForkUI.present(true);
  });
  await expect.poll(()=>page.evaluate(()=>activeTerminalFrame().contentDocument.activeElement?.tagName)).toBe('TEXTAREA');
  expect(await page.evaluate(()=>({tabs:WORKBENCH.tabs().sids,active:WORKBENCH.tabs().active,card:document.getElementById('termModal').dataset.sid,frame:activeTerminalFrame().dataset.sid})))
    .toEqual({tabs:['fork-main'],active:'fork-main',card:'fork-main',frame:'fork-fixture'});
  await page.getByRole('button',{name:'主会话',exact:true}).click();
  await expect(page.locator('iframe[data-fork="fork-fixture"]')).toHaveClass(/off/);
  expect(await page.evaluate(()=>activeTerminalFrame().dataset.sid)).toBe('fork-main');
  expect(await page.evaluate(()=>window.__FORK_CALLS.some(x=>x.action==='end'))).toBe(false);
  expect(await page.evaluate(()=>window.__FORK_CALLS.find(x=>x.action==='create'))).toMatchObject({card_id:'fork-owner',conversation_id:'conversation-main',generation:1,fork_id:''});
});

test('global settings choose the default command for new Cards and retain phone access', async ({page}) => {
  await mount(page);
  await page.evaluate(() => {
    const original = window.fetch;
    window.__CARD_COMMAND_SAVES = [];
    let command = 'codex';
    window.fetch = (url, opts) => {
      if (!String(url).includes('/api/card-command')) return original(url, opts);
      if (opts?.method === 'POST') {
        command = JSON.parse(opts.body).command;
        window.__CARD_COMMAND_SAVES.push(command);
      }
      return Promise.resolve({ok:true,json:async()=>({command,available:{claude:true,codex:true,'codex-home':true}})});
    };
  });
  await page.getByRole('button', {name:'全局设置'}).click();
  await expect(page.locator('#settingsCard')).toBeVisible();
  await page.getByRole('button', {name:'codex-home'}).click();
  await expect(page.getByRole('button', {name:'codex-home'})).toHaveAttribute('aria-pressed','true');
  expect(await page.evaluate(()=>window.__CARD_COMMAND_SAVES)).toEqual(['codex-home']);
  await page.getByRole('tab', {name:'手机访问'}).click();
  await expect(page.locator('#settingsPhone .lh')).toBeVisible();
  await expect(page.locator('#settingsCard')).toBeHidden();
});

test('new-task command defaults to the global setting and can be changed per Card', async ({page}) => {
  await mount(page);
  await page.evaluate(() => {
    AGENTS = {available:['claude','codex'], default:'codex',
      available_commands:['claude','codex','codex-home'], default_command:'codex-home'};
    window.__NEW_CARD_CHOICES = [];
    startNewSession = (_cwd, opts) => {window.__NEW_CARD_CHOICES.push(opts.command);};
    newSession();
  });
  await expect(page.locator('#nsCommand')).toHaveValue('codex-home');
  await page.locator('#nsCommand').selectOption('codex');
  await page.locator('#nsGo').click();
  expect(await page.evaluate(() => window.__NEW_CARD_CHOICES)).toEqual(['codex']);
});

test('main and fork tabs show independent activity while the Card uses the server aggregate', async ({page}) => {
  await page.setViewportSize({width:1500,height:1000});
  await mount(page,{serverTerms:[{sid:'fork-main',url:'about:blank#main'}],tabState:{sids:['fork-main'],active:'fork-main'}});
  await page.evaluate(()=>{
    MINDMAP={workspaces:[{name:'fixture',initiatives:[{id:'fork-owner',name:'Fork owner',agent:'codex',sessions:['fork-main'],current_session_id:'fork-main',card_revision:4,activity_revision:10,current_conversation_id:'conversation-main',generation:1,work_state:'active',agent_activity:'needs_user'}]}]};
    window.__FORK_STATES=[{id:'fork-a',name:'Review',phase:'running'},{id:'fork-b',name:'Fix',phase:'done_unread'}];
    window.__MAIN_ACKS=[];
    const original=window.fetch;
    window.fetch=(url,opts)=>{
      if(String(url).includes('/api/cards/acknowledge-result')){window.__MAIN_ACKS.push(JSON.parse(opts.body));return Promise.resolve({ok:true,json:async()=>({})});}
      if(!String(url).includes('/api/fork-sessions'))return original(url,opts);
      return Promise.resolve({ok:true,json:async()=>({card_id:'fork-owner',sessions:window.__FORK_STATES,selected:''})});
    };
    LIVE={'fork-main':{card_id:'fork-owner',card_revision:4,activity_revision:10,status:'running',main_activity:'needs_user'}};
    buildRows();const m=getTermModal();enterBoardSurface('fork-main');_revealTerm(m);
    addTerm('fork-main','about:blank#main',true);setActiveTerm('fork-main');
  });
  const tabs=page.locator('.fork-tabs');
  const main=tabs.locator('.fork-tab').filter({has:page.getByRole('button',{name:'主会话',exact:true})});
  const review=tabs.locator('.fork-tab').filter({has:page.getByRole('button',{name:'Review',exact:true})});
  await expect(review.locator('.spin')).toBeVisible();
  expect(await review.locator('.spin').evaluate(el=>getComputedStyle(el).animationName)).not.toBe('none');
  await expect(main.locator('.ndot')).toBeVisible();
  await expect(page.locator('.family-nav-root .spin')).toBeVisible();
  await page.evaluate(async()=>{
    window.__FORK_STATES[0].phase='needs_user';
    LIVE['fork-main']={...LIVE['fork-main'],status:'done_unread',activity_revision:11};
    buildRows();refreshUI();await StrayForkUI.refresh();
  });
  await expect(review.locator('.spin')).toHaveCount(0);
  await expect(page.locator('.family-nav-root .rdot')).toBeVisible();
  expect(await page.evaluate(()=>acknowledgeRenderedResult({...findRowForSid('fork-main'),activity_turn_id:'old-turn'}))).toBe(false);
  expect(await page.evaluate(()=>window.__MAIN_ACKS)).toEqual([]);
  await expect(main.locator('.ndot')).toBeVisible();
  // Even when the Card remains running, the main tab must follow its own Turn.
  await page.evaluate(()=>{
    LIVE['fork-main']={...LIVE['fork-main'],status:'running',main_activity:'running',activity_revision:12};
    buildRows();refreshUI();
  });
  await expect(main.locator('.spin')).toBeVisible();
  await page.evaluate(async()=>{
    window.__FORK_STATES[0].phase='running';
    LIVE['fork-main']={...LIVE['fork-main'],main_activity:'done_unread',activity_revision:13};
    buildRows();refreshUI();await StrayForkUI.refresh();
  });
  await expect(main.locator('.rdot')).toBeVisible();
  await expect(page.locator('.family-nav-root .spin')).toBeVisible();
  await page.screenshot({path:test.info().outputPath('fork-activity.png'),animations:'disabled'});
  // A delayed SSE with the same main revision cannot roll back newer fork state.
  const band=await page.evaluate(()=>bandFor({id:'fork-owner',current_session_id:'fork-main',card_revision:4,
    activity_revision:14,work_state:'active',agent_activity:'needs_user',display_activity:'done_unread'}).band);
  expect(band).toBe('done_unread');
});
