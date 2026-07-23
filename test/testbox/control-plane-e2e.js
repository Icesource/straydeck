#!/usr/bin/env node

const { performance } = require('node:perf_hooks');
const { chromium } = require('../../desktop/node_modules/playwright');

const base = process.env.STRAY_TESTBOX_URL || 'http://127.0.0.1:19876';
const screenshot = process.env.STRAY_E2E_SCREENSHOT;
const marker = `STRAY_DD048_READY_${Date.now()}`;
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
            name: 'DD-048 真实生命周期 E2E',
            agent: 'codex',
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
    if (
      stateBefore.conversation_phase !== 'binding' ||
      stateBefore.attempt.phase !== 'waiting_session'
    ) {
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

    const bound = await timed('bind real Codex SessionStart', async () =>
      poll('SessionStart bind', async () => {
        const text = await terminal.locator('body').innerText().catch(() => '');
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

    const completed = await timed('complete real Codex turn', async () =>
      poll(
        'real prompt completion',
        async () => {
          const text = await terminal.locator('body').innerText().catch(() => '');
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
