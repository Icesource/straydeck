#!/usr/bin/env node
'use strict';

// Real ttyd/xterm in the product cockpit, with an isolated deterministic PTY.
// The saved color payload also crosses the Python transcript verifier.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const net = require('node:net');
const { spawn, spawnSync } = require('node:child_process');
const REPO = path.resolve(__dirname, '../..');
const { chromium, webkit } = require(path.join(REPO, 'desktop/node_modules/playwright'));
const { PNG } = require(path.join(REPO, 'desktop/node_modules/playwright-core/lib/utilsBundle'));
const engine = process.argv.includes('--webkit') ? webkit : chromium;
const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'stray-marked-fidelity-'));
const reply = '边界可以简化成一句话：\n\n**服务端声明了具体类型，就按声明正常还原。**\n\n' +
  '| 用法 | 修复后的行为 |\n| --- | --- |\n| Order、List<Order> | 照常还原 |\n' +
  '| Map<String,Object> | 只保留普通数据 |\n\n重复说明\n\n重复说明\n\n' +
  '斜体、下划线、暗色、反色、隐藏、删除线、é🙂';
const physical = [
  '• 边界可以简化成一句话：', '',
  '  \x1b[1m服务端声明了具体类型，就按声明正常还原。\x1b[0m', '',
  '  \x1b[1;33m用法                          修复后的行为\x1b[0m',
  '  ────────────────────────────  ──────────────────────',
  '  \x1b[32mOrder、List<Order>\x1b[0m\x1b[33G照常还原',
  '  \x1b[32mMap<String,Object>\x1b[0m\x1b[33G只保留普通数据', '',
  '  重复说明', '', '  重复说明', '',
  '  \x1b[3m斜体\x1b[0m、\x1b[4m下划线\x1b[0m、\x1b[2m暗色\x1b[0m、' +
  '\x1b[7m反色\x1b[0m、\x1b[8m隐藏\x1b[0m、\x1b[9m删除线\x1b[0m、é🙂',
];
let ttyd, browser;

function python(code, input) {
  const result = spawnSync('python3', ['-c', code], {
    cwd: REPO, env: { ...process.env, STRAY_CACHE_DIR: folder, STRAY_NO_BG: '1' },
    encoding: 'utf8', input, timeout: 10000,
  });
  assert.equal(result.status, 0, result.stderr);
  return result.stdout.trim();
}

