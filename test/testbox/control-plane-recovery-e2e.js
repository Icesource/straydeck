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
const { terminalText } = require('./terminal-text');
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
const chatMarker = `STRAY_DD048_CHAT_${Date.now()}`;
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

function adapterLedger() {
  const script = [
    'import json, sqlite3',
    'con = sqlite3.connect("/app/cache/control-plane.sqlite")',
    'con.row_factory = sqlite3.Row',
    'rows = con.execute("""',
    'SELECT id,identity_key,route_key,card_id,pid,port,state,stop_reason',
    'FROM terminal_adapter_instances ORDER BY created_at,id',
    '""").fetchall()',
    'print(json.dumps([dict(row) for row in rows]))',
  ].join('\n');
  return JSON.parse(docker(['python3', '-c', script]) || '[]');
}

function holderLedger() {
  const script = [
    'import json, sqlite3',
    'con = sqlite3.connect("/app/cache/control-plane.sqlite")',
    'con.row_factory = sqlite3.Row',
    'rows = con.execute("""',
    'SELECT id,identity_key,route_key,card_id,holder_kind,holder_namespace,',
    '       holder_name,state,stop_reason',
    'FROM terminal_holder_instances ORDER BY created_at,id',
    '""").fetchall()',
    'print(json.dumps([dict(row) for row in rows]))',
  ].join('\n');
  return JSON.parse(docker(['python3', '-c', script]) || '[]');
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

function restartServe() {
  execFileSync(
    'docker',
    ['kill', '--signal=HUP', container],
    { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] },
  );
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

function chatSession(agent = 'codex') {
  const script = [
    'import json, pathlib, sys',
    'path = pathlib.Path("/app/cache/chat.json")',
    'doc = json.loads(path.read_text()) if path.exists() else {}',
    'print(json.dumps((doc.get("sessions") or {}).get(sys.argv[1]) or {}))',
  ].join('\n');
  return JSON.parse(docker(['python3', '-c', script, agent]) || '{}');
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
      const text = await terminalText(page);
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

    if (!created.prompt_pending) {
      throw new Error(
        `Codex startup prompt was not deferred: ${JSON.stringify(created)}`,
      );
    }
    await timed('send initial prompt through launch token', async () =>
      poll('initial Codex input readiness', async () => {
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
          const text = await terminalText(pages[0]);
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

    const restarted = await timed('restart serve and recover live chain', async () => {
      const before = await json(
        await context.request.get(`${base}/ping`),
        'read serve identity before restart',
      );
      restartServe();
      const after = await poll(
        'serve restart',
        async () => {
          try {
            const response = await context.request.get(`${base}/ping`);
            if (!response.ok()) return null;
            const value = await response.json();
            return value.runtime?.started_at !== before.runtime?.started_at
              ? value
              : null;
          } catch {
            return null;
          }
        },
        20_000,
      );
      await json(
        await context.request.post(`${base}/api/terminals`, { data: {} }),
        'reconcile registry after serve restart',
      );
      const entry = oneEntryFor(sid);
      assertIdentity('serve restart', original, entry);
      if (
        entry.name !== resumed.entry.name ||
        entry.pid !== resumed.entry.pid ||
        !hasExactlyOneDriver(entry.name)
      ) {
        throw new Error(
          `serve restart did not adopt the live chain: ${JSON.stringify(entry)}`,
        );
      }
      const response = await poll(
        'open after serve restart',
        async () => json(
          await context.request.post(`${base}/api/terminal`, {
            data: { sid },
          }),
          'open after serve restart',
        ),
        10_000,
      );
      if (!response.reused || response.mode || response.reattached) {
        throw new Error(`serve restart replaced live chain: ${JSON.stringify(response)}`);
      }
      return { before, after, entry, response };
    });

    const repeated = await timed('replace a second same-name holder instance', async () => {
      killHolder(restarted.entry.name);
      const response = await json(
        await context.request.post(`${base}/api/terminal`, {
          data: { sid },
        }),
        'resume after repeated holder loss',
      );
      if (response.mode !== 'resume' || response.reattached) {
        throw new Error(
          `repeated holder loss did not resume: ${JSON.stringify(response)}`,
        );
      }
      const entry = oneEntryFor(sid);
      assertIdentity('repeated holder resume', original, entry);
      if (
        entry.name !== restarted.entry.name ||
        entry.holder_id === restarted.entry.holder_id ||
        entry.pid === restarted.entry.pid
      ) {
        throw new Error(
          `same-name replacement reused a process instance: ${JSON.stringify(entry)}`,
        );
      }
      pages.push(await mountTerminal(context, response.url, 'OpenAI Codex'));
      await poll('exactly one repeated holder', async () => {
        try {
          return hasExactlyOneDriver(entry.name);
        } catch {
          return false;
        }
      });
      return { response, entry };
    });

    const chat = await timed('recover resident chat without creating a card', async () => {
      const opened = await json(
        await context.request.post(`${base}/api/chat`, {
          data: { agent: 'codex' },
        }),
        'open resident chat',
      );
      pages.push(await mountTerminal(context, opened.url, 'OpenAI Codex'));

      // A fresh blank Codex TUI has no rollout/sid until its first prompt, so
      // route by launch token. A warm testbox may already own a durable chat
      // sid; in that case drive the current session instead of its historical
      // token.
      const chatRoute = opened.sid || opened.token;
      await poll('resident chat input readiness', async () => {
        const response = await context.request.post(`${base}/api/send`, {
          data: {
            sid: chatRoute,
            text: `Reply exactly ${chatMarker}.`,
          },
        });
        if (response.ok()) return response.json();
        const body = await response.json().catch(() => ({}));
        if (response.status() === 409 && body.retryable) return null;
        throw new Error(
          `send resident chat: HTTP ${response.status()} ${JSON.stringify(body)}`,
        );
      }, 30_000);
      await poll('resident chat completion', async () => {
        const text = await terminalText(pages.at(-1));
        return text.includes(chatMarker) ? text : null;
      }, 90_000);

      const bound = await poll('bind resident chat', async () => {
        await json(
          await context.request.post(`${base}/api/terminals`, { data: {} }),
          'reconcile resident chat',
        );
        const session = chatSession();
        if (!session.sid) return null;
        const entry = registry()[session.sid];
        return entry && entry.kind === 'chat' ? { session, entry } : null;
      }, 30_000);
      if (
        bound.entry.card_id !== null ||
        bound.entry.generation !== null ||
        bound.entry.session_id !== bound.session.sid ||
        !hasExactlyOneDriver(bound.entry.name)
      ) {
        throw new Error(
          `resident chat acquired Card state or duplicate driver: ` +
          JSON.stringify(bound),
        );
      }

      killPid(bound.entry.pid);
      await poll('resident chat ttyd exit', async () => {
        return !processIsRunning(bound.entry.pid);
      });
      const reattached = await json(
        await context.request.post(`${base}/api/chat`, {
          data: { agent: 'codex' },
        }),
        'reattach resident chat',
      );
      if (!reattached.reused || !reattached.reattached) {
        throw new Error(
          `resident chat adapter loss did not reattach: ${JSON.stringify(reattached)}`,
        );
      }
      const reattachedEntry = oneEntryFor(bound.session.sid);
      if (
        reattachedEntry.card_id !== null ||
        reattachedEntry.name !== bound.entry.name ||
        reattachedEntry.pid === bound.entry.pid ||
        !hasExactlyOneDriver(reattachedEntry.name)
      ) {
        throw new Error(
          `resident chat reattach changed ownership: ` +
          JSON.stringify(reattachedEntry),
        );
      }
      pages.push(await mountTerminal(context, reattached.url, chatMarker));

      const before = await json(
        await context.request.get(`${base}/ping`),
        'read serve identity before resident-chat restart',
      );
      restartServe();
      const after = await poll('serve restart with resident chat', async () => {
        try {
          const response = await context.request.get(`${base}/ping`);
          if (!response.ok()) return null;
          const value = await response.json();
          return value.runtime?.started_at !== before.runtime?.started_at
            ? value
            : null;
        } catch {
          return null;
        }
      }, 20_000);
      await poll(
        'reconcile resident chat after serve restart',
        async () => json(
          await context.request.post(`${base}/api/terminals`, { data: {} }),
          'reconcile resident chat after serve restart',
        ),
        10_000,
      );
      const recoveredEntry = oneEntryFor(bound.session.sid);
      if (
        recoveredEntry.kind !== 'chat' ||
        recoveredEntry.card_id !== null ||
        recoveredEntry.name !== reattachedEntry.name ||
        recoveredEntry.pid !== reattachedEntry.pid ||
        !hasExactlyOneDriver(recoveredEntry.name)
      ) {
        throw new Error(
          `serve restart did not adopt resident chat: ` +
          JSON.stringify(recoveredEntry),
        );
      }
      // A successful /ping identifies the new generation, but the testbox PID
      // 1 supervisor can still be finishing the old listener's teardown. Poll
      // the first post-restart command boundary instead of turning one refused
      // TCP connection into a product failure.
      const reused = await poll(
        'reuse resident chat after serve restart',
        async () => json(
          await context.request.post(`${base}/api/chat`, {
            data: { agent: 'codex' },
          }),
          'reuse resident chat after serve restart',
        ),
        10_000,
      );
      if (!reused.reused || reused.reattached || reused.fresh) {
        throw new Error(
          `serve restart replaced resident chat: ${JSON.stringify(reused)}`,
        );
      }
      return {
        session_id: bound.session.sid,
        holder: recoveredEntry.name,
        restarted_serve_at: after.runtime.started_at,
      };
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

    const deleted = await timed('delete card and drain durable runtime', async () => {
      const response = await json(
        await context.request.post(`${base}/api/delete`, {
          data: {
            id: created.card_id,
            event_id: `recovery-delete-${created.card_id}`,
          },
        }),
        'delete recovered card',
      );
      if (!response.deleted || !response.deleted_at || response.work_state !== null) {
        throw new Error(`card delete did not commit: ${JSON.stringify(response)}`);
      }
      return poll('deleted card runtime cleanup', async () => {
        const state = await json(
          await context.request.get(
            `${base}/api/card-state?card_id=${encodeURIComponent(created.card_id)}`,
          ),
          'read deleted card state',
        );
        const runtimes = Object.values(registry()).filter(
          entry => entry.card_id === created.card_id,
        );
        const adapters = adapterLedger().filter(
          entry => entry.card_id === created.card_id,
        );
        const holders = holderLedger().filter(
          entry => entry.card_id === created.card_id,
        );
        const liveAdapters = adapters.filter(
          entry => ['reserved', 'active', 'retiring'].includes(entry.state),
        );
        const liveHolders = holders.filter(
          entry => ['reserved', 'active'].includes(entry.state),
        );
        if (
          !state.card?.deleted_at ||
          runtimes.length ||
          liveAdapters.length ||
          liveHolders.length ||
          holderSessions().includes(repeated.entry.name) ||
          processIsRunning(repeated.entry.pid)
        ) {
          return null;
        }
        return { response, adapters, holders };
      }, 20_000);
    });

    const control = await json(
      await context.request.get(`${base}/api/control-plane`),
      'audit control plane',
    );
    if (!control.audit?.ok) {
      throw new Error(`control-plane audit failed: ${JSON.stringify(control.audit)}`);
    }
    const runtimes = Object.values(registry());
    const adapters = adapterLedger();
    const projected = new Set(runtimes.map(entry => entry.adapter_id));
    const active = adapters.filter(entry => entry.state === 'active');
    const unfinished = adapters.filter(
      entry => entry.state === 'reserved' || entry.state === 'retiring',
    );
    if (
      projected.has(null) ||
      active.length !== projected.size ||
      active.some(entry => !projected.has(entry.id)) ||
      unfinished.length
    ) {
      throw new Error(
        `terminal adapter ledger did not converge: ` +
        JSON.stringify({ runtimes, adapters }),
      );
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
      repeated_holder: repeated.entry.name,
      repeated_holder_id: repeated.entry.holder_id,
      restarted_serve_at: restarted.after.runtime.started_at,
      resident_chat: chat,
      holder_sessions: holderSessions(),
      holder_panes: holderPanes(),
      terminal_adapters: adapters,
      deleted_card_adapters: deleted.adapters,
      deleted_card_holders: deleted.holders,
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
