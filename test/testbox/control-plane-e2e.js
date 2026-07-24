#!/usr/bin/env node

const { performance } = require('node:perf_hooks');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

function loadPlaywright() {
  const candidates = [
    process.env.STRAY_PLAYWRIGHT_MODULE,
    path.resolve(__dirname, '../../desktop/node_modules/playwright'),
  ].filter(Boolean);

  try {
    const commonDir = execFileSync(
      'git',
      [
        '-C',
        __dirname,
        'rev-parse',
        '--path-format=absolute',
        '--git-common-dir',
      ],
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
  throw new Error(
    'Playwright is unavailable. Run `npm install` in desktop/, or set ' +
      'STRAY_PLAYWRIGHT_MODULE to an installed Playwright module.',
  );
}

const { chromium } = loadPlaywright();

const base = process.env.STRAY_TESTBOX_URL || 'http://127.0.0.1:19876';
const agent = process.env.STRAY_E2E_AGENT || 'codex';
if (!['claude', 'codex'].includes(agent)) {
  throw new Error(`STRAY_E2E_AGENT must be claude or codex, got ${agent}`);
}
const screenshot = process.env.STRAY_E2E_SCREENSHOT;
const marker = `STRAY_DD048_${agent.toUpperCase()}_READY_${Date.now()}`;
const timings = [];

const wait = milliseconds =>
  new Promise(resolve => setTimeout(resolve, milliseconds));

async function timed(label, operation) {
  const started = performance.now();
  try {
    return await operation();
  } finally {
    timings.push({
      phase: label,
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
    await wait(250);
  }
  throw new Error(`${label} timed out; last=${JSON.stringify(last)}`);
}

async function json(response, label) {
  if (!response.ok()) {
    throw new Error(`${label} failed: HTTP ${response.status()} ${await response.text()}`);
  }
  return response.json();
}

function assertAgentEnvironment(text) {
  if (/login expired|not logged in|run \/login/i.test(text)) {
    throw new Error(
      `${agent} credentials in the testbox are expired; authenticate on the ` +
      'host and recreate the testbox',
    );
  }
  if (/usage limit|rate limit|quota exceeded/i.test(text)) {
    throw new Error(`${agent} testbox account cannot run the acceptance turn`);
  }
}

async function main() {
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({
    viewport: { width: 1600, height: 1000 },
  });
  let terminal;

  try {
    const created = await timed('create durable card shell', async () =>
      json(
        await context.request.post(`${base}/api/new-session`, {
          data: {
            cwd: '/workspace/sandbox',
            name: `DD-048 ${agent} 真实生命周期 E2E`,
            agent,
            prompt: `Reply exactly ${marker} and do not modify files.`,
          },
        }),
        'create card',
      ),
    );

    const stateBefore = await json(
      await context.request.get(
        `${base}/api/card-state?card_id=${encodeURIComponent(created.card_id)}`,
      ),
      'read initial card state',
    );
    const initialAttemptPhase = stateBefore.attempt?.phase;
    const initialStateIsDurable =
      stateBefore.card?.id === created.card_id &&
      (
        (
          stateBefore.conversation_phase === 'binding' &&
          [
            'queued',
            'provisioning_worktree',
            'spawning_holder',
            'spawning_terminal',
            'starting_agent',
            'waiting_session',
          ].includes(initialAttemptPhase)
        ) ||
        (
          stateBefore.conversation_phase === 'bound' &&
          initialAttemptPhase === 'ready' &&
          stateBefore.card.current_session_id
        )
      );
    if (!initialStateIsDurable) {
      throw new Error(
        `card was not durable before runtime: ${JSON.stringify(stateBefore)}`,
      );
    }

    terminal = await context.newPage();
    await timed('mount real ttyd', async () => {
      await terminal.goto(base + created.url, {
        waitUntil: 'domcontentloaded',
        timeout: 15_000,
      });
      await poll('xterm mount', async () => terminal.locator('.xterm').count());
    });

    const bound = await timed(`bind real ${agent} SessionStart`, async () =>
      poll('SessionStart bind', async () => {
        const text = await terminal.locator('body').innerText().catch(() => '');
        assertAgentEnvironment(text);
        if (/do you trust|trust this (folder|directory|project)/i.test(text)) {
          throw new Error(
            'testbox Codex project is not trusted; rebuild the testbox image',
          );
        }
        const state = await json(
          await context.request.get(
            `${base}/api/card-state?card_id=${encodeURIComponent(created.card_id)}`,
          ),
          'read binding state',
        );
        return state.conversation_phase === 'bound' ? state : null;
      }),
    );

    const completed = await timed(`complete real ${agent} turn`, async () =>
      poll(
        'real prompt completion',
        async () => {
          const text = await terminal.locator('body').innerText().catch(() => '');
          assertAgentEnvironment(text);
          const state = await json(
            await context.request.get(
              `${base}/api/card-state?card_id=${encodeURIComponent(created.card_id)}`,
            ),
            'read completion state',
          );
          return state.attention_phase === 'done_unread' && text.includes(marker)
            ? state
            : null;
        },
        120_000,
      ),
    );

    const reopened = await timed('close and reopen same workbench tab', async () => {
      const cards = await json(
        await context.request.get(`${base}/api/cards`),
        'read workbench',
      );
      const eventSuffix = `${created.card_id}::${Date.now()}`;
      const closed = await json(
        await context.request.post(`${base}/api/cards/close`, {
          data: {
            card_id: created.card_id,
            expected_revision: cards.workbench.revision,
            event_id: `e2e::close::${eventSuffix}`,
          },
        }),
        'close card tab',
      );
      if (
        !closed.runtime_preserved ||
        closed.workbench.open_card_ids.includes(created.card_id)
      ) {
        throw new Error(`close did not preserve runtime: ${JSON.stringify(closed)}`);
      }

      const opened = await json(
        await context.request.post(`${base}/api/cards/open`, {
          data: {
            card_id: created.card_id,
            expected_revision: closed.workbench.revision,
            event_id: `e2e::reopen::${eventSuffix}`,
          },
        }),
        'reopen card tab',
      );
      if (
        opened.card_id !== created.card_id ||
        !opened.url ||
        opened.state.card.current_session_id !==
          bound.card.current_session_id
      ) {
        throw new Error(
          `reopen lost card, session, or terminal identity: ${JSON.stringify(opened)}`,
        );
      }
      return opened;
    });

    const controlPlane = await json(
      await context.request.get(`${base}/api/control-plane`),
      'audit control plane',
    );
    if (!controlPlane.audit || !controlPlane.audit.ok) {
      throw new Error(
        `control-plane audit failed: ${JSON.stringify(controlPlane.audit)}`,
      );
    }

    if (screenshot) {
      await terminal.screenshot({ path: screenshot, fullPage: true });
    }

    console.table(timings);
    console.log(
      JSON.stringify(
        {
          ok: true,
          base,
          agent,
          card_id: created.card_id,
          session_id: bound.card.current_session_id,
          terminal_id: completed.terminal.id,
          reopened_url: reopened.url,
          audit: controlPlane.audit,
          timings,
        },
        null,
        2,
      ),
    );
  } finally {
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
