#!/usr/bin/env node
'use strict';

/**
 * Controlled ttyd renderer benchmark.
 *
 * It launches disposable ttyd adapters and a deterministic PTY fixture in a
 * temporary directory. Production serve/cache/tmux/Agents are never touched.
 * Each renderer receives the same bytes, viewport, font settings and input.
 */

const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');
const { spawn, spawnSync } = require('node:child_process');
const { performance } = require('node:perf_hooks');

const REPO = path.resolve(__dirname, '../..');
const PLAYWRIGHT = require(path.join(REPO, 'desktop/node_modules/playwright'));
const FIXTURE = path.join(__dirname, 'ttyd-renderer-fixture.py');

function parseArgs(argv) {
  const options = {
    browsers: ['chromium', 'webkit'],
    iterations: 3,
    warmups: 1,
    lines: 4000,
    inputRounds: 8,
    width: 1440,
    height: 900,
    headed: false,
    output: '',
  };
  for (const arg of argv) {
    const [key, value = ''] = arg.split('=', 2);
    if (key === '--browser' || key === '--browsers') {
      options.browsers = value.split(',').map(item => item.trim()).filter(Boolean);
    } else if (key === '--iterations') {
      options.iterations = Number(value);
    } else if (key === '--warmups') {
      options.warmups = Number(value);
    } else if (key === '--lines') {
      options.lines = Number(value);
    } else if (key === '--input-rounds') {
      options.inputRounds = Number(value);
    } else if (key === '--width') {
      options.width = Number(value);
    } else if (key === '--height') {
      options.height = Number(value);
    } else if (key === '--output') {
      options.output = value;
    } else if (key === '--headed') {
      options.headed = true;
    } else if (key === '--help' || key === '-h') {
      options.help = true;
    } else {
      throw new Error(`unknown argument: ${arg}`);
    }
  }
  for (const key of ['iterations', 'warmups', 'lines', 'inputRounds', 'width', 'height']) {
    assert(Number.isFinite(options[key]) && options[key] >= 0, `invalid --${key}: ${options[key]}`);
  }
  assert(options.iterations >= 1, '--iterations must be at least 1');
  assert(options.lines >= 1, '--lines must be at least 1');
  assert(options.width >= 320 && options.height >= 240, 'viewport is too small');
  for (const browser of options.browsers) {
    assert(['chromium', 'webkit'].includes(browser), `unsupported browser: ${browser}`);
  }
  return options;
}

function usage() {
  return `Usage: node test/perf/ttyd-renderer-benchmark.js [options]

Options:
  --browsers=chromium,webkit  engines to run (default: both)
  --iterations=3             recorded runs per renderer and engine
  --warmups=1                discarded runs per renderer and engine
  --lines=4000               deterministic transcript lines per run
  --input-rounds=8           Enter-to-echo samples per run
  --width=1440 --height=900  fixed terminal viewport
  --headed                    show the browser window
  --output=/tmp/result.json  write the complete machine-readable result
`;
}

async function freePort() {
  return await new Promise((resolve, reject) => {
    const server = net.createServer();
    server.unref();
    server.on('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const address = server.address();
      server.close(error => error ? reject(error) : resolve(address.port));
    });
  });
}

async function waitHttp(url, timeoutMs = 5000) {
  const deadline = performance.now() + timeoutMs;
  let lastError;
  while (performance.now() < deadline) {
    try {
      const response = await fetch(url);
      if (response.ok) return;
      lastError = new Error(`HTTP ${response.status}`);
    } catch (error) {
      lastError = error;
    }
    await new Promise(resolve => setTimeout(resolve, 40));
  }
  throw new Error(`ttyd did not become ready: ${lastError || 'timeout'}`);
}

function generatePatchedIndex(cacheDir) {
  const script = [
    'import sys',
    `sys.path.insert(0, ${JSON.stringify(path.join(REPO, 'bin'))})`,
    'import serve',
    'print(serve._ttyd_patched_index() or "")',
  ].join(';');
  const result = spawnSync('python3', ['-c', script], {
    cwd: REPO,
    env: { ...process.env, STRAY_CACHE_DIR: cacheDir, STRAY_NO_BG: '1' },
    encoding: 'utf8',
    timeout: 10_000,
  });
  if (result.status !== 0) {
    throw new Error(`could not prepare isolated ttyd index: ${result.stderr || result.stdout}`);
  }
  const index = result.stdout.trim().split('\n').at(-1);
  if (!index || !fs.existsSync(index)) {
    throw new Error('isolated ttyd index was not generated');
  }
  return index;
}

