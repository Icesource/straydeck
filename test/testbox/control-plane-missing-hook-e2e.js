#!/usr/bin/env node

/* Real Codex acceptance for a lost SessionStart hook.
 *
 * Hooks are the primary identity channel. This test removes only SessionStart,
 * launches one blank card in a unique cwd, and sends the first prompt through
 * the launch token (Codex does not create a rollout before that first prompt).
 * The server must then conservatively discover the one matching rollout and
 * bind it. A second turn proves UserPromptSubmit/Stop continue through the real
 * adapter after recovery.
 */

const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { performance } = require('node:perf_hooks');
const { terminalText } = require('./terminal-text');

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
const nonce = Date.now();
const cwd = `/workspace/sandbox/dd048-missing-hook-${nonce}`;
const bootstrapMarker = `STRAY_DD048_FALLBACK_BOOTSTRAP_${nonce}`;
const recoveredMarker = `STRAY_DD048_FALLBACK_RECOVERED_${nonce}`;
const hooksPath = '/home/stray/.codex/hooks.json';
const hooksBackup = `/tmp/dd048-hooks-${nonce}.json`;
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

function docker(args) {
  return execFileSync('docker', ['exec', container, ...args], {
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe'],
  }).trim();
}

function removeSessionStartHook() {
  docker(['cp', hooksPath, hooksBackup]);
  docker([
    'python3',
    '-c',
    [
      'import json,sys',
      'path=sys.argv[1]',
      'doc=json.load(open(path, encoding="utf-8"))',
      'doc.setdefault("hooks", {}).pop("SessionStart", None)',
      'open(path, "w", encoding="utf-8").write(',
      '  json.dumps(doc, ensure_ascii=False, indent=2) + "\\n")',
    ].join('\n'),
    hooksPath,
  ]);
}

function restoreHooks() {
  try {
    docker(['cp', hooksBackup, hooksPath]);
  } catch {
    // Preserve the original acceptance failure if the container was stopped.
  }
}

function assertCodexEnvironment(text) {
  if (/login expired|not logged in|run \/login/i.test(text)) {
    throw new Error('Codex credentials in the testbox are expired');
  }
  // A healthy Codex TUI can advertise an available usage-limit reset.
  if (/usage limit(?!\s+resets? available)|rate limit(?:ed)?|quota exceeded/i.test(text)) {
    throw new Error('Codex testbox account cannot run the acceptance turn');
  }
}

async function main() {
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({
    viewport: { width: 1600, height: 1000 },
  });
  let terminal;

  try {
    docker(['install', '-d', '-o', 'stray', '-g', 'stray', cwd]);
    removeSessionStartHook();

    const created = await timed('create blank card without SessionStart', async () =>
      json(
        await context.request.post(`${base}/api/new-session`, {
          data: {
            cwd,
            name: 'DD-048 验收：SessionStart 丢失恢复',
            agent: 'codex',
            prompt: '',
          },
        }),
        'create blank card',
      ),
    );

    terminal = await context.newPage();
    await timed('mount real ttyd', async () => {
      await terminal.goto(base + created.url, {
        waitUntil: 'domcontentloaded',
        timeout: 15_000,
      });
      await poll('xterm mount', async () => terminal.locator('.xterm').count());
    });

    await timed('send first prompt through launch token', async () => {
      await poll(
        'token-owned holder ready',
        async () => {
          const text = await terminalText(terminal);
          assertCodexEnvironment(text);
          const response = await context.request.post(`${base}/api/send`, {
            data: {
              sid: created.token,
              text: `Reply exactly ${bootstrapMarker} and do not modify files.`,
            },
          });
          if (response.ok()) return response.json();
          if (response.status() === 409) return null;
          throw new Error(
            `send bootstrap prompt: HTTP ${response.status()} ${await response.text()}`,
          );
        },
        20_000,
      );
    });

    const bound = await timed('discover unique rollout and bind card', async () =>
      poll(
        'fallback Session binding',
        async () => {
          const text = await terminalText(terminal);
          assertCodexEnvironment(text);
          await json(
            await context.request.post(`${base}/api/terminals`, { data: {} }),
            'reconcile terminals',
          );
          const state = await json(
            await context.request.get(
              `${base}/api/card-state?card_id=${encodeURIComponent(created.card_id)}`,
            ),
            'read fallback binding state',
          );
          return state.conversation_phase === 'bound' &&
            state.attempt?.phase === 'ready' &&
            state.card?.current_session_id
            ? state
            : null;
        },
        30_000,
      ),
    );

    await poll(
      'bootstrap response',
      async () => {
        const text = await terminalText(terminal);
        assertCodexEnvironment(text);
        return text.includes(bootstrapMarker) ? text : null;
      },
      120_000,
    );

    const sessionBound = (bound.events || []).find(
      event =>
        event.type === 'ConversationBound' &&
        event.payload?.sid === bound.card.current_session_id,
    );
    if (!sessionBound) {
      throw new Error(`fallback binding event missing: ${JSON.stringify(bound.events)}`);
    }

    await timed('send first prompt through recovered sid', async () => {
      await poll(
        'bound holder route',
        async () => {
          const response = await context.request.post(`${base}/api/send`, {
            data: {
              sid: bound.card.current_session_id,
              text: `Reply exactly ${recoveredMarker} and do not modify files.`,
            },
          });
          if (response.ok()) return response.json();
          if (response.status() === 409) {
            await context.request.post(`${base}/api/terminals`, { data: {} });
            return null;
          }
          throw new Error(
            `send first prompt: HTTP ${response.status()} ${await response.text()}`,
          );
        },
        20_000,
      );
    });

    const completed = await timed('complete recovered Codex turn', async () =>
      poll(
        'recovered turn completion',
        async () => {
          const text = await terminalText(terminal);
          assertCodexEnvironment(text);
          const state = await json(
            await context.request.get(
              `${base}/api/card-state?card_id=${encodeURIComponent(created.card_id)}`,
            ),
            'read completion state',
          );
          return state.attention_phase === 'done_unread' &&
            text.includes(recoveredMarker)
            ? state
            : null;
        },
        120_000,
      ),
    );

    const turns = (completed.events || []).filter(
      event => event.type === 'TurnStarted',
    );
    if (turns.length !== 1) {
      throw new Error(
        `expected one hook-observed turn after recovery, got ${JSON.stringify(turns)}`,
      );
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
      session_id: bound.card.current_session_id,
      fallback_event_id: sessionBound.event_id,
      turns: turns.length,
      audit: control.audit,
      timings,
    }, null, 2));
  } finally {
    restoreHooks();
    await terminal?.close().catch(() => {});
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
