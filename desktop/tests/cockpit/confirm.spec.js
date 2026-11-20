// Regression test for the desktop-shell "archive button does nothing" bug.
//
// Root cause: the cockpit used native confirm()/prompt(), which don't present in
// the desktop shell's non-activating NSPanel (they silently return false/null), so
// archiveInit / deleteInit / mergeSubcard / … early-returned and no-op'd. Fixed by
// replacing them with in-page confirmBox()/promptBox() dialogs (reuse .nsdlg).
//
// These load the REAL bin/cockpit.html headless, stub fetch/EventSource so nothing
// hard-fails on load, then exercise the helpers + the archive path end-to-end.
const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

async function mount(page) {
  await page.addInitScript(() => {
    window.__FETCHES = [];
    const okJson = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    const realFetch = window.fetch;
    window.fetch = (url, opts) => {
      const u = String(url);
      window.__FETCHES.push({ url: u, opts });
      if (u.includes('/api/data'))    return okJson({ mindmap: { workspaces: [] }, live: {}, archived: [], config: { lang: 'zh' } });
      if (u.includes('/api/live'))    return okJson({ live: {} });
      if (u.includes('/api/archive')) return okJson({ ok: true });
      if (u.includes('/api/delete'))  return okJson({ ok: true });
      return okJson({});
    };
    // EventSource stub — cockpit opens /api/events on load; keep it inert.
    window.EventSource = class { constructor() {} close() {} };
  });
  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof window.confirmBox === 'function', { timeout: 8000 });
}

test('confirmBox: opens an in-page .nsdlg (not native), resolves true on confirm', async ({ page }) => {
  await mount(page);
  const result = page.evaluate(() => window.confirmBox({ title: '归档「X」?', ok: '归档' }));
  await page.waitForSelector('#cfDlg.nsdlg', { timeout: 3000 });
  expect(await page.textContent('#cfDlg h3')).toContain('归档');
  await page.click('#cfDlg #cfYes');
  expect(await result).toBe(true);
  expect(await page.$('#cfDlg')).toBeNull(); // dialog removed after resolve
});

test('confirmBox: resolves false on cancel and on Escape', async ({ page }) => {
  await mount(page);
  let r = page.evaluate(() => window.confirmBox({ title: 't' }));
  await page.waitForSelector('#cfDlg', { timeout: 3000 });
  await page.click('#cfDlg #cfNo');
  expect(await r).toBe(false);

  r = page.evaluate(() => window.confirmBox({ title: 't' }));
  await page.waitForSelector('#cfDlg', { timeout: 3000 });
  await page.keyboard.press('Escape');
  expect(await r).toBe(false);
});

test('confirmBox: danger option styles the confirm button red', async ({ page }) => {
  await mount(page);
  // fire-and-forget: don't return the promise (it won't resolve until answered)
  await page.evaluate(() => { window.confirmBox({ title: 'del', danger: true }); });
  await page.waitForSelector('#cfDlg #cfYes.danger', { timeout: 3000 });
  const color = await page.$eval('#cfDlg #cfYes', el => getComputedStyle(el).color);
  expect(color).toBe('rgb(217, 105, 78)'); // #d9694e
});

test('promptBox: resolves the typed value on OK, null on cancel', async ({ page }) => {
  await mount(page);
  let r = page.evaluate(() => window.promptBox({ title: 'branch?' }));
  await page.waitForSelector('#cfDlg #cfIn', { timeout: 3000 });
  await page.fill('#cfDlg #cfIn', 'main');
  await page.click('#cfDlg #cfYes');
  expect(await r).toBe('main');

  r = page.evaluate(() => window.promptBox({ title: 'branch?' }));
  await page.waitForSelector('#cfDlg #cfIn', { timeout: 3000 });
  await page.click('#cfDlg #cfNo');
  expect(await r).toBeNull();
});

test('archiveInit: no POST until confirmed; POSTs /api/archive with the id on confirm', async ({ page }) => {
  await mount(page);
  // Cancel path — must NOT hit /api/archive.
  await page.evaluate(() => { window.archiveInit({ stopPropagation() {} }, 'card-1', '测试卡'); });
  await page.waitForSelector('#cfDlg', { timeout: 3000 });
  await page.click('#cfDlg #cfNo');
  expect(await page.evaluate(() => window.__FETCHES.some(f => f.url.includes('/api/archive')))).toBe(false);

  // Confirm path — fires one idempotent Card command.
  await page.evaluate(() => { window.archiveInit({ stopPropagation() {} }, 'card-1', '测试卡'); });
  await page.waitForSelector('#cfDlg', { timeout: 3000 });
  await page.click('#cfDlg #cfYes');
  await page.waitForFunction(() => window.__FETCHES.some(f => f.url.includes('/api/archive')), { timeout: 3000 });
  const call = await page.evaluate(() => window.__FETCHES.find(f => f.url.includes('/api/archive')));
  expect(call.opts.method).toBe('POST');
  const body = JSON.parse(call.opts.body);
  expect(body.id).toBe('card-1');
  expect(body.event_id).toMatch(/^card-command::archive::card-1::/);
});

