#!/usr/bin/env node

/* Real authoritative-card acceptance for lifecycle commands and resources.
 *
 * This catches the DD-048 split-brain regression where Card creation lived in
 * SQLite but park/archive/reader still queried only dashboard.json.
 */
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
      ['-C', __dirname, 'rev-parse', '--path-format=absolute', '--git-common-dir'],
      { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] },
    ).trim();
    candidates.push(path.join(path.dirname(commonDir), 'desktop/node_modules/playwright'));
  } catch {
    // Source archives do not share the main checkout's dependencies.
  }
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) return require(candidate);
  }
  throw new Error('Playwright is unavailable; install desktop dependencies first.');
}

const { chromium } = loadPlaywright();
const base = process.env.STRAY_TESTBOX_URL || 'http://127.0.0.1:19876';
const container = process.env.STRAY_TESTBOX_CONTAINER || 'stray-testbox';
const name = `DD-048 验收：卡片命令与资源 ${Date.now()}`;

async function json(response, label) {
  if (!response.ok()) {
    throw new Error(`${label}: HTTP ${response.status()} ${await response.text()}`);
  }
  return response.json();
}

async function poll(label, operation, timeout = 20_000) {
  const deadline = Date.now() + timeout;
  let last;
  while (Date.now() < deadline) {
    try {
      const result = await operation();
      if (result) return result;
      last = result;
    } catch (error) {
      last = error.message;
    }
    await new Promise(resolve => setTimeout(resolve, 200));
  }
  throw new Error(`${label} timed out; last=${JSON.stringify(last)}`);
}

function cards(data) {
  return (data.mindmap?.workspaces || [])
    .flatMap(workspace => workspace.initiatives || []);
}

function createCardFixture() {
  const token = `actions-${Date.now()}`;
  const source = [
    'import json,sys,time',
    "sys.path.insert(0,'/app/bin')",
    'import _created',
    'from _control_plane import Store',
    "store=Store('/app/cache/control-plane.sqlite')",
    `name=${JSON.stringify(name)}`,
    `token=${JSON.stringify(token)}`,
    "item=store.create_card(name=name,agent='codex',cwd='/workspace/sandbox',",
    "  idempotency_key='e2e::'+token,launch_token=token,open_tab=False)",
    "_created.register('/app/cache/created-cards.json',token,name=name,",
    "  cwd='/workspace/sandbox',card_id=item['card_id'],",
    "  attempt_id=item['attempt_id'],generation=item['generation'],_now=time.time())",
    "print(json.dumps({**item,'token':token}))",
  ].join('\n');
  return JSON.parse(execFileSync(
    'docker',
    // Preserve the same uid/permissions as the live serve process. Running
    // this fixture as Docker's default root made created-cards.json root-owned
    // and caused every later real new-card E2E to disappear from /api/data.
    ['exec', '-u', 'stray', container, 'python3', '-c', source],
    { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] },
  ));
}

async function main() {
  console.log('phase: launch browser');
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  try {
    // Creation/runtime E2E is covered by control-plane-e2e.js.  Build the
    // action fixture transactionally without starting another real Agent so
    // this acceptance remains fast and diagnoses only Card commands/resources.
    const created = createCardFixture();
    console.log(`phase: fixture ${created.card_id}`);
    const cardId = created.card_id;
    await poll('card projection', async () => {
      const data = await json(await context.request.get(`${base}/api/data`), 'read data');
      return cards(data).find(card => card.id === cardId);
    });
    console.log('phase: projected');

    const resources = await json(
      await context.request.get(
        `${base}/api/reader/resources?card=${encodeURIComponent(cardId)}`,
      ),
      'read resources before dashboard transcript',
    );
    console.log('phase: resources');
    if (!Array.isArray(resources.resources)) {
      throw new Error(`resource payload malformed: ${JSON.stringify(resources)}`);
    }

    const page = await context.newPage();
    await page.goto(base, { waitUntil: 'domcontentloaded', timeout: 15_000 });
    console.log('phase: page');
    await page.waitForFunction(
      () => typeof window.parkInit === 'function' &&
        typeof window.archiveInit === 'function',
    );

    const wakeAt = '2030-02-02T01:00:00.000Z';
    await page.evaluate(
      ({ id, wake }) => window.parkInit(id, wake, '真实 E2E'),
      { id: cardId, wake: wakeAt },
    );
    console.log('phase: park sent');
    await poll('park projection', async () => {
      const data = await json(await context.request.get(`${base}/api/data`), 'read parked data');
      const card = cards(data).find(item => item.id === cardId);
      const state = await json(
        await context.request.get(
          `${base}/api/card-state?card_id=${encodeURIComponent(cardId)}`,
        ),
        'read parked state',
      );
      return card?.parked_until === wakeAt && state.card?.work_state === 'parked';
    });
    console.log('phase: parked');

    await page.evaluate(
      id => window.unparkInit({ stopPropagation() {} }, id, '验收卡'),
      cardId,
    );
    console.log('phase: unpark sent');
    await poll('unpark projection', async () => {
      const data = await json(await context.request.get(`${base}/api/data`), 'read active data');
      const card = cards(data).find(item => item.id === cardId);
      const state = await json(
        await context.request.get(
          `${base}/api/card-state?card_id=${encodeURIComponent(cardId)}`,
        ),
        'read active state',
      );
      return card && !card.parked_until && state.card?.work_state === 'active';
    });
    console.log('phase: active');

    await page.evaluate(
      ({ id, title }) => {
        void window.archiveInit({ stopPropagation() {} }, id, title);
        return true;
      },
      { id: cardId, title: name },
    );
    await page.locator('#cfYes').click();
    console.log('phase: archive sent');
    await poll('archive projection', async () => {
      const data = await json(await context.request.get(`${base}/api/data`), 'read archive data');
      const state = await json(
        await context.request.get(
          `${base}/api/card-state?card_id=${encodeURIComponent(cardId)}`,
        ),
        'read archived state',
      );
      return !cards(data).some(card => card.id === cardId) &&
        (data.archived || []).some(record => record.init?.id === cardId) &&
        state.card?.work_state === 'archived';
    });
    console.log('phase: archived');

    await json(
      await context.request.post(`${base}/api/unarchive`, { data: { id: cardId } }),
      'restore archived card',
    );
    console.log('phase: restore sent');
    await poll('restored projection', async () => {
      const data = await json(await context.request.get(`${base}/api/data`), 'read restored data');
      return cards(data).some(card => card.id === cardId);
    });

    await json(
      await context.request.post(`${base}/api/delete`, { data: { id: cardId } }),
      'delete acceptance fixture',
    );
    console.log('phase: delete sent');
    await poll('deleted projection', async () => {
      const data = await json(await context.request.get(`${base}/api/data`), 'read deleted data');
      const state = await json(
        await context.request.get(
          `${base}/api/card-state?card_id=${encodeURIComponent(cardId)}`,
        ),
        'read deleted state',
      );
      return !cards(data).some(card => card.id === cardId) &&
        state.card?.work_state === 'deleted';
    });

    const audit = await json(
      await context.request.get(`${base}/api/control-plane`),
      'audit control plane',
    );
    if (!audit.audit?.ok) {
      throw new Error(`control-plane audit failed: ${JSON.stringify(audit.audit)}`);
    }
    console.log(JSON.stringify({
      ok: true,
      card_id: cardId,
      resources: resources.resources.length,
      verified: ['resource endpoint', 'park', 'unpark', 'archive', 'restore', 'delete'],
    }, null, 2));
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error.stack || error);
  process.exitCode = 1;
});
