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

async function mount(page, { native = false, replyText = '', questionText = '' } = {}) {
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
  await page.addInitScript(({ native, replyText, questionText }) => {
    window.__NATIVE_CALLS = [];
    window.__questionReads = 0;
    if (native) window.__TAURI__ = {
      core: { invoke: (cmd, args) => { window.__NATIVE_CALLS.push({ cmd, args }); return Promise.resolve(); } },
      event: { listen: () => Promise.resolve(() => {}) },
    };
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
      if (pathname === '/api/marked-replies/question') {
        window.__questionReads++;
        return ok({ reply_id: 'reply-one', question: questionText || '带我走读代码 <img src=x onerror=alert(1)>' });
      }
      if (pathname === '/api/marked-replies/candidates') {
        const { offset = 0 } = JSON.parse(options.body || '{}');
        return ok({ matched: false, conversation_id: 'conv-one', reply_count: 2,
          next_offset: offset ? null : 1,
          candidates: offset ? [{ source_index: 8, reply_number: 1,
            question_preview: '带我走读代码', preview: '## 阅读顺序\n先看入口，然后看状态机' }]
            : [{ source_index: 12, reply_number: 2,
              question_preview: '先看开头 <img src=x onerror=alert(1)> … 再看结尾', preview: replyText || '较新的回复' }] });
      }
      if (pathname === '/api/marked-replies/mark') {
        const submitted = JSON.parse(options.body || '{}');
        if (!replies.length) replies.push({ id: 'reply-one', card_id: 'card-one',
          question_preview: '带我走读代码 <img src=x onerror=alert(1)>',
          text: replyText || '## 阅读顺序\n\n先看入口，然后看**状态机**。\n\n```js\nconst next = 1;\n```\n\n<img src=x onerror=alert(1)>',
          terminal_render_json: submitted.terminal_snapshot ? JSON.stringify(submitted.terminal_snapshot) : null,
          created_at: '2026-09-23T12:00:00Z' });
        return ok({ reply: replies[0] });
      }
      if (pathname === '/api/marked-replies/unmark') { replies.splice(0); return ok({ removed: true }); }
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  }, { native, replyText, questionText });

  await page.goto('http://stray.test/' + (native ? '#surface=sid-one' : ''));
  await page.waitForFunction(() => typeof window.openTerminal === 'function');
  await page.evaluate(() => window.openTerminal(null, 'sid-one'));
  await expect(page.locator('.term-mark-btn')).toBeVisible();
}

async function holdCandidates(page) {
  await page.evaluate(() => {
    const fetch = window.fetch;
    window.__candidateCalls = 0;
    window.fetch = (url, options) => {
      if (!String(url).endsWith('/api/marked-replies/candidates')) return fetch(url, options);
      window.__candidateCalls++;
      return new Promise(resolve => { window.__releaseCandidates = () => resolve(fetch(url, options)); });
    };
  });
}

test('slow reply reads show feedback and repeated clicks open one chooser', async ({ page }) => {
  await mount(page);
  await holdCandidates(page);
  const button = page.locator('.term-mark-btn');
  await button.click();
  await expect(button).toBeDisabled();
  await expect(button).toHaveText('正在读取…');
  await expect(button).toHaveAttribute('aria-busy', 'true');
  await page.evaluate(() => { void markSelectedReply(); void markSelectedReply(); });
  expect(await page.evaluate(() => window.__candidateCalls)).toBe(1);
  await page.evaluate(() => window.__releaseCandidates());
  await expect(page.locator('#markReplyDialog')).toHaveCount(1);
  await expect(button).toBeEnabled();
  await expect(button).toHaveText('标记 AI 回复');
  await page.evaluate(() => { void markSelectedReply(); });
  expect(await page.evaluate(() => window.__candidateCalls)).toBe(1);
  await expect(page.locator('#markReplyDialog')).toHaveCount(1);
});

test('reply read timeout restores the button and permits retry', async ({ page }) => {
  await mount(page);
  await page.clock.install();
  await page.evaluate(() => {
    const fetch = window.fetch;
    window.__restoreFetch = () => { window.fetch = fetch; };
    window.fetch = (url, options) => {
      if (!String(url).endsWith('/api/marked-replies/candidates')) return fetch(url, options);
      return new Promise((resolve, reject) => {
        options.signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
      });
    };
  });
  const button = page.locator('.term-mark-btn');
  await button.click();
  await expect(button).toBeDisabled();
  await page.clock.fastForward(15000);
  await expect(button).toBeEnabled();
  await expect(button).toHaveText('标记 AI 回复');
  await expect(page.getByText('查找回复失败：请求超时，请重试', { exact: true })).toBeVisible();
  await page.evaluate(() => window.__restoreFetch());
  await button.click();
  await expect(page.locator('.marked-choice')).toHaveCount(1);
});