function startTtyd({ port, renderer, index, fixture = FIXTURE }) {
  const args = [
    '-p', String(port),
    '-i', '127.0.0.1',
    '-W',
    '-t', 'titleFixed=stray-renderer-benchmark',
    '-t', `rendererType=${renderer}`,
    '-t', 'fontFamily=Menlo,monospace',
    '-t', 'fontSize=13',
    '-I', index,
    'python3', fixture,
  ];
  const child = spawn('ttyd', args, {
    cwd: REPO,
    detached: true,
    stdio: ['ignore', 'ignore', 'pipe'],
  });
  let stderr = '';
  child.stderr.setEncoding('utf8');
  child.stderr.on('data', chunk => { stderr += chunk; });
  child.benchmarkStderr = () => stderr;
  return child;
}

async function stopGroup(child) {
  if (!child || child.exitCode !== null) return;
  try {
    process.kill(-child.pid, 'SIGTERM');
  } catch (_) {
    try { child.kill('SIGTERM'); } catch (_) {}
  }
  await Promise.race([
    new Promise(resolve => child.once('exit', resolve)),
    new Promise(resolve => setTimeout(resolve, 1000)),
  ]);
  if (child.exitCode === null) {
    try { process.kill(-child.pid, 'SIGKILL'); } catch (_) {}
  }
}

function probeScript() {
  return `(() => {
    const state = {
      startedAt: performance.now(),
      termReadyAt: null,
      firstRenderAt: null,
      renderEvents: 0,
      renderToFrame: [],
      writeEvents: 0,
      longTaskMs: 0,
      longTasks: 0,
    };
    try {
      new PerformanceObserver(list => {
        for (const entry of list.getEntries()) {
          state.longTasks += 1;
          state.longTaskMs += entry.duration;
        }
      }).observe({type: 'longtask', buffered: true});
    } catch (_) {}
    function attach() {
      const term = window.term;
      if (!term) {
        requestAnimationFrame(attach);
        return;
      }
      state.termReadyAt = performance.now();
      if (term.onRender) term.onRender(() => {
        const at = performance.now();
        state.renderEvents += 1;
        if (state.firstRenderAt == null) state.firstRenderAt = at;
        requestAnimationFrame(() => {
          state.renderToFrame.push(performance.now() - at);
          if (state.renderToFrame.length > 256) state.renderToFrame.shift();
        });
      });
      if (term.onWriteParsed) term.onWriteParsed(() => { state.writeEvents += 1; });
    }
    requestAnimationFrame(attach);
    window.__STRAY_TTYD_BENCH__ = {
      mark() {
        return {
          at: performance.now(),
          renders: state.renderEvents,
          writes: state.writeEvents,
          frameSamples: state.renderToFrame.length,
          longTaskMs: state.longTaskMs,
          longTasks: state.longTasks,
        };
      },
      snapshot() {
        const paints = {};
        for (const entry of performance.getEntriesByType('paint')) paints[entry.name] = entry.startTime;
        return {
          ...state,
          now: performance.now(),
          renderer: window.term && window.term.options && window.term.options.rendererType,
          canvasSurfaces: document.querySelectorAll('.xterm-screen canvas').length,
          domRows: document.querySelectorAll('.xterm-rows > div').length,
          paints,
        };
      },
    };
  })();`;
}

async function terminalHas(page, needle) {
  return await page.evaluate(value => {
    const buffer = window.term?.buffer?.active;
    if (!buffer) return false;
    const start = Math.max(0, buffer.length - 96);
    for (let index = start; index < buffer.length; index += 1) {
      if ((buffer.getLine(index)?.translateToString(true) || '').includes(value)) return true;
    }
    return false;
  }, needle);
}

async function waitForTerminalText(page, needle, timeoutMs = 10_000) {
  await page.waitForFunction(value => {
    const buffer = window.term?.buffer?.active;
    if (!buffer) return false;
    const start = Math.max(0, buffer.length - 96);
    for (let index = start; index < buffer.length; index += 1) {
      if ((buffer.getLine(index)?.translateToString(true) || '').includes(value)) return true;
    }
    return false;
  }, needle, { timeout: timeoutMs, polling: 10 });
}

async function afterPaint(page) {
  await page.evaluate(() => new Promise(resolve =>
    requestAnimationFrame(() => requestAnimationFrame(resolve))));
}

function metricMap(response) {
  return Object.fromEntries((response?.metrics || []).map(item => [item.name, item.value]));
}

