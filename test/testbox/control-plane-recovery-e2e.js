#!/usr/bin/env node

/* Real DD-048 recovery acceptance.
 *
 * This test deliberately kills each half of the browser terminal chain:
 *
 *   Agent inside tmux holder -> ttyd adapter -> browser
 *
 * Losing ttyd must reattach to the one existing Agent. Losing the holder may
 * resume the durable session, but must preserve Card/Session/Terminal identity
 * and leave exactly one driver. A unit test cannot prove any of those process
 * boundaries, so this script runs only against the disposable Docker testbox.
 */

const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { performance } = require('node:perf_hooks');

function loadPlaywright() {
  const candidates = [
    process.env.STRAY_PLAYWRIGHT_MODULE,
    path.resolve(__dirname, '../../desktop/node_modules/playwright'),
  ].filter(Boolean);
  try {
    const commonDir = execFileSync(
      'git',
      ['-C', __dirname, 'rev-parse', '--path-format=absolute', '--git-common-dir'],
      { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] },
    ).trim();
    candidates.push(
      path.join(path.dirname(commonDir), 'desktop/node_modules/playwright'),
    );
  } catch {
    // A source archive has no shared worktree dependency directory.
  }
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) return require(candidate);
  }
  throw new Error('Playwright is unavailable; install desktop dependencies first.');
}

const { chromium } = loadPlaywright();
const base = process.env.STRAY_TESTBOX_URL || 'http://127.0.0.1:19876';
const container = process.env.STRAY_TESTBOX_CONTAINER || 'stray-testbox';
const marker = `STRAY_DD048_RECOVERY_${Date.now()}`;
const timings = [];

const wait = milliseconds =>
  new Promise(resolve => setTimeout(resolve, milliseconds));

async function timed(phase, operation) {
  const started = performance.now();
  try {
    return await operation();
  } finally {
    timings.push({
      phase,
      milliseconds: Math.round(performance.now() - started),
    });
  }
}

async function poll(label, operation, timeout = 90_000) {
  const deadline = performance.now() + timeout;
  let last = null;
  while (performance.now() < deadline) {
    try {
      const result = await operation();
      if (result) return result;
      last = result;
    } catch (error) {
      last = error.message;
    }
    await wait(200);
  }
  throw new Error(`${label} timed out; last=${JSON.stringify(last)}`);
}

async function json(response, label) {
  if (!response.ok()) {
    throw new Error(`${label}: HTTP ${response.status()} ${await response.text()}`);
  }
  return response.json();
}

function docker(args, options = {}) {
  const values = [...args];
  const execOptions = [];
  if (values[0] === '-u') execOptions.push(values.shift(), values.shift());
  return execFileSync(
    'docker',
    ['exec', ...execOptions, container, ...values],
    {
      encoding: 'utf8',
      stdio: options.stdio || ['ignore', 'pipe', 'pipe'],
    },
  ).trim();
}

function registry() {
  const script = [
    'import json, sqlite3',
    'con = sqlite3.connect("/app/cache/control-plane.sqlite")',
    'con.row_factory = sqlite3.Row',
    'rows = con.execute("""',
    'SELECT r.*, c.current_attempt_id AS attempt_id',
    'FROM terminal_runtime r',
    'LEFT JOIN cards c ON c.id = r.card_id',
    '""").fetchall()',
    'out = {}',
    'for row in rows:',
    '    value = dict(row)',
    '    value["holder"] = value.pop("holder_kind")',
    '    value["name"] = value.pop("holder_name")',
    '    out[value["identity_key"]] = value',
    'print(json.dumps(out))',
  ].join('\n');
  return JSON.parse(docker(['python3', '-c', script]) || '{}');
}

function holderSessions() {
  const output = docker([
    '-u',
    'stray',
    'tmux',
    '-L',
    'stray',
    'list-sessions',
    '-F',
    '#{session_name}',
  ]);
  return output ? output.split('\n').filter(Boolean) : [];
}

function holderPanes() {
  const output = docker([
    '-u',
    'stray',
    'tmux',
    '-L',
    'stray',
    'list-panes',
    '-a',
    '-F',
    '#{session_name}|#{pane_pid}|#{pane_current_command}',
  ]);
  return output ? output.split('\n').filter(Boolean) : [];
}

function driverSnapshot(name) {
  return {
    sessions: holderSessions().filter(session => session === name),
    panes: holderPanes().filter(pane => pane.startsWith(`${name}|`)),
  };
}

function hasExactlyOneDriver(name) {
  const snapshot = driverSnapshot(name);
  return snapshot.sessions.length === 1 && snapshot.panes.length === 1;
}

function killPid(pid) {
  docker(['sh', '-lc', `kill -TERM ${Number(pid)}`]);
}

function processIsRunning(pid) {
  try {
    const state = docker([
      'python3',
      '-c',
      'from pathlib import Path; import sys; ' +
        'p=Path(sys.argv[1]); ' +
        's=p.read_text().split(") ",1)[1].split()[0] if p.exists() else "X"; ' +
        'raise SystemExit(0 if s not in ("X","Z") else 1)',
      `/proc/${Number(pid)}/stat`,
    ]);
    return state === '';
  } catch {
    return false;
  }
}

function killHolder(name) {
  docker(['-u', 'stray', 'tmux', '-L', 'stray', 'kill-session', '-t', name]);
}

function oneEntryFor(sid) {
  const entries = registry();
  const entry = entries[sid];
  if (!entry) {
    throw new Error(
      `terminal registry lost bound sid ${sid}: ${JSON.stringify(entries)}`,
    );
  }
  return entry;
}

