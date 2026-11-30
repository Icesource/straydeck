#!/usr/bin/env node
'use strict';

// Real ttyd/xterm, isolated PTYs, and the product's inactive-frame CSS.
// Run: node test/perf/ttyd-background-rendering.js
// No production server, cache, tmux or Agent is used.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { performance } = require('node:perf_hooks');
const { freePort, generatePatchedIndex, startTtyd, stopGroup, waitHttp,
  waitForTerminalText } = require('./ttyd-renderer-benchmark');
const root = path.resolve(__dirname, '../..');
const engines = require(path.join(root, 'desktop/node_modules/playwright'));
const html = fs.readFileSync(path.join(root, 'bin/cockpit.html'), 'utf8');
const inactiveCss = html.match(/\.termframe\.off\{[^}]+\}/)[0];
const paint = page => page.evaluate(() => new Promise(resolve =>
  requestAnimationFrame(() => requestAnimationFrame(resolve))));

async function run(browser, port, mode) {
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  try {
    const page = await context.newPage();
    await page.route(`http://127.0.0.1:${port}/fixture`, route => route.fulfill({
      contentType: 'text/html',
      body: `<style>body{margin:0}main{position:relative;width:1200px;height:800px;overflow:hidden}
        .termframe{position:absolute;inset:0;width:100%;height:100%;border:0}
        ${mode === 'fixed' ? inactiveCss : '.termframe.off{visibility:hidden}'}</style><main></main>`,
    }));
    await page.goto(`http://127.0.0.1:${port}/fixture`);
    const frames = [];
    for (let i = 0; i < 8; i++) {
      await page.evaluate(({ port, i }) => {
        const f = document.createElement('iframe');
        f.name = `term${i}`;
        f.className = 'termframe';
        f.src = `http://127.0.0.1:${port}/`;
        document.querySelector('main').append(f);
      }, { port, i });
      const element = await page.waitForSelector(`[name=term${i}]`);
      const frame = await element.contentFrame();
      frames.push(frame);
      await waitForTerminalText(frame, 'STRAY_BENCH_READY');
      await frame.evaluate(() => {
        window.probe = { renders: 0, intersecting: null, term: window.term };
        window.term.onRender(() => { window.probe.renders++; });
        new IntersectionObserver(entries => {
          window.probe.intersecting = entries.at(-1).isIntersecting;
        }).observe(window.term.element);
      });
      if (i > 0) {
        await page.locator(`[name=term${i}]`).evaluate(f => f.classList.add('off'));
        await frame.waitForFunction(expected => window.probe.intersecting === expected,
          mode !== 'fixed', { polling: 20 });
      }
    }
    const foreground = frames[0], background = frames[1];
    // Scrollback and a partially typed draft must survive hiding and new output.
    await background.evaluate(async () => {
      const term = window.term;
      await new Promise(resolve => term.write('history\r\n'.repeat(200), resolve));
    });
    await background.evaluate(() => term.scrollLines(-40));
    const before = await background.evaluate(() => ({ cols: term.cols, rows: term.rows,
      viewport: term.buffer.active.viewportY }));
    await paint(page);
    for (const frame of frames.slice(1)) await frame.evaluate(() => {
      window.probe.renders = 0;
      term.input('STREAM\n', true);
    });
    await background.evaluate(() => term.input('unfinished-draft', true));
    await waitForTerminalText(background, 'unfinished-draft');
    await background.evaluate(() => term.scrollLines(-40));
    before.viewport = await background.evaluate(() => term.buffer.active.viewportY);
    await foreground.evaluate(() => new Promise(resolve =>
      term.write('foreground history\r\n'.repeat(200), resolve)));
    await foreground.locator('.xterm-helper-textarea').focus();
    const samples = [], scrollSamples = [];
    let input = '';
    for (let i = 0; i < 30; i++) {
      const key = String.fromCharCode(97 + i % 26);
      input += key;
      const start = performance.now();
      await page.keyboard.type(key);
      await waitForTerminalText(foreground, input);
      await paint(page);
      samples.push(performance.now() - start);
      if (i % 5 === 4) {
        const viewport = await foreground.evaluate(() => {
          term.scrollToBottom();
          return term.buffer.active.viewportY;
        });
        await page.mouse.move(400, 400);
        const scrollStart = performance.now();
        await page.mouse.wheel(0, -120);
        await foreground.waitForFunction(y => term.buffer.active.viewportY < y,
          viewport, { polling: 20, timeout: 5000 });
        await paint(page);
        scrollSamples.push(performance.now() - scrollStart);
      }
    }
    const stats = [];
    for (const frame of frames.slice(1)) {
      await waitForTerminalText(frame, 'BACKGROUND_END');
      stats.push(await frame.evaluate(() => ({ renders: probe.renders })));
    }
    if (mode === 'fixed') {
      assert(stats.every(s => s.renders === 0), JSON.stringify(stats));
      const hidden = await background.evaluate(() => ({ cols: term.cols, rows: term.rows,
        viewport: term.buffer.active.viewportY }));
      assert.deepEqual(hidden, before, 'hidden output must preserve geometry and scroll position');
      await page.locator('[name=term0]').evaluate(f => f.classList.add('off'));
      await page.locator('[name=term1]').evaluate(f => f.classList.remove('off'));
      await background.waitForFunction(() => probe.intersecting && probe.renders > 0,
        null, { polling: 20 });
      assert(await background.evaluate(() => probe.term === window.term), 'same live terminal');
      assert.equal(await background.evaluate(() => term.buffer.active.viewportY), before.viewport);
      await background.locator('.xterm-helper-textarea').focus();
      await page.keyboard.type('-continued');
      await page.keyboard.press('Enter');
      await waitForTerminalText(background, 'STRAY_BENCH_UNKNOWN unfinished-draft-continued');
      await background.evaluate(() => term.scrollToBottom());
      await paint(page);
      assert(await background.locator('.xterm-rows').innerText().then(t => t.includes('BACKGROUND_END')),
        'returning to the frame paints buffered background output');
    }
    samples.sort((a, b) => a - b);
    return { mode, p50: samples[15], p95: samples[28], max: samples[29], scrollMs: scrollSamples, background: stats };
  } finally {
    await context.close();
  }
}

(async () => {
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'stray-background-rendering-'));
  let ttyd;
  try {
    const index = generatePatchedIndex(temp), port = await freePort();
    ttyd = startTtyd({ port, renderer: 'dom', index, fixture: path.join(__dirname, 'ttyd-background-fixture.py') });
    await waitHttp(`http://127.0.0.1:${port}/`);
    for (const engine of ['webkit', 'chromium']) {
      const browser = await engines[engine].launch();
      try {
        for (const mode of ['fixed', 'visibility', 'fixed']) {
          console.log(JSON.stringify({ engine, ...await run(browser, port, mode) }));
        }
      } finally { await browser.close(); }
    }
  } finally {
    await stopGroup(ttyd);
    fs.rmSync(temp, { recursive: true, force: true });
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
