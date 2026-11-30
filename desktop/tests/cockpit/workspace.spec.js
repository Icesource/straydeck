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
    if (!attached) { delete repositories[0].base_sha; delete repositories[0].kind; }
    window.__workspace = { card_id: 'root', card_name: family[0].name, family,
      enabled: true, active: true, name: 'HSF 工作区', root: '/workspace/hsf',
      context_git: git, repositories,
      groups: { tooling: { selection: 'explicit', description: '工具组', repositories: ['tool'] } },
    };
    window.__commands = [];
    window.__requests = [];
    window.__forks = []; window.__selectedFork = "";
    window.__terminals = [];
    window.__native = [];
    window.__TAURI__ = { core: { invoke: async (name) => { window.__native.push(name); return {}; } } };
    window.EventSource = class { addEventListener() {} close() {} };
    const ok = (body, status = 200) => Promise.resolve({
      ok: status >= 200 && status < 300, status, json: async () => body,
    });
    window.fetch = (url, options = {}) => {
      const u = new URL(url, 'http://stray.test'), body = JSON.parse(options.body || '{}');
      window.__requests.push({ path: u.pathname, body });
      if (u.pathname === '/api/fork-sessions') {
        if (body.action === 'open' || body.action === 'select') window.__selectedFork = body.fork_id;
        return ok({ card_id: body.card_id, sessions: window.__forks, selected: window.__selectedFork });
      }
      if (u.pathname === '/api/workspace/diff') {
        if (window.__holdDiff) return new Promise(resolve => { window.__releaseDiff = () =>
          resolve({ ok: true, json: async () => ({ diff: '+STALE OLD CARD DIFF' }) }); });
        return ok({ diff: '@@ -1 +1 @@\n-before\n+after' });
      }
      if (u.pathname === '/api/workspace/ensure') {
        window.__commands.push(body);
        const row = repositories.find(r => r.id === body.repo || body.group && r.id === 'tool');
        row.state = 'ready'; row.git = { ...git, files: [] };
        return ok({ ...structuredClone(window.__workspace), card_id: body.card });
      }
      if (u.pathname === '/api/workspace/add') {
        window.__commands.push(body);
        if(window.__addFail){window.__addFail=false;return ok({hint:'请明确远端分支'},400);}
        const row={id:'extra:tools',name:'mstest',path:body.adopt||'external/code.test/team/mstest',
          url:body.url,supplemental:true,state:'ready',git:{...git},start:{requires_base:false}};
        repositories.push(row); window.__workspace.unregistered=[];
        return ok({...structuredClone(window.__workspace),card_id:body.card,added_repo:row.id});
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
      if (u.pathname === '/api/terminals') return ok({ terminals: window.__terminals });
      return ok({});
    };
  }, { attached });
  await page.goto(COCKPIT);
  await page.waitForFunction(() => window.StrayWorkspace && typeof loadData === 'function');
  await page.evaluate(() => loadData());
  await page.evaluate(() => {
    const m = getTermModal(); enterBoardSurface('sid-root'); _revealTerm(m); setActiveTerm('sid-root');
    showTermError('sid-root', '终端未能启动', '没有可恢复的会话');
  });
  await page.getByRole('button', { name: '工作区', exact: true }).click();
  await expect(page.locator('.workspace-panel')).toBeVisible();
}

test('workspace distinguishes a tracked branch with unknown remote tip from no upstream', async ({ page }) => {
  await setup(page);
  await page.evaluate(() => {
    Object.assign(window.__workspace.repositories[0].git, {
      upstream: 'origin/feature/warmup', ahead: null, behind: null,
    });
  });
  await page.getByLabel('查看卡片').selectOption('child');
  await page.locator('[data-repo="failover"]').click();
  await expect(page.locator('.wp-facts')).toContainText('origin/feature/warmup · 尚未获取远端提交');
  await expect(page.locator('.wp-facts')).not.toContainText('领先 null');
  await page.evaluate(() => {
    Object.assign(window.__workspace.repositories[0].git, { ahead: 2, behind: 1 });
  });
  await page.getByLabel('查看卡片').selectOption('root');
  await page.locator('[data-repo="failover"]').click();
  await expect(page.locator('.wp-facts')).toContainText('领先 2 / 落后 1（本地已知）');
});