test('closing the work surface discards a late reply chooser', async ({ page }) => {
  await mount(page);
  await holdCandidates(page);
  await page.locator('.term-mark-btn').click();
  await page.evaluate(() => hideTerm());
  await page.evaluate(() => window.__releaseCandidates());
  await expect(page.locator('.term-mark-btn')).toBeEnabled();
  await expect(page.locator('#markReplyDialog')).toHaveCount(0);
});

test('switching away and back releases loading and ignores the old response', async ({ page }) => {
  await mount(page);
  await holdCandidates(page);
  await page.locator('.term-mark-btn').click();
  await page.evaluate(() => { setActiveTerm('sid-two'); setActiveTerm('sid-one'); });
  await expect(page.locator('.term-mark-btn')).toBeEnabled();
  await page.evaluate(() => window.__releaseCandidates());
  await expect(page.locator('#markReplyDialog')).toHaveCount(0);
  await page.locator('.term-mark-btn').click();
  await page.evaluate(() => window.__releaseCandidates());
  await expect(page.locator('#markReplyDialog')).toHaveCount(1);
});

test('marked questions expand on demand with original line breaks and can collapse', async ({ page }, testInfo) => {
  const question = '1. 请查看 SelfHealPolicy.Action 的执行逻辑。\n\n'
    + '中间的详细要求也必须完整保留。'.repeat(30)
    + '\n2. 对齐容量保护规则，保留 <img src=x onerror=alert(1)> 原文。';
  await mount(page, { questionText: question });
  await page.locator('.term-mark-btn').click();
  await page.locator('.marked-choice').first().click();
  const text = page.locator('.marked-question-text'), toggle = page.locator('.marked-question-toggle');
  await expect(text).toHaveText('带我走读代码 <img src=x onerror=alert(1)>');
  expect(await page.evaluate(() => window.__questionReads)).toBe(0);
  await toggle.click();
  await expect(toggle).toHaveText('收起');
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  expect(await text.textContent()).toBe(question);
  await expect(text).toHaveCSS('white-space', 'pre-wrap');
  await expect(page.locator('.marked-item-question img')).toHaveCount(0);
  await page.locator('.marked-item-question').screenshot({ path: testInfo.outputPath('expanded-question.png') });
  await toggle.click();
  await expect(toggle).toHaveText('展开完整问题');
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await expect(text).toHaveText('带我走读代码 <img src=x onerror=alert(1)>');
  await toggle.click();
  expect(await text.textContent()).toBe(question);
  expect(await page.evaluate(() => window.__questionReads)).toBe(1);
});

test('unavailable old questions keep their preview and allow an explicit retry', async ({ page }) => {
  await mount(page, { questionText: '恢复后的完整问题\n保留原来的换行' });
  await page.locator('.term-mark-btn').click();
  await page.locator('.marked-choice').first().click();
  await page.evaluate(() => {
    const fetch = window.fetch;
    window.__restoreQuestionFetch = () => { window.fetch = fetch; };
    window.fetch = (url, options) => String(url).endsWith('/api/marked-replies/question')
      ? Promise.resolve({ ok: false, status: 410, json: async () => ({ error: '原会话记录已不可用，目前仅保留问题摘要' }) })
      : fetch(url, options);
  });
  const toggle = page.locator('.marked-question-toggle');
  await toggle.click();
  await expect(page.locator('.marked-question-status')).toHaveText('原会话记录已不可用，目前仅保留问题摘要');
  await expect(page.locator('.marked-question-text')).toHaveText('带我走读代码 <img src=x onerror=alert(1)>');
  await expect(toggle).toHaveText('重试展开');
  await expect(toggle).toBeEnabled();
  await page.evaluate(() => window.__restoreQuestionFetch());
  await toggle.click();
  await expect(page.locator('.marked-question-text')).toHaveText('恢复后的完整问题\n保留原来的换行');
  await expect(page.locator('.marked-question-status')).toBeHidden();
});

