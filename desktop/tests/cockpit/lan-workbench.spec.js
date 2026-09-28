const { test, expect } = require('@playwright/test');
const fs = require('fs');
const path = require('path');

const HTML = fs.readFileSync(path.resolve(__dirname, '../../../bin/cockpit.html'), 'utf8');
const WORKBENCH_STATE = fs.readFileSync(path.resolve(__dirname, '../../../bin/workbench-state.js'), 'utf8');
const WORKLINE_UI = fs.readFileSync(path.resolve(__dirname, '../../../bin/workline-ui.js'), 'utf8');
const WORKSET = fs.readFileSync(path.resolve(__dirname, '../../island/workset.js'), 'utf8');
const FORK_UI = fs.readFileSync(path.resolve(__dirname, '../../../bin/fork-sessions-ui.js'), 'utf8');
const TARGET_URL = 'http://stray.test/?k=lan-token';

// This suite verifies the three-pane Windows/LAN desktop experience. Narrow
// workbench fallback remains covered by shared-terminals at the global 320px
// viewport.
test.use({ viewport: { width: 1512, height: 945 } });

test('LAN browser overlays the same V3-light workbench without leaving the board', async ({ page }) => {
  await page.route('http://stray.test/**', route => {
    if (route.request().resourceType() === 'document') return route.fulfill({ status: 200, contentType: 'text/html', body: HTML });
    if (new URL(route.request().url()).pathname === '/workbench-state.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: WORKBENCH_STATE });
    if (new URL(route.request().url()).pathname === '/workline-ui.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: WORKLINE_UI });
    if (new URL(route.request().url()).pathname === '/desktop/island/workset.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: WORKSET });
    if (new URL(route.request().url()).pathname === '/fork-sessions-ui.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: FORK_UI });
    return route.fulfill({ status: 204, body: '' });
  });
  await page.addInitScript(() => {
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = (url, opts = {}) => {
      const u = String(url);
      if (u.includes('/api/data')) return ok({ mindmap: { workspaces: [{ name: 'ws', initiatives: [{ id: 'lan-card-id', name: 'LAN 工作面', sessions: ['lan-card'], session: 'lan-card', agent: 'codex', status: 'active', artifacts: [] }] }] }, archived: [], config: { lang: 'zh' } });
      if (u.includes('/api/live')) return ok({ live: {} });
      if (u.includes('/api/reader/resources')) return ok({ card_id: 'lan-card-id', resources: [{ id: 'lan-doc', type: 'file', kind: 'markdown', title: 'LAN.md', subtitle: 'docs/LAN.md', status: '会话相关' }], state: {} });
      if (u.includes('/api/upload-image')) return ok({ ok: true, path: '/Users/bby/Code/claude-stray/cache/uploads/win-shot.png' });
      if (u.includes('/api/chat')) return ok({ url: 'about:blank#lan-chat', sid: 'lan-chat', reused: true });
      if (u.includes('/api/terminal-tabs')) return ok({ sids: ['lan-card'], active: 'lan-card' });
      if (u.includes('/api/terminals')) return ok({ terminals: [{ sid: 'lan-card', url: 'about:blank#lan-card' }] });
      if (u.includes('/api/terminal')) return ok({ url: 'about:blank#lan-card', sid: 'lan-card', reused: true });
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(TARGET_URL);
  await page.waitForFunction(() => typeof window.openTerminal === 'function');
  await page.evaluate(() => window.openTerminal(null, 'lan-card'));
  await expect(page).toHaveURL(TARGET_URL);
  expect(new URL(page.url()).searchParams.get('k')).toBe('lan-token');
  await page.waitForFunction(() => document.body.classList.contains('board-surface-mode'));
  await expect(page.locator('.board')).toBeVisible();
  await expect(page.locator('.termbox')).toBeVisible();
  await expect(page.locator('.termside')).toBeVisible();
  await expect(page.locator('.termres')).toBeVisible();
  // Visual contract with Opt-1: active family tab and the two semantic rails use
  // V3 geometry.  Merely checking that these nodes exist allowed the old modal
  // skin (the user's screenshot) to regress unnoticed.
  const geometry = await page.evaluate(() => {
    const css = sel => getComputedStyle(document.querySelector(sel));
    return {
      activeTabHeight: css('.ttab.on').height,
      activeTabRadius: css('.ttab.on').borderRadius,
      leftPosition: css('.termside').position,
      rightPosition: css('.termres').position,
      boxHeight: document.querySelector('.termbox').getBoundingClientRect().height,
      viewportHeight: innerHeight,
    };
  });
  expect(geometry.activeTabHeight).toBe('40px');
  expect(geometry.activeTabRadius).toContain('9px');
  expect(geometry.leftPosition).toBe('fixed');
  expect(geometry.rightPosition).toBe('fixed');
  expect(geometry.boxHeight / geometry.viewportHeight).toBeGreaterThan(.84);
  const terminalFrame = page.locator('iframe.termframe[data-sid="lan-card"]');
  await terminalFrame.evaluate(frame => { frame.contentWindow.term = { paste(text){ frame.contentWindow.__PASTED = text; }, focus(){} }; });
  await page.locator('.term-image-input').setInputFiles({ name: 'win-shot.png', mimeType: 'image/png', buffer: Buffer.from([0x89,0x50,0x4e,0x47,0x0d,0x0a,0x1a,0x0a]) });
  await expect.poll(() => terminalFrame.evaluate(frame => frame.contentWindow.__PASTED || '')).toContain('/Users/bby/Code/claude-stray/cache/uploads/win-shot.png');

  await page.evaluate(() => window.hideTerm());
  await expect(page.locator('#termModal')).toBeHidden();
  await expect(page.locator('body')).not.toHaveClass(/surface-mode/);
  expect(new URL(page.url()).searchParams.get('k')).toBe('lan-token');
});

test('LAN chat also mounts the V3 workbench instead of creating a legacy terminal modal', async ({ page }) => {
  await page.route('http://stray.test/**', route => {
    if (route.request().resourceType() === 'document') return route.fulfill({ status: 200, contentType: 'text/html', body: HTML });
    if (new URL(route.request().url()).pathname === '/workbench-state.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: WORKBENCH_STATE });
    if (new URL(route.request().url()).pathname === '/workline-ui.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: WORKLINE_UI });
    if (new URL(route.request().url()).pathname === '/desktop/island/workset.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: WORKSET });
    if (new URL(route.request().url()).pathname === '/fork-sessions-ui.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: FORK_UI });
    return route.fulfill({ status: 204, body: '' });
  });
  await page.addInitScript(() => {
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = url => {
      const u=String(url);
      if(u.includes('/api/chat'))return ok({url:'about:blank#lan-chat',sid:'lan-chat',reused:true});
      if(u.includes('/api/terminal-tabs'))return ok({sids:['lan-chat'],active:'lan-chat'});
      if(u.includes('/api/terminals'))return ok({terminals:[{sid:'lan-chat',url:'about:blank#lan-chat'}]});
      if(u.includes('/api/data'))return ok({mindmap:{workspaces:[]},archived:[],config:{lang:'zh'}});
      return ok({live:{}});
    };
    window.EventSource=class{addEventListener(){} close(){}};
  });
  await page.goto(TARGET_URL);
  await page.waitForFunction(() => typeof window.openChat === 'function');
  await page.evaluate(() => window.openChat(null));
  await expect(page.locator('body')).toHaveClass(/board-surface-mode/);
  await expect(page.locator('.ttab.on')).toHaveCSS('height','40px');
  await expect(page.locator('iframe[data-sid="lan-chat"]')).toHaveCount(1);
});
