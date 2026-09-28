const { test, expect } = require('@playwright/test');
const fs = require('fs');
const path = require('path');

const HTML = fs.readFileSync(path.resolve(__dirname, '../../../bin/cockpit.html'), 'utf8');
const WORKBENCH_STATE = fs.readFileSync(path.resolve(__dirname, '../../../bin/workbench-state.js'), 'utf8');
const WORKLINE_UI = fs.readFileSync(path.resolve(__dirname, '../../../bin/workline-ui.js'), 'utf8');
const WORKSET = fs.readFileSync(path.resolve(__dirname, '../../island/workset.js'), 'utf8');
const DELIVERY_MAP = fs.readFileSync(path.resolve(__dirname, '../../../bin/delivery-map-ui.js'), 'utf8');
const TERMINAL_RENDER = fs.readFileSync(path.resolve(__dirname, '../../../bin/marked-reply-terminal.js'), 'utf8');

test.use({ viewport: { width: 1512, height: 945 } });

test('choose an older AI reply without selecting terminal text', async ({ page }) => {
  await page.route('http://stray.test/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    if (route.request().resourceType() === 'document') return route.fulfill({ status: 200, contentType: 'text/html', body: HTML });
    if (pathname === '/workbench-state.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: WORKBENCH_STATE });
    if (pathname === '/workline-ui.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: WORKLINE_UI });
    if (pathname.endsWith('/workset.js')) return route.fulfill({ status: 200, contentType: 'application/javascript', body: WORKSET });
    if (pathname === '/delivery-map-ui.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: DELIVERY_MAP });
    if (pathname === '/marked-reply-terminal.js') return route.fulfill({ status: 200, contentType: 'application/javascript', body: TERMINAL_RENDER });
    return route.fulfill({ status: 204, body: '' });
  });
  await page.addInitScript(() => {
    const replies = [];
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = (url, options = {}) => {
      const pathname = new URL(String(url), location.href).pathname;
      if (pathname === '/api/data') return ok({ mindmap: { workspaces: [{ name: 'ws', initiatives: [{ id: 'card-one', name: '走读', sessions: ['sid-one'], session: 'sid-one', agent: 'codex', status: 'active', artifacts: [] }] }] }, archived: [], config: { lang: 'zh' } });
      if (pathname === '/api/live') return ok({ live: {} });
      if (pathname === '/api/terminal-tabs') return ok({ sids: ['sid-one'], active: 'sid-one' });
      if (pathname === '/api/terminals') return ok({ terminals: [{ sid: 'sid-one', url: 'about:blank#sid-one' }] });
      if (pathname === '/api/terminal') return ok({ url: 'about:blank#sid-one', sid: 'sid-one', reused: true });
      if (pathname === '/api/marked-replies') return ok({ card_id: 'card-one', replies });
      if (pathname === '/api/marked-replies/candidates') {
        const { offset = 0 } = JSON.parse(options.body || '{}');
        return ok({ matched: false, conversation_id: 'conv-one', reply_count: 2,
          next_offset: offset ? null : 1,
          candidates: offset ? [{ source_index: 8, reply_number: 1,
            question_preview: '带我走读代码', preview: '## 阅读顺序\n先看入口，然后看状态机' }]
            : [{ source_index: 12, reply_number: 2,
              question_preview: '先看开头 <img src=x onerror=alert(1)> … 再看结尾', preview: '较新的回复' }] });
      }
      if (pathname === '/api/marked-replies/mark') {
        const submitted = JSON.parse(options.body || '{}');
        if (!replies.length) replies.push({ id: 'reply-one', card_id: 'card-one',
          question_preview: '带我走读代码 <img src=x onerror=alert(1)>',
          text: '## 阅读顺序\n\n先看入口，然后看**状态机**。\n\n```js\nconst next = 1;\n```\n\n<img src=x onerror=alert(1)>',
          terminal_render_json: submitted.terminal_snapshot ? JSON.stringify(submitted.terminal_snapshot) : null,
          created_at: '2026-09-23T12:00:00Z' });
        return ok({ reply: replies[0] });
      }
      if (pathname === '/api/marked-replies/unmark') { replies.splice(0); return ok({ removed: true }); }
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto('http://stray.test/');
  await page.waitForFunction(() => typeof window.openTerminal === 'function');
  await page.evaluate(() => window.openTerminal(null, 'sid-one'));
  await page.evaluate(() => {
    const frame = document.querySelector('#termModal .termstack iframe');
    const cell = (chars, color) => ({ getChars: () => chars, getWidth: () => 1, isFgRGB: () => true,
      getFgColor: () => color, isFgPalette: () => false, isBgRGB: () => false,
      isBgPalette: () => false, isBold: () => false, isItalic: () => false,
      isUnderline: () => false, isDim: () => false, isInverse: () => false,
      isInvisible: () => false, isStrikethrough: () => false });
    const lines = [
      [cell('阅读顺序', 0x00ff00)],
      [cell('先看入口，然后看状态机。', 0xffcc00)],
    ];
    frame.contentWindow.term = { cols: 60, rows: 2, options: { theme: { background: '#000000' } },
      onRender: () => ({ dispose() {} }),
      buffer: { active: { length: 2, viewportY: 0, getLine: y => ({ getCell: x => lines[y][x] }) } } };
    MarkedReplyTerminal.attach(frame);
    // The final repaint can arrive after attachment without another onRender.
    // Saving must read the current buffer, not just cached render events.
    lines[0][0] = cell('阅读顺序', 0xff00ff);
  });
  await expect(page.locator('.term-mark-btn')).toBeVisible();
  await page.locator('.term-mark-btn').click();
  await expect(page.locator('.marked-choice')).toHaveCount(1);
  await expect(page.locator('.marked-order-note')).toContainText('从新到旧');
  await expect(page.locator('.marked-choice').first().locator('.marked-choice-meta')).toHaveText('第 2 / 2 条回复最新');
  await expect(page.locator('.marked-choice').first().locator('.marked-choice-question')).toHaveText('先看开头 <img src=x onerror=alert(1)> … 再看结尾');
  await expect(page.locator('.marked-choice').first().locator('.marked-choice-question img')).toHaveCount(0);
  await page.locator('.marked-more').click();
  await expect(page.locator('.marked-choice')).toHaveCount(2);
  await expect(page.locator('.marked-choice').last().locator('.marked-choice-meta')).toHaveText('第 1 / 2 条回复');
  await expect(page.locator('.marked-choice').last().locator('.marked-choice-question')).toHaveText('带我走读代码');
  await expect(page.locator('.marked-choice').last().locator('h2')).toHaveText('阅读顺序');
  await page.locator('.marked-choice').last().click();
  await expect(page.locator('.marked-panel')).toBeVisible();
  await expect(page.locator('.marked-item-question')).toHaveText('带我走读代码 <img src=x onerror=alert(1)>');
  await expect(page.locator('.marked-item-question img')).toHaveCount(0);
  await expect(page.locator('.marked-item .marked-terminal')).toContainText('先看入口，然后看状态机');
  await expect(page.locator('.marked-item .marked-terminal span').first()).toHaveCSS('color', 'rgb(255, 0, 255)');
  await expect(page.locator('.marked-item img')).toHaveCount(0);
  await page.locator('.marked-panel-head button').click();
  await expect(page.locator('.marked-panel')).toBeHidden();
  await page.locator('.marked-open-btn').click();
  await expect(page.locator('.marked-item .marked-terminal')).toContainText('先看入口，然后看状态机');
  const replay = await page.evaluate(() => {
    const frame = document.querySelector('#termModal .termstack iframe');
    class ReadOnlyTerm {
      constructor(options) { this.options = options; window.__markedReplay = this; }
      open(host) {
        host.innerHTML = `<div class="xterm"><div class="xterm-screen" style="height:${this.options.rows * 20}px;width:${this.options.cols * 8}px"></div></div>`;
        host.querySelector('.xterm').addEventListener('wheel', event => event.preventDefault());
      }
      write(value) { this.ansi = value; }
      dispose() { this.disposed = true; }
    }
    frame.contentWindow.term.constructor = ReadOnlyTerm;
    frame.contentWindow.term.write = () => {};
    mountMarkedReplyTerminals();
    return { disabled: window.__markedReplay.options.disableStdin,
      ansi: window.__markedReplay.ansi };
  });
  expect(replay.disabled).toBe(true);
  expect(replay.ansi).toContain('\x1b[0;38;2;255;0;255;48;2;0;0;0m阅读顺序');
  await expect(page.locator('.marked-item .marked-terminal-host .xterm-screen')).toHaveCount(1);
  const longReplay = await page.evaluate(() => {
    const list = document.querySelector('.marked-panel-list');
    const host = document.createElement('div'); host.className = 'marked-terminal-host';
    list.appendChild(host);
    const rows = Array.from({ length: 70 }, () => [[
      '甲'.repeat(70), '#ffffff', '#000000', false, false, false,
    ]]);
    const frame = document.querySelector('#termModal .termstack iframe');
    const mounted = MarkedReplyTerminal.mount(host, { rows }, frame);
    list.scrollTop = 0;
    host.shadowRoot.querySelector('.xterm-screen').dispatchEvent(new WheelEvent('wheel', {
      deltaY: 240, bubbles: true, composed: true, cancelable: true,
    }));
    return { mounted, cols: host.__markedTerm.options.cols, rows: host.__markedTerm.options.rows,
      horizontalOverflow: host.scrollWidth > host.clientWidth,
      listScrollTop: list.scrollTop };
  });
  expect(longReplay).toEqual({ mounted: true, cols: expect.any(Number), rows: 70,
    horizontalOverflow: true, listScrollTop: 240 });
  expect(longReplay.cols).toBeGreaterThan(140);
  await page.locator('.marked-item button').click();
  await expect(page.locator('.marked-open-btn')).toBeHidden();
});