test('closeSubcard: confirmed child disappears before cleanup resolves and returns on rejection', async ({ page }) => {
  await page.addInitScript(() => {
    const initiatives = [
      { id: 'parent-card', name: '主卡', sessions: ['sid-parent'], attention_phase: 'idle' },
      { id: 'card-delete', name: '慢清理子卡', parent_id: 'parent-card', sessions: ['sid-delete'], attention_phase: 'idle' },
    ];
    const okJson = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.__DELETE_REQUESTED = false;
    window.fetch = url => {
      const u = String(url);
      if (u.includes('/api/data')) return okJson({
        mindmap: { workspaces: [{ name: 'delete-test', initiatives }] },
        live: {}, archived: [], config: { lang: 'zh' },
      });
      if (u.includes('/api/live')) return okJson({ live: {} });
      if (u.includes('/api/subcard-close')) {
        window.__DELETE_REQUESTED = true;
        return new Promise(resolve => {
          window.__REJECT_DELETE = () => resolve({
            ok: false, status: 500, json: () => Promise.resolve({ error: 'cleanup failed' }),
          });
        });
      }
      return okJson({});
    };
    window.EventSource = class { constructor() {} close() {} };
  });
  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof window.closeSubcard === 'function' && DATA.allRows?.some(r => r.id === 'card-delete'));

  await page.evaluate(() => { window.closeSubcard({ stopPropagation() {} }, 'sid-delete', 'card-delete', '慢清理子卡'); });
  await page.locator('#cfDlg #cfYes').click();
  await page.waitForFunction(() => window.__DELETE_REQUESTED);

  // Exact runtime cleanup is deliberately still pending, but the confirmed
  // Card no longer makes the board look frozen.
  expect(await page.evaluate(() => DATA.allRows.some(r => r.id === 'card-delete'))).toBe(false);
  expect(await page.locator('.subrow[data-sid="sid-delete"]').count()).toBe(0);

  await page.evaluate(() => window.__REJECT_DELETE());
  await page.waitForFunction(() => DATA.allRows?.some(r => r.id === 'card-delete'));
  expect(await page.locator('.subrow[data-sid="sid-delete"]').count()).toBe(1);
});

test('blank Codex sub-card closes by stable Card id before it has a SID', async ({ page }) => {
  await page.addInitScript(() => {
    const initiatives = [
      { id: 'parent-card', name: '主卡', sessions: ['sid-parent'], attention_phase: 'idle' },
      { id: 'card-unbound', name: '尚未首聊的子卡', parent_id: 'parent-card',
        sessions: [], current_session_id: null, attention_phase: 'needs_user',
        attention_reason: 'first_prompt' },
    ];
    const okJson = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.__CLOSE_BODY = null;
    window.fetch = (url, opts) => {
      const u = String(url);
      if (u.includes('/api/data')) return okJson({
        mindmap: { workspaces: [{ name: 'delete-test', initiatives }] },
        live: {}, archived: [], config: { lang: 'zh' },
      });
      if (u.includes('/api/live')) return okJson({ live: {} });
      if (u.includes('/api/subcard-close')) {
        window.__CLOSE_BODY = JSON.parse(opts.body);
        return okJson({ ok: true, card_id: 'card-unbound' });
      }
      return okJson({});
    };
    window.EventSource = class { constructor() {} close() {} };
  });
  await page.goto(COCKPIT);
  const close = page.locator('.subrow[data-card-id="card-unbound"] .sr-close');
  await expect(close).toBeVisible();
  await close.click();
  await page.locator('.subcard-dialog .subcard-delete').click();
  await page.locator('#cfDlg #cfYes').click();
  await page.waitForFunction(() => window.__CLOSE_BODY !== null);
  expect(await page.evaluate(() => window.__CLOSE_BODY)).toMatchObject({
    sid: '', id: 'card-unbound', force: false,
  });
});

for (const confirm of [false, true]) {
  test(`unknown workspace data: ${confirm ? 'force confirmation deletes' : 'cancel keeps'} the child`, async ({ page }) => {
    await page.addInitScript(() => {
      const parent = { id: 'parent', name: '主卡', sessions: ['sid-parent'] };
      const child = { id: 'child', name: '有未登记仓库的子卡', parent_id: 'parent', sessions: ['sid-child'] };
      let deleted = false;
      window.__CLOSE_REQUESTS = [];
      const response = (body, status = 200) => Promise.resolve({
        ok: status === 200, status, json: () => Promise.resolve(body),
      });
      window.fetch = (url, opts) => {
        if (String(url).includes('/api/data')) return response({
          mindmap: { workspaces: [{ name: 'workspace', initiatives: deleted ? [parent] : [parent, child] }] },
          live: {}, archived: [], config: { lang: 'zh' },
        });
        if (String(url).includes('/api/subcard-close')) {
          const body = JSON.parse(opts.body);
          window.__CLOSE_REQUESTS.push(body);
          if (!body.force) return response({ error: 'workspace_cleanup_blocked',
            unknown: true, needs_confirm: true, hint: '尚未登记的 Git 仓库：/workspace/child/failover' }, 409);
          deleted = true;
          return response({ ok: true, card_id: 'child' });
        }
        return response({});
      };
      window.EventSource = class { constructor() {} close() {} };
    });
    await page.goto(COCKPIT);
    const childRow = page.locator('.subrow[data-sid="sid-child"]');
    await childRow.locator('.sr-close').click();
    await page.locator('.subcard-dialog .subcard-delete').click();
    await page.locator('#cfDlg #cfYes').click();
    await expect(page.locator('#cfDlg')).toContainText('尚未登记的 Git 仓库');
    await expect(page.locator('#cfDlg #cfYes')).toHaveText('强制删除');
    await page.locator(confirm ? '#cfDlg #cfYes' : '#cfDlg #cfNo').click();
    await expect(childRow).toHaveCount(confirm ? 0 : 1);
    const requests = await page.evaluate(() => window.__CLOSE_REQUESTS);
    expect(requests.map(r => r.force)).toEqual(confirm ? [false, true] : [false]);
    if (confirm) expect(requests[1]).toMatchObject({
      id: 'child', sid: 'sid-child', event_id: requests[0].event_id,
    });
  });
}
