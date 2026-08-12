#!/usr/bin/env node

/* Real browser acceptance for the historical "first prompt went to DD-048"
 * regression.  It keeps an old card open, creates a blank Codex card through
 * the same cockpit function the button uses, types into the visible xterm, and
 * proves only the new durable Card receives the turn.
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
    // Source archives do not share the main checkout's node_modules.
  }
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) return require(candidate);
  }
  throw new Error('Playwright is unavailable; install desktop dependencies first.');
}

const { chromium } = loadPlaywright();
const base = process.env.STRAY_TESTBOX_URL || 'http://127.0.0.1:19876';
const container = process.env.STRAY_TESTBOX_CONTAINER || 'stray-testbox';
const firstMarker = `STRAY_DD048_FIRST_PROMPT_${Date.now()}`;
const newName = 'DD-048 验收：空卡首句隔离';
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

function turnStarts(state) {
  return (state.events || []).filter(event => event.type === 'TurnStarted').length;
}

function docker(args) {
  return execFileSync('docker', ['exec', container, ...args], {
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe'],
  }).trim();
}

function inputPromptReady(route) {
  try {
    const holderName = docker([
      'python3',
      '-c',
      [
        'import sqlite3, sys',
        'con = sqlite3.connect("/app/cache/control-plane.sqlite")',
        'row = con.execute(',
        '  "SELECT holder_name FROM terminal_runtime "',
        '  "WHERE identity_key=? OR route_key=?",',
        '  (sys.argv[1], sys.argv[1]),',
        ').fetchone()',
        'print(row[0] if row and row[0] else "")',
      ].join('\n'),
      route,
    ]);
    if (!holderName) return false;
    const panePid = execFileSync(
      'docker',
      [
        'exec',
        '-u',
        'stray',
        container,
        'tmux',
        '-L',
        'stray',
        'display-message',
        '-p',
        '-t',
        holderName,
        '#{pane_pid}',
      ],
      { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] },
    ).trim();
    const ready = docker([
      'python3',
      '-c',
      [
        'import os,sys',
        'root=int(sys.argv[1]); rows={}',
        'for name in os.listdir("/proc"):',
        '  if not name.isdigit(): continue',
        '  try:',
        '    raw=open(f"/proc/{name}/cmdline","rb").read().split(b"\\0")',
        '    stat=open(f"/proc/{name}/stat").read().split(") ",1)[1].split()',
        '    rows[int(name)]=(int(stat[1]),[x.decode(errors="replace") for x in raw if x])',
        '  except Exception: pass',
        'seen={root}; changed=True',
        'while changed:',
        '  changed=False',
        '  for pid,(ppid,argv) in rows.items():',
        '    if ppid in seen and pid not in seen: seen.add(pid); changed=True',
        'ok=any(argv and (os.path.basename(argv[0])=="codex" or (os.path.basename(argv[0])=="node" and any("codex" in x for x in argv[1:]))) for pid,(ppid,argv) in rows.items() if pid in seen)',
        'print("READY" if ok else "WAIT")',
      ].join('\n'),
      panePid,
    ]);
    return ready === 'READY';
  } catch {
    return false;
  }
}

async function main() {
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({
    viewport: { width: 1600, height: 1000 },
  });
  let oldTerminal;
  let dashboard;

  try {
    const old = await timed('create old card', async () =>
      json(
        await context.request.post(`${base}/api/new-session`, {
          data: {
            cwd: '/workspace/sandbox',
            name: 'DD-048 验收：旧卡哨兵',
            agent: 'codex',
            prompt: '',
          },
        }),
        'create old card',
      ),
    );

    oldTerminal = await context.newPage();
    await oldTerminal.goto(base + old.url, {
      waitUntil: 'domcontentloaded',
      timeout: 15_000,
    });
    await poll('old xterm mount', async () => oldTerminal.locator('.xterm').count());
    await poll('old blank input prompt ready', async () =>
      inputPromptReady(old.token),
    20_000);
    const oldReady = await json(
      await context.request.get(
        `${base}/api/card-state?card_id=${encodeURIComponent(old.card_id)}`,
      ),
      'read old blank card',
    );
    const oldTurnCount = turnStarts(oldReady);
    if (
      oldReady.conversation_phase !== 'binding' ||
      oldReady.attention_phase !== 'needs_user' ||
      oldReady.card?.activity_reason !== 'first_prompt' ||
      oldTurnCount !== 0
    ) {
      throw new Error(`old sentinel was not blank: ${JSON.stringify(oldReady)}`);
    }

    const boardBeforePrompt = await json(
      await context.request.get(`${base}/api/data`),
      'read board before first prompt',
    );
    const oldProjection = (boardBeforePrompt.mindmap?.workspaces || [])
      .flatMap(workspace => workspace.initiatives || [])
      .find(card => card.id === old.card_id);
    if (
      oldProjection?.agent_activity !== 'needs_user' ||
      oldProjection?.activity_reason !== 'first_prompt'
    ) {
      throw new Error(
        `interactive blank card was not projected as waiting for first prompt: ` +
        JSON.stringify(oldProjection),
      );
    }

    dashboard = await context.newPage();
    await dashboard.goto(base, {
      waitUntil: 'domcontentloaded',
      timeout: 15_000,
    });
    await dashboard.waitForFunction(
      () => typeof window.startNewSession === 'function' &&
        typeof window.openTerminal === 'function',
    );
    await timed('activate old workbench tab', async () => {
      await dashboard.evaluate(
        sid => window.openTerminal(null, sid),
        old.token,
      );
      await dashboard.waitForFunction(
        sid => document.querySelector('#termModal')?.dataset.sid === sid,
        old.token,
      );
    });

    await timed('create blank card through cockpit', async () => {
      await dashboard.evaluate(
        ({ name }) => window.startNewSession(
          '/workspace/sandbox',
          { agent: 'codex', name, prompt: '' },
        ),
        { name: newName },
      );
      await dashboard.waitForFunction(
        oldSid => {
          const modal = document.querySelector('#termModal');
          return modal?.dataset.sid && modal.dataset.sid !== oldSid;
        },
        old.token,
      );
    });

    const pendingRoute = await dashboard.locator('#termModal').getAttribute('data-sid');
    if (!pendingRoute || !pendingRoute.startsWith('new-')) {
      throw new Error(`blank Codex card did not activate token route: ${pendingRoute}`);
    }
    const freshFrame = dashboard.locator(
      `iframe[data-sid="${pendingRoute}"]:not(.off)`,
    );
    await freshFrame.waitFor({ state: 'attached' });
    const fresh = freshFrame.contentFrame();
    await poll('blank Codex xterm ready', async () => fresh.locator('.xterm').count());
    await poll('blank Codex input prompt ready', async () =>
      inputPromptReady(pendingRoute),
    20_000);

    await timed('submit first prompt to visible active route', async () => {
      const active = await dashboard.locator('#termModal').getAttribute('data-sid');
      if (active !== pendingRoute) {
        throw new Error(`visible route changed before first prompt: ${active}`);
      }
      await poll(
        'active holder ready for first prompt',
        async () => {
          const response = await context.request.post(`${base}/api/send`, {
            data: { sid: active, text: firstMarker },
          });
          if (response.ok()) return response.json();
          if (response.status() === 409) return null;
          throw new Error(
            `first prompt: HTTP ${response.status()} ${await response.text()}`,
          );
        },
        20_000,
      );
    });

    const result = await timed('bind and complete only new card', async () =>
      poll(
        'first prompt completion',
        async () => {
          const cards = await json(
            await context.request.get(`${base}/api/cards`),
            'read cards',
          );
          const freshCard = cards.cards.find(card => card.name === newName);
          if (!freshCard?.current_session_id) return null;
          const newState = await json(
            await context.request.get(
              `${base}/api/card-state?card_id=${encodeURIComponent(freshCard.id)}`,
            ),
            'read new card',
          );
          const oldState = await json(
            await context.request.get(
              `${base}/api/card-state?card_id=${encodeURIComponent(old.card_id)}`,
            ),
            're-read old card',
          );
          return newState.conversation_phase === 'bound' &&
            turnStarts(newState) === 1
            ? { freshCard, newState, oldState }
            : null;
        },
        120_000,
      ),
    );

    if (turnStarts(result.oldState) !== oldTurnCount) {
      throw new Error(
        `old card received fresh prompt: ${JSON.stringify(result.oldState.events)}`,
      );
    }
    if (result.newState.card.id === old.card_id) {
      throw new Error('new prompt reused the old durable Card');
    }
    if (turnStarts(result.newState) !== 1) {
      throw new Error(
        `new card did not receive exactly one turn: ${JSON.stringify(result.newState.events)}`,
      );
    }

    const activeRoute = await dashboard.locator('#termModal').getAttribute('data-sid');
    if (
      activeRoute !== pendingRoute &&
      activeRoute !== result.freshCard.current_session_id
    ) {
      throw new Error(`active workbench jumped to unrelated route: ${activeRoute}`);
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
      old_card_id: old.card_id,
      old_session_id: oldReady.card.current_session_id,
      old_turns_before: oldTurnCount,
      old_turns_after: turnStarts(result.oldState),
      new_card_id: result.freshCard.id,
      new_session_id: result.freshCard.current_session_id,
      launch_route: pendingRoute,
      active_route: activeRoute,
      new_turns: turnStarts(result.newState),
      audit: control.audit,
      timings,
    }, null, 2));
  } finally {
    await dashboard?.close().catch(() => {});
    await oldTerminal?.close().catch(() => {});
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