function assertIdentity(label, expected, actual) {
  for (const key of ['card_id', 'terminal_id', 'attempt_id', 'generation']) {
    if (actual[key] !== expected[key]) {
      throw new Error(
        `${label} changed ${key}: ${expected[key]} -> ${actual[key]}`,
      );
    }
  }
}

async function mountTerminal(context, url, expectedText) {
  const page = await context.newPage();
  await page.goto(base + url, {
    waitUntil: 'domcontentloaded',
    timeout: 15_000,
  });
  await poll('recovered xterm mount', async () => page.locator('.xterm').count());
  await poll(
    'recovered holder repaint',
    async () => {
      const text = await page.locator('body').innerText().catch(() => '');
      return text.includes(expectedText) ? text : null;
    },
    20_000,
  );
  return page;
}

async function main() {
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({
    viewport: { width: 1600, height: 1000 },
  });
  const pages = [];

  try {
    const created = await timed('create real Codex card', async () =>
      json(
        await context.request.post(`${base}/api/new-session`, {
          data: {
            cwd: '/workspace/sandbox',
            name: 'DD-048 验收：终端双层恢复',
            agent: 'codex',
            prompt: `Reply exactly ${marker} and do not modify files.`,
          },
        }),
        'create card',
      ),
    );

    pages.push(await timed('mount initial ttyd', async () =>
      mountTerminal(context, created.url, 'OpenAI Codex'),
    ));

    const ready = await timed('bind and complete real turn', async () =>
      poll(
        'real Codex completion',
        async () => {
          const state = await json(
            await context.request.get(
              `${base}/api/card-state?card_id=${encodeURIComponent(created.card_id)}`,
            ),
            'read card state',
          );
          const text = await pages[0].locator('body').innerText().catch(() => '');
          return state.conversation_phase === 'bound' &&
            state.attention_phase === 'done_unread' &&
            text.includes(marker)
            ? state
            : null;
        },
        120_000,
      ),
    );

    const sid = ready.card.current_session_id;
    const original = await poll('token to session terminal handoff', async () => {
      await json(
        await context.request.post(`${base}/api/terminals`, { data: {} }),
        'reconcile terminal registry',
      );
      try {
        return oneEntryFor(sid);
      } catch {
        return null;
      }
    });
    if (!hasExactlyOneDriver(original.name)) {
      throw new Error(
        `baseline card must have one driver: ` +
        JSON.stringify(driverSnapshot(original.name)),
      );
    }

    const reattached = await timed('kill ttyd and reattach live holder', async () => {
      killPid(original.pid);
      await poll('old ttyd exit', async () => {
        return !processIsRunning(original.pid);
      });
      const response = await json(
        await context.request.post(`${base}/api/terminal`, {
          data: { sid },
        }),
        'reattach terminal adapter',
      );
      if (!response.reattached || response.mode) {
        throw new Error(`adapter loss resumed Agent: ${JSON.stringify(response)}`);
      }
      const entry = oneEntryFor(sid);
      assertIdentity('adapter reattach', original, entry);
      if (entry.name !== original.name || entry.pid === original.pid) {
        throw new Error(`adapter identity did not recover: ${JSON.stringify(entry)}`);
      }
      pages.push(await mountTerminal(context, response.url, marker));
      if (!hasExactlyOneDriver(entry.name)) {
        throw new Error('adapter recovery created a second Agent holder');
      }
      return { response, entry };
    });

    const resumed = await timed('kill holder and resume durable session', async () => {
      killHolder(reattached.entry.name);
      const response = await json(
        await context.request.post(`${base}/api/terminal`, {
          data: { sid },
        }),
        'resume after holder loss',
      );
      if (response.mode !== 'resume' || response.reattached) {
        throw new Error(`holder loss did not use resume: ${JSON.stringify(response)}`);
      }
      const entry = oneEntryFor(sid);
      assertIdentity('holder resume', original, entry);
      if (entry.name === reattached.entry.name) {
        throw new Error('holder recovery did not replace the dead holder');
      }
      pages.push(await mountTerminal(context, response.url, 'OpenAI Codex'));
      await poll('exactly one resumed holder', async () => {
        try {
          return hasExactlyOneDriver(entry.name);
        } catch {
          return false;
        }
      });
      return { response, entry };
    });

    const finalState = await json(
      await context.request.get(
        `${base}/api/card-state?card_id=${encodeURIComponent(created.card_id)}`,
      ),
      'read final card state',
    );
    if (
      finalState.card.id !== created.card_id ||
      finalState.card.current_session_id !== sid ||
      finalState.terminal.id !== original.terminal_id ||
      finalState.attempt.phase !== 'ready'
    ) {
      throw new Error(`durable identity changed: ${JSON.stringify(finalState)}`);
    }

    const control = await json(
      await context.request.get(`${base}/api/control-plane`),
      'audit control plane',
    );
    if (!control.audit?.ok) {
      throw new Error(`control-plane audit failed: ${JSON.stringify(control.audit)}`);
    }

    console.table(timings);
    console.log(JSON.stringify({
      ok: true,
      base,
      card_id: created.card_id,
      session_id: sid,
      terminal_id: original.terminal_id,
      original_holder: original.name,
      reattached_holder: reattached.entry.name,
      resumed_holder: resumed.entry.name,
      holder_sessions: holderSessions(),
      holder_panes: holderPanes(),
      audit: control.audit,
      timings,
    }, null, 2));
  } finally {
    await Promise.all(pages.map(page => page.close().catch(() => {})));
    await context.close();
    await browser.close();
  }
}

main().then(
  () => process.exit(0),
  error => {
    console.error(error);
    process.exit(1);
  },
);
