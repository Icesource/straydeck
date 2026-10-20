const { test, expect } = require('@playwright/test');
const path = require('path');
const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

test.use({ viewport: { width: 1440, height: 900 } });

async function setup(page, attached = true) {
  await page.addInitScript(({ attached }) => {
    const family = [{ id: 'root', name: '预热融合 MR 进展梳理', parent_id: null },
      { id: 'child', name: '预热插件开发', parent_id: 'root' }];
    const git = { state: 'ready', branch: 'feature/warmup', sha: 'abcdef0123456789',
      dirty: false, files: [], changed_files: 0, base_ahead: 0 };
    const repositories = [
      { id: 'failover', path: 'failover', description: '预热控制面', url: 'ssh://code.test/failover.git',
        state: 'ready', absolute_path: '/workspace/hsf/failover', base_sha: git.sha, kind: 'adopted',
        git: { ...git, dirty: true, changed_files: 1, files: [
          { path: 'Warmup.java', xy: ' M', unstaged: true, staged: false, untracked: false },
        ] } },
      { id: 'pandora-sar', path: 'pandora-sar', description: '预热插件', state: 'inactive',
        start: { requires_base: true } },
      { id: 'tool', path: 'tools/tool', state: 'inactive', start: { requires_base: true } },
      { id: 'old', path: 'legacy', state: 'inactive', archived: true, start: { requires_base: true } },
    ];
    window.__workspace = { card_id: 'root', card_name: family[0].name, family,
      enabled: attached, active: true, name: 'HSF 工作区', root: '/workspace/hsf',
      context_git: git, repositories,
      groups: { tooling: { selection: 'explicit', description: '工具组', repositories: ['tool'] } },
    };
    window.__commands = [];
    window.__native = [];
    window.__TAURI__ = { core: { invoke: async (name) => { window.__native.push(name); return {}; } } };
    window.EventSource = class { addEventListener() {} close() {} };
    const ok = (body, status = 200) => Promise.resolve({
      ok: status >= 200 && status < 300, status, json: async () => body,
    });
    window.fetch = (url, options = {}) => {
      const u = new URL(url, 'http://stray.test'), body = JSON.parse(options.body || '{}');
      if (u.pathname === '/api/workspace/diff') {
        if (window.__holdDiff) return new Promise(resolve => { window.__releaseDiff = () =>
          resolve({ ok: true, json: async () => ({ diff: '+STALE OLD CARD DIFF' }) }); });
        return ok({ diff: '@@ -1 +1 @@\n-before\n+after' });
      }
      if (u.pathname === '/api/workspace/attach') {
        window.__commands.push(body); window.__workspace.enabled = true;
        return ok(structuredClone(window.__workspace));
      }
      if (u.pathname === '/api/workspace/ensure') {
        window.__commands.push(body);
        const row = repositories.find(r => r.id === body.repo || body.group && r.id === 'tool');
        row.state = 'ready'; row.git = { ...git, files: [] };
        return ok(structuredClone(window.__workspace));
      }
      if (u.pathname === '/api/workspace') {
        const result = structuredClone(window.__workspace), card = u.searchParams.get('card');
        result.card_id = card;
        if (card === 'child') {
          result.card_name = family[1].name; result.root = '/workspace/child';
          result.repositories[1].start = { requires_base: false, source_card_name: family[0].name, sha: git.sha };
        }
        return ok(result);
      }
      if (u.pathname === '/api/data') return ok({
        mindmap: { workspaces: [{ name: 'hsf-workspace', initiatives: family.map(c => ({
          ...c, agent: 'codex', status: 'active', session: 'sid-' + c.id, sessions: ['sid-' + c.id],
          parent_session_id: c.parent_id ? 'sid-root' : null, artifacts: [],
          ...(attached ? { workspace: { enabled: true, active_repositories: 1 } } : {}),
          last_activity_at: new Date().toISOString(),
        })) }] }, archived: [], config: { lang: 'zh' },
      });
      if (u.pathname === '/api/live') return ok({ live: {} });
      if (u.pathname === '/api/terminals') return ok({ terminals: [] });
      return ok({});
    };
  }, { attached });
  await page.goto(COCKPIT);
  await page.waitForFunction(() => window.StrayWorkspace && typeof loadData === 'function');
  await page.evaluate(() => loadData());
  if (attached) {
    const entry = page.locator('[data-workspace-card="root"]').first();
    const project = page.locator('.proj').filter({ has: entry });
    if (await project.count() && (await project.getAttribute('class')).includes('collapsed')) {
      await project.locator('.proj-head').click();
    }
    await entry.click();
  } else {
    await page.evaluate(() => StrayWorkspace.open('root'));
  }
  await expect(page.locator('.workspace-panel')).toBeVisible();
}