function metricDelta(before, after, name) {
  if (!(name in before) || !(name in after)) return null;
  return (after[name] - before[name]) * 1000;
}

async function sendLine(page, text) {
  const textarea = page.locator('.xterm-helper-textarea');
  await textarea.focus();
  await page.keyboard.type(text);
  const mark = await page.evaluate(() => window.__STRAY_TTYD_BENCH__.mark());
  await page.keyboard.press('Enter');
  return mark;
}

async function runOnce({ browser, browserName, renderer, options, index, recorded, run }) {
  const port = await freePort();
  const ttyd = startTtyd({ port, renderer, index });
  let context = null;
  let cdp = null;
  try {
    context = await browser.newContext({
      viewport: { width: options.width, height: options.height },
      deviceScaleFactor: 1,
    });
    const page = await context.newPage();
    await page.addInitScript(probeScript());
    if (browserName === 'chromium') {
      cdp = await context.newCDPSession(page);
      await cdp.send('Performance.enable');
    }
    const url = `http://127.0.0.1:${port}/`;
    await waitHttp(url);
    await page.goto(url, { waitUntil: 'domcontentloaded' });
    await waitForTerminalText(page, 'STRAY_BENCH_READY');
    await afterPaint(page);
    const first = await page.evaluate(() => window.__STRAY_TTYD_BENCH__.snapshot());
    const inputMs = [];
    for (let indexRound = 0; indexRound < options.inputRounds; indexRound += 1) {
      const token = `${renderer}-${run}-${indexRound}-${Date.now()}`;
      const mark = await sendLine(page, `ECHO ${token}`);
      await waitForTerminalText(page, `STRAY_BENCH_ECHO ${token}`);
      await afterPaint(page);
      inputMs.push(await page.evaluate(at => performance.now() - at, mark.at));
    }
    const token = `${renderer}-${run}-${Date.now()}`;
    const beforeMetrics = cdp ? metricMap(await cdp.send('Performance.getMetrics')) : {};
    const bulkMark = await sendLine(page, `BULK ${token} ${options.lines}`);
    await waitForTerminalText(page, `STRAY_BENCH_BULK_DONE ${token}`, 20_000);
    const bulkBufferMs = await page.evaluate(at => performance.now() - at, bulkMark.at);
    await page.waitForFunction(mark => (
      window.__STRAY_TTYD_BENCH__.snapshot().renderEvents > mark.renders
    ), bulkMark, { timeout: 5000, polling: 5 });
    await afterPaint(page);
    const bulkPaintMs = await page.evaluate(at => performance.now() - at, bulkMark.at);
    const afterMetrics = cdp ? metricMap(await cdp.send('Performance.getMetrics')) : {};
    const final = await page.evaluate(() => window.__STRAY_TTYD_BENCH__.snapshot());
    const observedRenderer = final.renderer
      || (final.canvasSurfaces > 0 ? 'canvas' : (final.domRows > 0 ? 'dom' : 'unknown'));
    assert.equal(observedRenderer, renderer, `ttyd did not activate ${renderer} renderer`);
    assert(await terminalHas(page, `STRAY_BENCH_BULK_DONE ${token}`));
    return {
      browser: browserName,
      renderer,
      recorded,
      run,
      actualRenderer: observedRenderer,
      rendererSurface: {
        canvas: final.canvasSurfaces,
        domRows: final.domRows,
      },
      firstUsableMs: first.now - first.startedAt,
      termReadyMs: first.termReadyAt == null ? null : first.termReadyAt - first.startedAt,
      firstRenderMs: first.firstRenderAt == null ? null : first.firstRenderAt - first.startedAt,
      firstContentfulPaintMs: first.paints['first-contentful-paint'] ?? null,
      inputMs,
      bulkBufferMs,
      bulkPaintMs,
      renderEvents: final.renderEvents - bulkMark.renders,
      writeEvents: final.writeEvents - bulkMark.writes,
      renderToFrameMs: final.renderToFrame.slice(bulkMark.frameSamples),
      longTaskMs: final.longTaskMs - bulkMark.longTaskMs,
      longTasks: final.longTasks - bulkMark.longTasks,
      browserTaskMs: metricDelta(beforeMetrics, afterMetrics, 'TaskDuration'),
      scriptMs: metricDelta(beforeMetrics, afterMetrics, 'ScriptDuration'),
      layoutMs: metricDelta(beforeMetrics, afterMetrics, 'LayoutDuration'),
      recalcStyleMs: metricDelta(beforeMetrics, afterMetrics, 'RecalcStyleDuration'),
    };
  } catch (error) {
    error.message += `\n[${browserName}/${renderer}] ttyd stderr:\n${ttyd.benchmarkStderr()}`;
    throw error;
  } finally {
    if (context) await context.close().catch(() => {});
    await stopGroup(ttyd);
  }
}