test('choose an older AI reply without selecting terminal text', async ({ page }) => {
  await mount(page);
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
  await expect(page.locator('.marked-question-text')).toHaveText('带我走读代码 <img src=x onerror=alert(1)>');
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
  await page.getByRole('button', { name: '取消标记', exact: true }).click();
  await expect(page.locator('.marked-open-btn')).toBeHidden();
});

test('tables render in the chooser and saved transcript without a terminal snapshot', async ({ page }, testInfo) => {
  const replyText = [
    '## 先建立最小模型', '',
    '| 核心类 | 含义 | 主要回答 |', '| :--- | :---: | ---: |',
    '| [WarmupPolicy](/Users/me/project/failover/WarmupPolicy.java) | **预热规则** | 哪些实例参与？ |',
    '| `WarmupOperation` | `Map<A\\|B>` | 进行到哪一步？ |',
    '| WarmupCoordinatorImpl | <img src=x onerror=alert(1)> | [说明](https://example.test/doc) |',
    '', '这里是表格之后的段落。', '',
    '```text', '| literal | code |', '| --- | --- |', '| one | two |', '```',
  ].join('\n');
  await mount(page, { replyText });
  await page.locator('.term-mark-btn').click();
  const choice = page.locator('.marked-choice').first();
  await expect(choice.locator('table')).toHaveCount(1);
  await expect(choice.locator('th')).toHaveText(['核心类', '含义', '主要回答']);
  await expect(choice.locator('tbody tr')).toHaveCount(3);
  await expect(choice.locator('a')).toHaveCount(0);
  await choice.locator('td').first().click();
  const saved = page.locator('.marked-item');
  await expect(saved.locator('table')).toHaveCount(1);
  await expect(saved.locator('tbody tr')).toHaveCount(3);
  await expect(saved.locator('tbody tr').nth(1).locator('td')).toHaveText(['WarmupOperation', 'Map<A|B>', '进行到哪一步？']);
  await expect(saved.locator('.md-local-file')).toHaveText('WarmupPolicy');
  await expect(saved.locator('.md-local-file')).toHaveAttribute('title', '/Users/me/project/failover/WarmupPolicy.java');
  await expect(saved.locator('th').nth(1)).toHaveCSS('text-align', 'center');
  await expect(saved.locator('th').nth(2)).toHaveCSS('text-align', 'right');
  await expect(saved.locator('pre')).toContainText('| --- | --- |');
  await expect(saved.locator('img')).toHaveCount(0);
  await expect(saved.locator('a')).toHaveAttribute('href', 'https://example.test/doc');
  await expect(saved).toContainText('这里是表格之后的段落。');
  await page.screenshot({ path: testInfo.outputPath('marked-tables.png') });
  await page.setViewportSize({ width: 800, height: 900 });
  expect(await saved.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
});

test('malformed tables and unfinished code fences stay text in reply previews', async ({ page }) => {
  const replyText = [
    '| not a table | two |', '| --- |', '| three | four |', '',
    '```text', '| code | two |', '| --- | --- |', '| three | four |',
  ].join('\n');
  await mount(page, { replyText });
  await page.locator('.term-mark-btn').click();
  await expect(page.locator('.marked-choice table')).toHaveCount(0);
  await expect(page.locator('.marked-choice pre')).toContainText('| code | two |');
});

test('marking and dismissing the chooser never issue a native surface hide command', async ({ page }) => {
  await mount(page, { native: true });
  const hideCalls = () => page.evaluate(() => window.__NATIVE_CALLS.filter(x => ['peek_work_surface', 'close_work_surface'].includes(x.cmd)));
  await page.locator('.term-mark-btn').click();
  await page.locator('#markReplyDialog .histhead b').click();
  await page.locator('.marked-choice .readerdoc').first().click();
  await expect(page.locator('.marked-panel')).toBeVisible();
  expect(await hideCalls()).toEqual([]);
  await page.locator('.term-mark-btn').click();
  await page.locator('#markReplyDialog').click({ position: { x: 2, y: 2 } });
  await expect(page.locator('#markReplyDialog')).toHaveCount(0);
  expect(await hideCalls()).toEqual([]);
  await expect(page.locator('.marked-panel')).toBeVisible();
  // A real work-surface backdrop click still reaches the native hide boundary.
  await page.mouse.click(2, 2);
  await expect.poll(hideCalls).not.toEqual([]);
});