test('real cockpit workspace panel prepares explicit branches, shows diff and keeps history optional', async ({ page }) => {
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  await setup(page);
  await expect(page.locator('dialog.workspace-panel')).toHaveCount(0);
  await expect(page.locator('.termside [data-workspace-card]')).toHaveCount(0);
  await expect(page.locator('.family-nav-root .fn-count').first()).toHaveText('1 子');
  await expect(page.locator('.wp-repo')).toHaveCount(4); // context + three current repositories
  await page.locator('[data-repo="failover"]').click();
  await expect(page.locator('.wp-detail')).toContainText('feature/warmup');
  await page.locator('[data-file="Warmup.java"]').click();
  await expect(page.locator('.wp-diff')).toContainText('+after');
  await page.getByRole('button', { name: '工作区', exact: true }).click();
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

test('supplemental repository form preserves retry inputs and displays actual path without another rail badge', async ({ page }) => {
  await setup(page);
  await page.getByRole('button', {name:'＋ 补充仓库',exact:true}).click();
  await page.getByLabel('Git 仓库地址').fill('git@code.test:team/mstest.git');
  await page.evaluate(()=>{__addFail=true;});
  await page.getByRole('button',{name:'添加仓库',exact:true}).click();
  await expect(page.locator('.wp-error')).toContainText('请明确远端分支');
  await expect(page.getByLabel('Git 仓库地址')).toHaveValue('git@code.test:team/mstest.git');
  await page.getByLabel('起始分支',{exact:true}).fill('feature/testing');
  await page.getByRole('button',{name:'重试',exact:true}).click();
  await expect(page.locator('.wp-detail h3')).toHaveText('mstest');
  await expect(page.locator('.wp-detail')).toContainText('/workspace/hsf/external/code.test/team/mstest');
  await expect(page.locator('[data-repo="extra:tools"]')).toContainText('补充仓库');
  expect((await page.evaluate(()=>__commands))[1]).toEqual({card:'root',url:'git@code.test:team/mstest.git',base:'feature/testing'});
  await expect(page.locator('.family-nav-root .fn-count').first()).toHaveText('1 子');
});

test('unregistered repositories require explicit adoption and keep the existing relative directory', async ({page})=>{
  await setup(page);
  await page.evaluate(()=>{__workspace.unregistered=[{path:'mstest',absolute_path:'/workspace/hsf/mstest'}];});
  await page.locator('.wp-refresh').click();
  await page.locator('[data-adopt="mstest"]').click();
  await expect(page.getByLabel('已有目录',{exact:false})).toHaveValue('mstest');
  expect(await page.evaluate(()=>__commands)).toEqual([]);
  await page.getByLabel('Git 仓库地址').fill('git@code.test:team/mstest.git');
  await page.getByRole('button',{name:'添加仓库',exact:true}).click();
  expect(await page.evaluate(()=>__commands)).toEqual([{card:'root',url:'git@code.test:team/mstest.git',adopt:'mstest'}]);
  await expect(page.locator('.wp-detail')).toContainText('/workspace/hsf/mstest');
});

test('an existing family displays metadata and diff immediately without an attach command', async ({ page }) => {
  await setup(page, false);
  await page.evaluate(() => {
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    __native.length = 0;
  });
  await expect(page.locator('.wp-tree')).toBeVisible();
  await expect(page.getByRole('button', { name: '接入工作区', exact: true })).toHaveCount(0);
  await page.locator('[data-repo="failover"]').click();
  await expect(page.locator('.wp-detail')).toContainText('feature/warmup');
  await expect(page.locator('.wp-detail')).not.toContainText('来源提交');
  await page.locator('[data-file="Warmup.java"]').click();
  await expect(page.locator('.wp-diff')).toContainText('+after');
  expect(await page.evaluate(() => __commands)).toEqual([]);
  expect(await page.evaluate(() => __requests.filter(r => r.path === '/api/workspace/attach'))).toEqual([]);
  await page.locator('.wp-detail h3').click();
  await page.keyboard.press('Escape');
  expect(await page.evaluate(() => __native.filter(x => /peek|hide_work_surface/.test(x)))).toEqual([]);
});

test('a Card without metadata shows an empty state with no enrollment gate', async ({ page }) => {
  await setup(page, false);
  await page.evaluate(async () => {
    __workspace.enabled = false; delete __workspace.name;
    StrayWorkspace.deactivate();
    await StrayWorkspace.open('root');
  });
  await expect(page.locator('.wp-body')).toContainText('未找到 .workspace.yaml');
  await expect(page.getByRole('button', { name: '接入工作区', exact: true })).toHaveCount(0);
  expect(await page.evaluate(() => __commands)).toEqual([]);
});


test('workspace and conversation tabs keep the same live frames without Agent commands', async ({ page }) => {
  await setup(page);
  await page.evaluate(async () => {
    window.__forks = [{ id: 'fork-one', name: 'fork 1', phase: 'running' }];
    window.__selectedFork = 'fork-one';
    // The live registry must agree with the mounted frame. Otherwise the
    // delayed initial reconciliation correctly removes this synthetic frame.
    window.__terminals = [{ sid: 'sid-root', url: 'about:blank' }];
    const stack = document.querySelector('.termstack');
    for (const id of ['sid-root', 'fork-one']) {
      const f = document.createElement('iframe'); f.className = 'termframe'; f.dataset.sid = id;
      if (id === 'fork-one') f.dataset.fork = id;
      stack.appendChild(f);
      f.contentDocument.body.innerHTML = '<textarea class="xterm-helper-textarea"></textarea>';
      f.dataset.ready = '1';
    }
    window.__originalFrames = [...stack.querySelectorAll('iframe')];
    await StrayForkUI.refresh();
    window.__requests = [];
  });
  await expect(page.locator('.fork-tabs')).toBeVisible();
  await expect(page.locator('.fork-tab.selected')).toHaveCount(0);
  await expect(page.getByRole('button', { name: '工作区', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', { name: 'fork 1', exact: true }).click();
  await expect(page.locator('.workspace-panel')).toBeHidden();
  await expect(page.locator('iframe[data-fork="fork-one"]')).toBeVisible();
  await page.getByRole('button', { name: '工作区', exact: true }).click();
  await page.getByRole('button', { name: '主会话', exact: true }).click();
  await expect(page.locator('iframe[data-sid="sid-root"]')).toBeVisible();
  expect(await page.evaluate(() => __originalFrames.every(f => f.isConnected))).toBe(true);
  expect(await page.evaluate(() => __requests.filter(r => r.path === '/api/fork-sessions' && r.body.action)
    .map(r => r.body.action))).toEqual(['select']); // explicit switch from fork to main only
  expect(await page.evaluate(() => __requests.filter(r =>
    /terminal|session-resume|ack/.test(r.path) && !['/api/terminals', '/api/terminal-tabs'].includes(r.path)))).toEqual([]);
});

test('workspace remains tied to the active Card and rejects a late previous Card response', async ({ page }) => {
  await setup(page);
  await page.evaluate(() => {
    const original = window.fetch;
    window.fetch = (url, options) => {
      if (String(url).includes('/api/workspace?') && String(url).includes('card=root')) {
        return new Promise(resolve => { window.__releaseRoot = () => resolve({ ok: true,
          json: async () => ({ ...structuredClone(window.__workspace), name: 'STALE ROOT WORKSPACE' }) }); });
      }
      return original(url, options);
    };
  });
  await page.locator('.wp-refresh').click();
  await page.waitForFunction(() => window.__releaseRoot);
  await page.evaluate(() => setActiveTerm('sid-child'));
  await expect(page.locator('.wp-detail')).toContainText('/workspace/child');
  await page.evaluate(() => window.__releaseRoot());
  await expect(page.locator('.workspace-panel')).not.toContainText('STALE ROOT WORKSPACE');
  await expect(page.getByLabel('查看卡片')).toHaveValue('child');
  await page.evaluate(() => { CHAT_SID = 'chat-sid'; setActiveTerm(CHAT_SID); });
  await expect(page.locator('.workspace-panel')).toBeHidden();
  await expect(page.locator('.workspace-tabs')).toHaveCount(0);
  expect(await page.evaluate(() => document.querySelector('.termstack').inert)).toBe(false);
});

test('background terminal readiness cannot steal workspace input or acknowledge an unseen result', async ({ page }) => {
  await setup(page, false);
  await page.evaluate(() => {
    window.__terminals = [{ sid: 'sid-root', url: 'about:blank' }];
    const f = document.createElement('iframe'); f.className = 'termframe'; f.dataset.sid = 'sid-root';
    document.querySelector('.termstack').appendChild(f);
    f.contentDocument.body.innerHTML = '<textarea class="xterm-helper-textarea"></textarea>';
    f.dataset.ready = '1'; window.__frame = f; window.__requests = [];
    Object.assign(findRowForSid('sid-root'), { agent_activity: 'done_unread', activity_turn_id: 'result-1' });
    LIVE['sid-root'] = { status: 'done_unread', main_activity: 'done_unread' };
  });
  await page.locator('[data-repo="pandora-sar"]').click();
  const pathInput = page.getByLabel('pandora-sar 起始分支');
  await pathInput.fill('feature/warmup');
  await page.evaluate(() => {
    renderTermIdentity('sid-root'); StrayForkUI.present(true);
    focusTerm(__frame); wsFocusTerm(__frame); acknowledgeForegroundTerminalResult(__frame);
    setActiveTerm('sid-root');
  });
  await expect(pathInput).toBeFocused();
  expect(await page.evaluate(() => __requests.filter(r => /ack/.test(r.path)))).toEqual([]);
  expect(await page.evaluate(() => activeTerminalFrame())).toBe(null);
  // Opening Workspace before the pending paint also cancels that acknowledgement.
  await page.evaluate(async () => {
    StrayWorkspace.deactivate(); acknowledgeForegroundTerminalResult(__frame);
    void StrayWorkspace.open('root');
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
  expect(await page.evaluate(() => __requests.filter(r => /ack/.test(r.path)))).toEqual([]);
  await page.getByRole('button', { name: '主会话', exact: true }).click();
  await expect.poll(() => page.evaluate(() => __requests.filter(r => /ack/.test(r.path)).length)).toBe(1);
});

async function setupProjects(page) {
  await setup(page, false);
  await page.evaluate(() => {
    StrayWorkspace.deactivate();
    const fetchBase = window.fetch;
    window.__ideOpened = []; window.__ideSelected = {};
    Object.defineProperty(navigator, 'clipboard', {configurable:true,
      value:{writeText:async text=>{window.__copiedCommit=text;}}});
    window.fetch = (url, options = {}) => {
      const u = new URL(url, 'http://stray.test'), body = JSON.parse(options.body || '{}');
      const card = u.searchParams.get('card'), path = u.searchParams.get('path');
      const ok = (value,status=200) => Promise.resolve({ok:status===200,status,json:async()=>value});
      if (u.pathname === '/api/workspace/projects') return ok({card_id:card,root:'/cards/'+card,
        selected:window.__ideSelected[card], projects:[
          {path:'.',name:'hsf-workspace',kind:'directory'},
          {path:'pandora-sar',name:'pandora-sar',kind:'repository'},
          {path:'pandora-sar/duct-client',name:'duct-client',kind:'module'},
        ]});
      if (u.pathname === '/api/workspace/project') {
        const detail = {card_id:card,path,absolute_path:'/cards/'+card+'/'+path,
          repository:'/cards/'+card+'/pandora-sar',branch:'bugfix/production-endpoint',
          commit:{sha:'97fffaa40fece1ba6d7b817235fe2c398d4fa33a',subject:'修复生产地址'}};
        if(window.__holdProject){window.__holdProject=false;return new Promise(resolve=>{
          window.__releaseProject=()=>resolve({ok:true,json:async()=>({...detail,commit:{sha:'old',subject:'迟到的旧项目'}})});
        });}
        return ok(detail);
      }
      if (u.pathname === '/api/workspace/open-idea') {
        window.__ideOpened.push(body);
        if(window.__ideaFail){window.__ideaFail=false;return ok({hint:'未找到 IDEA'},503);}
        window.__ideSelected[body.card]=body.path;
        return ok({card_id:body.card,path:body.path,opened:true});
      }
      return fetchBase(url,options);
    };
  });
}

test('IDEA chooses an old Card module, copies its commit and reuses the successful selection', async ({ page }) => {
  const errors=[];page.on('pageerror',error=>errors.push(String(error)));
  await setupProjects(page);
  await page.getByRole('button',{name:'IDEA',exact:true}).click();
  await page.getByLabel('搜索仓库或模块').fill('duct-client');
  await expect(page.getByLabel('项目目录',{exact:true})).toHaveValue('pandora-sar/duct-client');
  await expect(page.locator('.ide-facts')).toContainText('/cards/root/pandora-sar/duct-client');
  await expect(page.locator('.ide-facts')).toContainText('bugfix/production-endpoint');
  await page.locator('.ide-copy').click();
  expect(await page.evaluate(()=>__copiedCommit)).toBe('97fffaa40fece1ba6d7b817235fe2c398d4fa33a');
  await page.getByRole('button',{name:'在 IDEA 打开',exact:true}).click();
  await expect(page.locator('.project-ide-dialog')).toHaveCount(0);
  await page.getByRole('button',{name:'IDEA',exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>__ideOpened.length)).toBe(2);
  expect(await page.evaluate(()=>__ideOpened)).toEqual([
    {card:'root',path:'pandora-sar/duct-client'},{card:'root',path:'pandora-sar/duct-client'},
  ]);
  expect(errors).toEqual([]);
});

test('IDEA launch failure remains retryable and closing the chooser preserves the work surface', async ({ page }) => {
  await setupProjects(page);
  await page.evaluate(()=>{window.__ideSelected.root='pandora-sar/duct-client';window.__ideaFail=true;});
  await page.getByRole('button',{name:'IDEA',exact:true}).click();
  await expect(page.getByRole('alert')).toContainText('未找到 IDEA');
  await page.getByRole('button',{name:'重试打开',exact:true}).click();
  await expect(page.locator('.project-ide-dialog')).toHaveCount(0);
  await page.getByRole('button',{name:'选择 IDEA 项目',exact:true}).click();
  await expect(page.getByLabel('项目目录',{exact:true})).toHaveValue('pandora-sar/duct-client');
  await page.keyboard.press('Escape');
  await expect(page.locator('.project-ide-dialog')).toHaveCount(0);
  await expect(page.locator('#termModal')).toBeVisible();
  expect(await page.evaluate(()=>__native.filter(n=>/hide_work_surface|peek_work_surface/.test(n)))).toEqual([]);
});

test('IDEA chooser rejects stale previews and closes when switching Cards', async ({ page }) => {
  await setupProjects(page);
  await page.getByRole('button',{name:'选择 IDEA 项目',exact:true}).click();
  await page.evaluate(()=>{window.__holdProject=true;});
  await page.getByLabel('项目目录',{exact:true}).selectOption('pandora-sar');
  await page.waitForFunction(()=>window.__releaseProject);
  await page.getByLabel('项目目录',{exact:true}).selectOption('pandora-sar/duct-client');
  await expect(page.locator('.ide-facts')).toContainText('修复生产地址');
  await page.evaluate(()=>__releaseProject());
  await expect(page.locator('.ide-facts')).not.toContainText('迟到的旧项目');
  await page.evaluate(()=>setActiveTerm('sid-child'));
  await expect(page.locator('.project-ide-dialog')).toHaveCount(0);
  await page.getByRole('button',{name:'IDEA',exact:true}).click();
  await page.getByLabel('项目目录',{exact:true}).selectOption('pandora-sar/duct-client');
  await expect(page.locator('.ide-facts')).toContainText('/cards/child/pandora-sar/duct-client');
});

test('terminal readiness cannot steal an IDEA directory input and Esc keeps the workspace tab', async ({ page }) => {
  await setupProjects(page);
  await page.getByRole('button',{name:'选择 IDEA 项目',exact:true}).click();
  await page.getByLabel('项目目录',{exact:true}).selectOption('$custom');
  const input=page.getByLabel('本卡内的相对目录');
  await input.fill('pandora-sar/duct-client');
  await page.evaluate(()=>{
    const f=document.createElement('iframe');f.className='termframe';f.dataset.sid='sid-root';
    document.querySelector('.termstack').appendChild(f);
    f.contentDocument.body.innerHTML='<textarea class="xterm-helper-textarea"></textarea>';
    focusTerm(f);wsFocusTerm(f);renderTermIdentity('sid-root');
  });
  await expect(input).toBeFocused();
  await page.keyboard.press('Escape');
  await page.getByRole('button',{name:'工作区',exact:true}).click();
  await page.getByRole('button',{name:'选择 IDEA 项目',exact:true}).click();
  await page.keyboard.press('Escape');
  await expect(page.locator('.workspace-panel')).toBeVisible();
  await expect(page.locator('#termModal')).toBeVisible();
});