async function main() {
  const port = await new Promise(resolve => {
    const server = net.createServer();
    server.listen(0, '127.0.0.1', () => {
      const port = server.address().port; server.close(() => resolve(port));
    });
  });
  const origin = `http://127.0.0.1:${port}`;
  fs.writeFileSync(path.join(folder, 'fixture.json'), JSON.stringify(
    '\x1b[?25l\x1b[2J\x1b[H上一条用户问题\r\n\r\n' + physical.join('\r\n') + '\r\n\r\n下一条用户问题'));
  fs.writeFileSync(path.join(folder, 'fixture.py'),
    'import json,sys,pathlib\nsys.stdout.write(json.loads(pathlib.Path(__file__).with_suffix(".json").read_text()))\nsys.stdout.flush()\nfor line in sys.stdin: pass\n');
  const theme = { background: '#101418', foreground: '#c7cdd4',
    green: '#92bc89', yellow: '#ceaa77', brightYellow: '#f5cc91' };
  ttyd = spawn('ttyd', ['-p', String(port), '-i', '127.0.0.1', '-W', '-b', '/terminal',
    '-t', 'rendererType=dom', '-t', 'fontSize=13',
    '-t', 'fontFamily=Menlo,monospace', '-t', `theme=${JSON.stringify(theme)}`,
    'python3', '-u', path.join(folder, 'fixture.py')], { detached: true, stdio: 'ignore' });
  for (let tries = 0; ; tries++) {
    try { if ((await fetch(origin + '/terminal/')).ok) break; } catch (_) {}
    assert(tries < 100, 'isolated ttyd failed to start');
    await new Promise(resolve => setTimeout(resolve, 30));
  }
  browser = await engine.launch();
  const page = await browser.newPage({ viewport: { width: 1512, height: 945 }, deviceScaleFactor: 1 });
  const errors = []; page.on('pageerror', error => errors.push(error.stack || String(error)));
  const marked = [];
  const scripts = {
    '/workbench-state.js': 'bin/workbench-state.js', '/workline-ui.js': 'bin/workline-ui.js',
    '/desktop/island/workset.js': 'desktop/island/workset.js', '/delivery-map-ui.js': 'bin/delivery-map-ui.js',
    '/marked-reply-terminal.js': 'bin/marked-reply-terminal.js',
  };
  await page.route(origin + '/**', async route => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname.startsWith('/terminal/')) return route.continue();
    const json = body => route.fulfill({ json: body });
    if (pathname === '/') return route.fulfill({ contentType: 'text/html', body: fs.readFileSync(path.join(REPO, 'bin/cockpit.html'), 'utf8') });
    if (scripts[pathname]) return route.fulfill({ contentType: 'application/javascript', body: fs.readFileSync(path.join(REPO, scripts[pathname]), 'utf8') });
    if (pathname === '/api/data') return json({ mindmap: { workspaces: [{ name: 'isolated', initiatives: [{ id: 'card-one', name: '终端原样验收', session: 'sid-one', sessions: ['sid-one'], agent: 'codex', status: 'active', artifacts: [] }] }] }, archived: [], config: { lang: 'zh' } });
    if (pathname === '/api/live') return json({ live: {} });
    if (pathname === '/api/terminal-tabs') return json({ sids: ['sid-one'], active: 'sid-one' });
    if (pathname === '/api/terminals') return json({ terminals: [{ sid: 'sid-one', url: origin + '/terminal/' }] });
    if (pathname === '/api/terminal') return json({ sid: 'sid-one', url: origin + '/terminal/', reused: true });
    if (pathname === '/api/marked-replies') return json({ replies: marked });
    if (pathname === '/api/marked-replies/candidates') return json({ conversation_id: 'conv-one', reply_count: 1, candidates: [{ source_index: 1, reply_number: 1, preview: reply, question_preview: '声明了类型时怎么还原？' }] });
    if (pathname === '/api/marked-replies/mark') {
      const body = route.request().postDataJSON();
      fs.writeFileSync(path.join(folder, 'captured.json'), JSON.stringify(body.terminal_snapshot));
      const verified = python('import sys,json;sys.path.insert(0,"bin");from _marked_reply_terminal import verified_snapshot;p=json.load(sys.stdin);print(verified_snapshot(p["reply"],p["snapshot"]) or "null")',
        JSON.stringify({ reply, snapshot: body.terminal_snapshot }));
      assert.notEqual(verified, 'null', 'the complete rendered reply must verify');
      fs.writeFileSync(path.join(folder, 'saved.json'), verified);
      marked.push({ id: 'reply-one', card_id: 'card-one', text: reply, terminal_render_json: verified,
        question_preview: '声明了类型时怎么还原？', created_at: '2026-09-28T08:00:00Z' });
      return json({ reply: marked[0] });
    }
    return pathname.startsWith('/api/') ? json({}) : route.fulfill({ status: 204 });
  });
  await page.addInitScript(() => { window.EventSource = class { addEventListener() {} close() {} }; });
  await page.goto(origin);
  await page.addStyleTag({ content: '*,*::before,*::after{animation:none!important;transition:none!important}' });
  await page.waitForFunction(() => typeof openTerminal === 'function');
  await page.evaluate(() => openTerminal(null, 'sid-one'));
  await page.waitForFunction(() => {
    const term = document.querySelector('.termstack iframe')?.contentWindow?.term;
    return term && term.options.theme.background === '#1a1b26' && Array.from({ length: term.buffer.active.length }, (_, y) =>
      term.buffer.active.getLine(y).translateToString()).join('\n').includes('下一条用户问题');
  });
  await page.locator('.termframe[data-ready="1"]').waitFor({ state: 'visible' });
  await page.waitForFunction(() => document.querySelector('.term-loading').hidden);
  // Register both samples on device pixels: the product's centered modal and
  // question line-height otherwise give the two crops different subpixel origins.
  await page.evaluate(() => {
    const frame = document.querySelector('.termstack iframe'), rect = frame.getBoundingClientRect();
    frame.style.transform = `translate(${-rect.x % 1}px,${-rect.y % 1}px)`;
  });
  const source = await page.evaluate(() => {
    const frame = document.querySelector('.termstack iframe'), term = frame.contentWindow.term;
    const screen = frame.contentDocument.querySelector('.xterm-screen').getBoundingClientRect();
    const rect = frame.getBoundingClientRect();
    window.markedCellGrid = (terminal, start, count) => Array.from({ length: count }, (_, y) =>
      Array.from({ length: terminal.cols }, (_, x) => {
        const cell = terminal.buffer.active.getLine(start + y).getCell(x);
        return [cell.getChars() || (cell.getWidth() ? ' ' : ''), cell.getWidth(),
          ...['isBold','isItalic','isUnderline','isDim','isInverse','isInvisible','isStrikethrough'].map(key => !!cell[key]())];
      }));
    window.originalMarkedCells = window.markedCellGrid(term, 2, 14);
    return { cols: term.cols, rows: term.rows, fontSize: term.options.fontSize, bg: term.options.theme.background,
      clip: { x: rect.x + screen.x, y: rect.y + screen.y + 2 * screen.height / term.rows,
        width: screen.width, height: screen.height / term.rows * 14 } };
  });
  const before = await page.screenshot({ path: path.join(folder, 'source.png'), clip: source.clip });
  await page.locator('.term-mark-btn').click();
  await page.locator('.marked-choice').click();
  await page.waitForFunction(() => {
    const host = document.querySelector('.marked-terminal-host');
    return host?.__markedTerm?.buffer.active.getLine(13)?.translateToString().includes('删除线');
  });
  const replayScreen = page.locator('.marked-terminal-host .xterm-screen');
  await page.evaluate(() => {
    const host = document.querySelector('.marked-terminal-host'), rect = host.getBoundingClientRect();
    host.style.transform = `translate(${-rect.x % 1}px,${-rect.y % 1}px)`;
  });
  assert(await page.evaluate(() => JSON.stringify(window.originalMarkedCells) ===
    JSON.stringify(window.markedCellGrid(document.querySelector('.marked-terminal-host').__markedTerm, 0, 14))),
  'each glyph, cell width and text attribute must match the original terminal');
  const after = await page.screenshot({ path: path.join(folder, 'replay.png'), clip: await replayScreen.boundingBox() });
  const dimensions = await page.evaluate(() => {
    const host = document.querySelector('.marked-terminal-host'), term = host.__markedTerm;
    return { cols: term.cols, rows: term.rows, fontSize: term.options.fontSize,
      overflow: host.scrollWidth > host.clientWidth + 1 };
  });
  assert.deepEqual(dimensions, { cols: source.cols, rows: 14, fontSize: source.fontSize, overflow: false });
  const a = PNG.sync.read(before), b = PNG.sync.read(after);
  assert.equal(a.width, b.width); assert.equal(a.height, b.height);
  let comparison;
  // Separate iframe/document layers round crop origins differently in WebKit.
  // Register within one pixel and tolerate antialiasing, while requiring the
  // independently compared glyphs, cell widths and text attributes to be exact.
  for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
    let changed = 0, difference = 0;
    for (let y = 1; y < a.height - 1; y++) for (let x = 1; x < a.width - 1; x++) {
      const i = (y * a.width + x) * 4, j = ((y + dy) * b.width + x + dx) * 4;
      const delta = Math.max(...[0,1,2].map(k => Math.abs(a.data[i+k] - b.data[j+k])));
      difference += delta;
      if (delta > 64) changed++;
    }
    const count = (a.width - 2) * (a.height - 2);
    const result = { dx, dy, changedRatio: changed / count, meanChannelDifference: difference / count };
    if (!comparison || result.meanChannelDifference < comparison.meanChannelDifference) comparison = result;
  }
  console.log(JSON.stringify({ folder, source, replay: dimensions, comparison, errors }));
  assert(comparison.changedRatio < .01 && comparison.meanChannelDifference < 2,
    `source/replay image mismatch: ${JSON.stringify(comparison)}`);

  // Saved typography survives a later change to the live terminal. Long saved
  // output uses the panel's single vertical scrollbar, including over xterm.
  await page.evaluate(() => {
    const frame = document.querySelector('.termstack iframe'), host = document.querySelector('.marked-terminal-host');
    frame.contentWindow.term.options.fontSize = 18;
    frame.contentWindow.term.options.theme = { background: '#ffffff', foreground: '#000000' };
    MarkedReplyTerminal.dispose(host);
    host.__markedSnapshot.rows = Array.from({ length: 80 }, () => host.__markedSnapshot.rows).flat();
    MarkedReplyTerminal.mount(host, host.__markedSnapshot, frame);
  });
  await page.waitForFunction(() => document.querySelector('.marked-terminal-host').__markedTerm.buffer.active.getLine(1119)?.translateToString().includes('删除线'));
  const scroll = await page.evaluate(() => {
    const host = document.querySelector('.marked-terminal-host'), list = document.querySelector('.marked-panel-list');
    host.shadowRoot.querySelector('.xterm-screen').dispatchEvent(new WheelEvent('wheel', {
      deltaY: 260, bubbles: true, composed: true, cancelable: true,
    }));
    return { scroll: list.scrollTop, font: host.__markedTerm.options.fontSize,
      bg: host.__markedTerm.options.theme.background };
  });
  assert.equal(scroll.scroll, 260); assert.equal(scroll.font, source.fontSize); assert.equal(scroll.bg, source.bg);
  await page.setViewportSize({ width: 800, height: 700 });
  const narrow = await page.evaluate(() => {
    const host = document.querySelector('.marked-terminal-host');
    return { cols: host.__markedTerm.cols, overflow: host.scrollWidth > host.clientWidth };
  });
  assert.equal(narrow.cols, source.cols); assert.equal(narrow.overflow, true);
  const listBox = await page.locator('.marked-panel-list').boundingBox();
  await page.mouse.move(listBox.x + listBox.width / 2, listBox.y + 100);
  await page.mouse.wheel(240, 0);
  await page.waitForFunction(() => document.querySelector('.marked-terminal-host').scrollLeft > 0);
  assert.deepEqual(errors, []);
  console.log('PASS: real ttyd cells/styles and image similarity, saved typography, 1120 rows, vertical/horizontal scrolling');
}

main().catch(error => { console.error(error); process.exitCode = 1; }).finally(async () => {
  if (browser) await browser.close();
  if (ttyd?.pid) { try { process.kill(-ttyd.pid, 'SIGTERM'); } catch (_) {} }
});
