#!/usr/bin/env node

const { performance } = require('node:perf_hooks');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { terminalText } = require('./terminal-text');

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
const clearMarker = `STRAY_DD048_${agent.toUpperCase()}_CLEAR_${Date.now()}`;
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

async function expectJsonStatus(response, expected, label) {
  const body = await response.json().catch(async () => ({
    raw: await response.text(),
  }));
  if (response.status() !== expected) {
    throw new Error(
      `${label} returned HTTP ${response.status()}, expected ${expected}: ` +
        JSON.stringify(body),
    );
  }
  return body;
}

function assertAgentEnvironment(text) {
  if (/login expired|not logged in|run \/login/i.test(text)) {
    throw new Error(
      `${agent} credentials in the testbox are expired; authenticate on the ` +
      'host and recreate the testbox',
    );
  }
  // Codex may advertise an available usage-limit reset in a healthy TUI.
  // Preserve real quota detection without treating that offer as exhaustion.
  if (/usage limit(?!\s+resets? available)|rate limit(?:ed)?|quota exceeded/i.test(text)) {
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

    if (Boolean(created.prompt_pending) !== (agent === 'codex')) {
      throw new Error(
        `initial prompt delivery contract is wrong: ${JSON.stringify(created)}`,
      );
    }
    if (created.prompt_pending) {
      await timed('send initial prompt through launch token', async () =>
        poll('token-owned holder ready', async () => {
          const text = await terminalText(terminal);
          assertAgentEnvironment(text);
          const response = await context.request.post(`${base}/api/send`, {
            data: {
              sid: created.token,
              text: `Reply exactly ${marker} and do not modify files.`,
            },
          });
          if (response.ok()) return response.json();
          const body = await response.json().catch(() => ({}));
          if (response.status() === 409 && body.retryable) return null;
          throw new Error(
            `send initial prompt: HTTP ${response.status()} ${JSON.stringify(body)}`,
          );
        }, 30_000),
      );
    }

    const bound = await timed(`bind real ${agent} SessionStart`, async () =>
      poll('SessionStart bind', async () => {
        const text = await terminalText(terminal);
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
          const text = await terminalText(terminal);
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

    const cleared = await timed('/clear keeps Card and live work surface', async () => {
      const oldSid = completed.card.current_session_id;
      const oldHolder = (completed.card.holders || []).find(holder =>
        ['reserved', 'active'].includes(holder.state),
      );
      const beforeTerminals = await json(
        await context.request.post(`${base}/api/terminals`, { data: {} }),
        'list terminal before clear',
      );
      const oldTerminal = (beforeTerminals.terminals || []).find(
        item => item.sid === oldSid,
      );
      if (!oldTerminal) {
        throw new Error(`current terminal missing before /clear: ${oldSid}`);
      }
      await poll('completed TUI prompt surface', async () => {
        const text = await terminalText(terminal);
        assertAgentEnvironment(text);
        return text.includes(marker) && /(^|\n)\s*[›❯]\s+/m.test(text)
          ? text
          : null;
      });
      const sent = await context.request.post(`${base}/api/send`, {
        data: { sid: oldSid, text: '/clear' },
      });
      if (!sent.ok()) {
        throw new Error(
          `/clear send failed: HTTP ${sent.status()} ${await sent.text()}`,
        );
      }
      // Codex creates the replacement rollout lazily on the first prompt after
      // /clear. Keep using the old SID as a compatibility route during this
      // blank-context gap; SessionStart will atomically rebind the same holder.
      await poll('cleared TUI prompt surface', async () => {
        const text = await terminalText(terminal);
        assertAgentEnvironment(text);
        return !text.includes(marker) && /(^|\n)\s*[›❯]\s+/m.test(text)
          ? text
          : null;
      });
      const firstPrompt = await context.request.post(`${base}/api/send`, {
        data: {
          sid: oldSid,
          text: `Reply exactly ${clearMarker} and do not modify files.`,
        },
      });
      if (!firstPrompt.ok()) {
        throw new Error(
          `first prompt after /clear failed: HTTP ${firstPrompt.status()} ` +
            await firstPrompt.text(),
        );
      }

      return poll('/clear Session rollover', async () => {
        const text = await terminalText(terminal);
        assertAgentEnvironment(text);
        const state = await json(
          await context.request.get(
            `${base}/api/card-state?card_id=${encodeURIComponent(created.card_id)}`,
          ),
          'read cleared card state',
        );
        const newSid = state.card?.current_session_id;
        const sessions = state.card?.sessions || [];
        const currentSession = sessions.find(item => item.sid === newSid);
        const liveHolders = (state.card?.holders || []).filter(holder =>
          ['reserved', 'active'].includes(holder.state),
        );
        if (
          !newSid ||
          newSid === oldSid ||
          currentSession?.source !== 'clear' ||
          state.attention_phase !== 'done_unread' ||
          !text.includes(clearMarker) ||
          liveHolders.length !== 1 ||
          liveHolders[0].id !== oldHolder?.id
        ) {
          return null;
        }
        const terminals = await json(
          await context.request.post(`${base}/api/terminals`, { data: {} }),
          'list terminal after clear',
        );
        const currentTerminal = (terminals.terminals || []).find(
          item => item.sid === newSid,
        );
        if (!currentTerminal || currentTerminal.url !== oldTerminal.url) {
          return null;
        }
        return { state, terminal: currentTerminal, oldSid, newSid };
      }, 120_000);
    });
    const currentSid = cleared.newSid;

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
        opened.state.card.current_session_id !== currentSid
      ) {
        throw new Error(
          `reopen lost card, session, or terminal identity: ${JSON.stringify(opened)}`,
        );
      }
      return opened;
    });

    const hibernated = await timed('complete card and converge runtime to hibernated', async () => {
      const response = await json(
        await context.request.post(`${base}/api/complete-card`, {
          data: {
            id: created.card_id,
            event_id: `e2e::complete::${created.card_id}::${Date.now()}`,
          },
        }),
        'complete card',
      );
      if (response.runtime_policy !== 'hibernated') {
        throw new Error(`completion did not hibernate card: ${JSON.stringify(response)}`);
      }
      return poll('hibernated runtime convergence', async () => {
        const state = await json(
          await context.request.get(
            `${base}/api/card-state?card_id=${encodeURIComponent(created.card_id)}`,
          ),
          'read hibernated card state',
        );
        const liveHolders = (state.card?.holders || []).filter(holder =>
          ['reserved', 'active'].includes(holder.state),
        );
        return state.card?.work_state === 'archived' &&
          state.card?.runtime_policy === 'hibernated' &&
          liveHolders.length === 0
          ? state
          : null;
      });
    });

    await terminal.close();
    terminal = null;

    const history = await timed('open hibernated card as read-only history', async () => {
      const cards = await json(
        await context.request.get(`${base}/api/cards`),
        'read hibernated workbench',
      );
      const opened = await json(
        await context.request.post(`${base}/api/cards/open`, {
          data: {
            card_id: created.card_id,
            expected_revision: cards.workbench.revision,
            event_id: `e2e::history::${created.card_id}::${Date.now()}`,
          },
        }),
        'open hibernated history',
      );
      if (
        opened.presentation !== 'history' ||
        opened.read_only !== true ||
        opened.can_continue !== false ||
        opened.url !== null ||
        opened.state.card.current_session_id !== currentSid
      ) {
        throw new Error(`hibernated card was not read-only history: ${JSON.stringify(opened)}`);
      }
      return opened;
    });

    const blockedTerminal = await expectJsonStatus(
      await context.request.post(`${base}/api/terminal`, {
        data: { sid: currentSid },
      }),
      409,
      'start terminal while hibernated',
    );
    if (blockedTerminal.error !== 'card_hibernated') {
      throw new Error(`terminal did not fail closed: ${JSON.stringify(blockedTerminal)}`);
    }
    const blockedSend = await expectJsonStatus(
      await context.request.post(`${base}/api/send`, {
        data: {
          sid: currentSid,
          text: 'this message must never reach a hibernated Agent',
        },
      }),
      409,
      'send while hibernated',
    );
    if (blockedSend.error !== 'card_hibernated') {
      throw new Error(`send did not fail closed: ${JSON.stringify(blockedSend)}`);
    }

    const resumed = await timed('restore card and resume original session once', async () => {
      const restored = await json(
        await context.request.post(`${base}/api/unarchive`, {
          data: {
            id: created.card_id,
            event_id: `e2e::restore::${created.card_id}::${Date.now()}`,
          },
        }),
        'restore card',
      );
      if (restored.work_state !== 'active') {
        throw new Error(`restore did not reactivate card: ${JSON.stringify(restored)}`);
      }
      const openedTerminal = await json(
        await context.request.post(`${base}/api/terminal`, {
          data: { sid: currentSid },
          timeout: 60_000,
        }),
        'resume terminal',
      );
      if (!openedTerminal.url) {
        throw new Error(`resume returned no terminal URL: ${JSON.stringify(openedTerminal)}`);
      }

      terminal = await context.newPage();
      await terminal.goto(base + openedTerminal.url, {
        waitUntil: 'domcontentloaded',
        timeout: 15_000,
      });
      await poll('resumed xterm mount', async () => terminal.locator('.xterm').count());

      return poll('single resumed holder', async () => {
        const text = await terminalText(terminal);
        assertAgentEnvironment(text);
        const state = await json(
          await context.request.get(
            `${base}/api/card-state?card_id=${encodeURIComponent(created.card_id)}`,
          ),
          'read resumed card state',
        );
        const liveHolders = (state.card?.holders || []).filter(holder =>
          ['reserved', 'active'].includes(holder.state),
        );
        if (
          state.card?.runtime_policy !== 'active' ||
          state.card?.current_session_id !== currentSid ||
          liveHolders.length !== 1 ||
          liveHolders[0].state !== 'active'
        ) {
          return null;
        }
        const terminals = await json(
          await context.request.post(`${base}/api/terminals`, { data: {} }),
          'list resumed terminals',
        );
        const owned = (terminals.terminals || []).filter(
          item => item.sid === currentSid,
        );
        return owned.length === 1 ? { state, terminal: owned[0] } : null;
      }, 60_000);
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
          session_id: currentSid,
          initial_session_id: bound.card.current_session_id,
          terminal_id: completed.terminal.id,
          reopened_url: reopened.url,
          hibernated_policy: hibernated.card.runtime_policy,
          history_presentation: history.presentation,
          resumed_terminal: resumed.terminal.url,
          cleared_session: {
            old_sid: cleared.oldSid,
            new_sid: cleared.newSid,
            source: 'clear',
            terminal_url: cleared.terminal.url,
          },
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