test('real cockpit workspace panel prepares explicit branches, shows diff and keeps history optional', async ({ page }) => {
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  await setup(page);
  await expect(page.locator('.wp-repo')).toHaveCount(4); // context + three current repositories
  await page.locator('[data-repo="failover"]').click();
  await expect(page.locator('.wp-detail')).toContainText('feature/warmup');
  await page.locator('[data-file="Warmup.java"]').click();
  await expect(page.locator('.wp-diff')).toContainText('+after');
  await page.locator('[data-repo="pandora-sar"]').click();
  await page.locator('.wp-ensure').click();
  expect(await page.evaluate(() => __commands)).toEqual([]);
  await page.getByLabel('pandora-sar 起始分支').fill('feature/warmup');
  await page.locator('.wp-ensure').click();
  await expect(page.locator('.wp-detail')).toContainText('工作目录干净');
  expect((await page.evaluate(() => __commands))[0]).toEqual({
    card: 'root', repo: 'pandora-sar', allow_archived: false, bases: { 'pandora-sar': 'feature/warmup' },
  });
  await page.locator('.wp-history input').check();
  await expect(page.locator('[data-repo="old"]')).toBeVisible();
  await page.getByLabel('显式仓库组').selectOption('tooling');
  await page.getByLabel('tool 起始分支').fill('main');
  await page.locator('.wp-ensure').click();
  expect((await page.evaluate(() => __commands))[1]).toEqual({
    card: 'root', group: 'tooling', bases: { tool: 'main' },
  });
  await page.keyboard.press('Escape');
  await expect(page.locator('.workspace-panel')).not.toBeVisible();
  expect(errors).toEqual([]);
});

test('switching Cards ignores old diff and inherited repositories need no guessed branch', async ({ page }) => {
  await setup(page);
  await page.evaluate(() => { window.__holdDiff = true; });
  await page.locator('[data-repo="failover"]').click();
  await page.locator('[data-file="Warmup.java"]').click();
  await page.waitForFunction(() => window.__releaseDiff);
  await page.getByLabel('查看卡片').selectOption('child');
  await expect(page.locator('.wp-detail')).toContainText('/workspace/child');
  await page.evaluate(() => window.__releaseDiff());
  await expect(page.locator('.workspace-panel')).not.toContainText('STALE OLD CARD DIFF');
  await page.locator('[data-repo="pandora-sar"]').click();
  await expect(page.locator('.wp-prepare')).toContainText('abcdef01');
  await expect(page.locator('.wp-prepare input')).toHaveCount(0);
  await page.locator('.wp-ensure').click();
  expect((await page.evaluate(() => __commands))[0].card).toBe('child');
});

test('existing family attaches in place; dialog clicks and Escape do not dismiss the native surface', async ({ page }) => {
  await setup(page, false);
  await page.evaluate(() => {
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    __native.length = 0;
  });
  await page.getByLabel('清单完整路径').fill('/workspace/hsf/.workspace.yaml');
  await page.getByRole('button', { name: '接入工作区', exact: true }).click();
  await expect(page.locator('.wp-tree')).toBeVisible();
  expect((await page.evaluate(() => __commands))[0]).toEqual({
    card: 'root', manifest: '/workspace/hsf/.workspace.yaml',
  });
  await page.locator('.wp-detail h3').click();
  await page.keyboard.press('Escape');
  expect(await page.evaluate(() => __native.filter(x => /peek|hide_work_surface/.test(x)))).toEqual([]);
});
