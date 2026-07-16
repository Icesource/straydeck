// V3-light work-surface reader: a card with no legacy external resources must
// still discover local files, open them beside the live terminal, and persist
// the card-scoped tab state through the server API.
const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');
test.use({ viewport: { width: 1920, height: 1080 } });

test('empty legacy resource rail still loads and opens local Markdown', async ({ page }) => {
  await page.addInitScript(() => {
    window.__READER_SAVES = [];
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    const card = {
      id: 'card-1', name: 'Agent-Env 双路线文档', status: 'active', level: 1,
      sessions: ['sid-1'], artifacts: [], last_activity_at: new Date().toISOString(),
    };
    const resources = [{
      id: 'rid-md', card_id: 'card-1', type: 'file', kind: 'markdown',
      title: 'guide.md', subtitle: 'docs/guide.md', status: 'modified', mtime: 1,
    }, {
      id: 'rid-py', card_id: 'card-1', type: 'file', kind: 'text',
      title: 'reader.py', subtitle: 'bin/reader.py', status: 'modified', mtime: 1,
    }];
    window.fetch = (url, opts = {}) => {
      const u = String(url);
      if (u.includes('/api/data')) return ok({ mindmap: { workspaces: [{ name: 'ws', initiatives: [card] }] }, archived: [], config: { lang: 'zh' } });
      if (u.includes('/api/live')) return ok({ live: {} });
      if (u.includes('/api/reader/resources')) return ok({ card_id: 'card-1', resources, state: {} });
      if (u.includes('/api/reader/content')) return u.includes('rid-py')
        ? ok({ id: 'rid-py', kind: 'text', text: 'def collect(card):\n    return card', mtime: 1 })
        : ok({ id: 'rid-md', kind: 'markdown', text: '# 双路线\n\n**Codex** 接棒。', mtime: 1 });
      if (u.includes('/api/reader/state') && opts.method === 'POST') { window.__READER_SAVES.push(JSON.parse(opts.body)); return ok({}); }
      if (u.includes('/api/terminals')) return ok({ terminals: [{ sid: 'sid-1', url: 'about:blank' }] });
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });
  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof window.setActiveTerm === 'function');
  await page.evaluate(async () => { document.documentElement.classList.add('surface-host');document.body.classList.add('surface-mode');await loadData(); const modal=getTermModal();addTerm('sid-1','about:blank',true);_revealTerm(modal);setActiveTerm('sid-1'); });

  const resource = page.locator('.termres .reader-res', { hasText: 'guide.md' });
  await expect(page.locator('.termside .ws-kicker')).toHaveText('当前卡片家族');
  await expect(page.locator('.termside .tside-item').first()).toContainText('Agent-Env 双路线文档');
  await expect(page.locator('.reader-rail-head .rail-title')).toHaveText('外部资源与代码位置');
  await page.waitForTimeout(500); // let the one-shot V3 entrance animation settle
  const geometry = await page.evaluate(() => { const box=s=>document.querySelector(s).getBoundingClientRect();const l=box('.termside'),c=box('.termbox'),r=box('.termres');return {left:Math.round(l.width),center:Math.round(c.width),right:Math.round(r.width),leftGap:Math.round(c.left-l.right),rightGap:Math.round(r.left-c.right),topGap:Math.round(l.top-c.top)}; });
  expect(geometry.left).toBe(224); expect(geometry.right).toBe(250);
  expect(geometry.center).toBeGreaterThanOrEqual(1350);
  // The accepted V3 prototype uses a 10px left gap and an 8px right gap.
  expect(geometry.leftGap).toBe(10); expect(geometry.rightGap).toBe(8);
  if(process.env.STRAY_CAPTURE){await page.waitForTimeout(700);await page.screenshot({path:'/tmp/stray-v3-surface.png'});}
  await expect(resource).toContainText('guide.md');
  await resource.click();
  expect(await page.evaluate(() => ({ current: currentReaderCard(), state: READER_CARDS['card-1'].state, paneHidden: document.querySelector('.readerpane').hidden }))).toEqual({ current: 'card-1', state: { open: ['rid-md'], active: 'rid-md', mode: 'split', ratio: .52 }, paneHidden: false });
  await expect(page.locator('.readerdoc h1')).toHaveText('双路线');
  await expect(page.locator('.readerdoc strong')).toHaveText('Codex');
  // Polling must preserve the local open-tab state instead of treating every
  // other snapshot as a first load and restoring stale server state.
  await page.evaluate(async () => { const row=findRowForSid('sid-1'),res=document.querySelector('.termres');await loadReaderResources(row,res,[],true);await loadReaderResources(row,res,[],true); });
  await expect(page.locator('.readertab')).toHaveCount(1);
  await expect(page.locator('.readertab')).toContainText('guide.md');
  await page.locator('.reader-source').click();
  await expect(page.locator('.readercode')).toContainText('# 双路线');
  await expect(page.locator('.reader-source')).toHaveText('预览');
  await page.locator('.termres .reader-res', { hasText: 'reader.py' }).click();
  await expect(page.locator('.readercode')).toContainText('def collect(card):');
  await expect(page.locator('.readercode .code-line')).toHaveCount(2);
  if(process.env.STRAY_CAPTURE) await page.screenshot({path:'/tmp/stray-v3-reader-code.png'});
  await expect.poll(() => page.evaluate(() => window.__READER_SAVES.length)).toBeGreaterThan(0);
});