function percentile(values, ratio) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.max(0, Math.ceil(sorted.length * ratio) - 1)];
}

function aggregate(results) {
  const groups = new Map();
  for (const result of results.filter(item => item.recorded)) {
    const key = `${result.browser}/${result.renderer}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(result);
  }
  const fields = [
    'firstUsableMs', 'termReadyMs', 'firstRenderMs', 'firstContentfulPaintMs',
    'bulkBufferMs', 'bulkPaintMs', 'browserTaskMs', 'scriptMs', 'layoutMs',
    'recalcStyleMs', 'longTaskMs',
  ];
  const summary = {};
  for (const [key, rows] of groups) {
    const item = { runs: rows.length };
    for (const field of fields) {
      const values = rows.map(row => row[field]).filter(Number.isFinite);
      item[field] = values.length ? {
        median: percentile(values, 0.5),
        p95: percentile(values, 0.95),
      } : null;
    }
    const inputs = rows.flatMap(row => row.inputMs).filter(Number.isFinite);
    item.inputMs = {
      samples: inputs.length,
      median: percentile(inputs, 0.5),
      p95: percentile(inputs, 0.95),
    };
    summary[key] = item;
  }
  return summary;
}

function rounded(value) {
  return Number.isFinite(value) ? value.toFixed(1) : '—';
}

function printSummary(summary) {
  console.log('\nRecorded medians (ms; lower is better)');
  console.log('engine/renderer'.padEnd(22), 'first'.padStart(9), 'bulk-paint'.padStart(12),
    'input'.padStart(9), 'task'.padStart(9), 'layout'.padStart(9));
  for (const [key, row] of Object.entries(summary)) {
    console.log(
      key.padEnd(22),
      rounded(row.firstUsableMs?.median).padStart(9),
      rounded(row.bulkPaintMs?.median).padStart(12),
      rounded(row.inputMs?.median).padStart(9),
      rounded(row.browserTaskMs?.median).padStart(9),
      rounded(row.layoutMs?.median).padStart(9),
    );
  }
}

async function main() {
  const options = parseArgs(process.argv.slice(2));
  if (options.help) {
    process.stdout.write(usage());
    return;
  }
  for (const command of ['ttyd', 'python3']) {
    const found = spawnSync('sh', ['-c', `command -v ${command}`], { encoding: 'utf8' });
    if (found.status !== 0) throw new Error(`${command} is required`);
  }
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'stray-ttyd-bench-'));
  const index = generatePatchedIndex(temp);
  const results = [];
  try {
    for (const browserName of options.browsers) {
      const browserType = PLAYWRIGHT[browserName];
      const browser = await browserType.launch({ headless: !options.headed });
      try {
        const total = options.warmups + options.iterations;
        for (let run = 0; run < total; run += 1) {
          const order = run % 2 === 0 ? ['dom', 'canvas'] : ['canvas', 'dom'];
          for (const renderer of order) {
            const recorded = run >= options.warmups;
            process.stdout.write(
              `${recorded ? 'measure' : 'warmup'} ${browserName}/${renderer} ${run + 1}/${total} ... `,
            );
            const result = await runOnce({
              browser, browserName, renderer, options, index, recorded, run,
            });
            results.push(result);
            console.log(`first=${rounded(result.firstUsableMs)} bulk=${rounded(result.bulkPaintMs)} input-med=${rounded(percentile(result.inputMs, 0.5))}`);
          }
        }
      } finally {
        await browser.close();
      }
    }
    const summary = aggregate(results);
    const report = {
      schema: 1,
      generatedAt: new Date().toISOString(),
      host: { platform: process.platform, arch: process.arch, node: process.version },
      options,
      summary,
      results,
    };
    printSummary(summary);
    if (options.output) {
      fs.writeFileSync(options.output, JSON.stringify(report, null, 2) + '\n');
      console.log(`\nreport: ${options.output}`);
    } else {
      console.log('\nPass --output=/tmp/ttyd-renderers.json to keep the full report.');
    }
  } finally {
    fs.rmSync(temp, { recursive: true, force: true });
  }
}

module.exports = { freePort, generatePatchedIndex, startTtyd, stopGroup, waitHttp, waitForTerminalText };

if (require.main === module) main().catch(error => {
  console.error(error.stack || error);
  process.exitCode = 1;
});
