// V3-light work-surface reader: a card with no legacy external resources must
// still discover local files, open them beside the live terminal, and persist
// the card-scoped tab state through the server API.
const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');
test.use({ viewport: { width: 1920, height: 1080 } });

test('Reader fallback preserves content and tab state when Delivery Map JS is unavailable', async ({ page }) => {
  const pageErrors = []; page.on('pageerror', err => pageErrors.push(String(err)));
  await page.addInitScript(() => {
    window.__READER_SAVES = [];
    window.__ANCHOR_SAVES = [];
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    const card = {
      id: 'card-1', name: 'stray 长期主卡', agent: 'codex', status: 'active', level: 1,
      sessions: ['sid-1'], artifacts: [], progress: '已完成资源数据收敛。',
      code_location: { branch: 'feature/card-1', worktree: '/work/demo/.claude/worktrees/card-1', is_worktree: true },
      last_activity_at: new Date().toISOString(),
    };
    const child = { id: 'card-child', name: '生产界面对齐', agent: 'codex', status: 'active',
      sessions: ['sid-child'], parent_session_id: 'sid-1', artifacts: [], last_activity_at: new Date().toISOString() };
    const resources = [{
      id: 'rid-done', card_id: 'card-1', type: 'url', kind: 'url',
      resource_type: 'mr', ref_id: '28591662', title: '已沉淀排查手册', subtitle: 'mw-docs · !28591662', status: 'merged', url: 'https://example.test/mr/28591662', mtime: 0,
    }, {
      id: 'rid-mr', card_id: 'card-1', type: 'url', kind: 'url',
      resource_type: 'mr', ref_id: '28591661', title: '补齐资源工作面层级', subtitle: 'claude-stray · !28591661', status: 'approved', url: 'https://example.test/mr/28591661', mtime: 0,
    }, {
      id: 'rid-issue', card_id: 'card-1', type: 'url', kind: 'url',
      resource_type: 'issue', ref_id: '82910041', title: '长跑卡片资源过载', status: 'open', url: 'https://example.test/issue/82910041', mtime: 0,
    }, {
      id: 'rid-cr', card_id: 'card-1', type: 'url', kind: 'url',
      resource_type: 'cr', ref_id: '34600001', title: 'Opt-1 生产切换', status: 'approved', url: 'https://example.test/cr/34600001', mtime: 0,
    }, {
      id: 'rid-deploy', card_id: 'card-1', type: 'url', kind: 'url',
      resource_type: 'deployment', ref_id: '155000211', title: '控制面权威模式发布', status: 'pending', url: 'https://example.test/deploy/155000211', mtime: 0,
    }, {
      id: 'rid-doc', card_id: 'card-1', type: 'url', kind: 'url',
      resource_type: 'doc', ref_id: 'DD-049', title: '卡片资源智能层决策', status: '', url: 'https://example.test/docs/DD-049', mtime: 0,
    }, {
      id: 'rid-md', card_id: 'card-1', type: 'file', kind: 'markdown',
      raw_title: 'guide.md', title: 'Agent 双路线设计', summary: '说明 Claude 与 Codex 的接棒边界。',
      subtitle: 'docs/guide.md', locator: 'docs/guide.md', status: '会话相关', mtime: 1,
      category: 'design', importance: 'primary', enrichment_state: 'ready',
    }, {
      id: 'rid-html', card_id: 'card-1', type: 'file', kind: 'html',
      raw_title: 'resource-workbench.html', title: '资源工作面交互原型', summary: '可交互体验。',
      subtitle: 'prototypes/resource-workbench.html', locator: 'prototypes/resource-workbench.html', status: '会话相关', mtime: 1,
      category: 'prototype', importance: 'primary', enrichment_state: 'ready',
    }, { id: 'rid-diff', card_id: 'card-1', type: 'diff', kind: 'diff',
      title: 'claude-stray 工作区变更', subtitle: '. · 12 files · +184 −31', status: '未提交', mtime: 1,
      file_count: 12, additions: 184, deletions: 31,
    }, { id: 'rid-commits', card_id: 'card-1', type: 'commits', kind: 'commits',
      title: 'claude-stray 分支提交', subtitle: 'feature/workbench · 3 commits ahead main', status: '3 个', mtime: 1,
    }];
    for(let i=1;i<=20;i++)resources.push({
      id:`rid-ref-${i}`,card_id:'card-1',type:'file',kind:'markdown',raw_title:`reference-${i}.md`,
      title:`参考资料 ${i}`,summary:`长卡片积累的第 ${i} 份背景资料。`,subtitle:`docs/reference-${i}.md`,
      locator:`docs/reference-${i}.md`,status:'会话相关',mtime:i+2,category:'reference',
      importance:'reference',enrichment_state:'ready',
    });
    window.__READER_RESOURCES = resources;
    let readerResourceLoads = 0;
    let readerRevision = 0;
    window.fetch = (url, opts = {}) => {
      const u = String(url);
      if (u.includes('/api/data')) return ok({ mindmap: { workspaces: [{ name: 'ws', initiatives: [card, child] }] }, archived: [], config: { lang: 'zh' } });
      if (u.includes('/api/live')) return ok({ live: {} });
      if (u.includes('/api/reader/resources')) {
        const response = ok({
          card_id: 'card-1',
          resources,
          state: {},
          workbench_revision: readerRevision,
        });
        return ++readerResourceLoads === 1
          ? new Promise(resolve => setTimeout(() => resolve(response), 4250))
          : response;
      }
      if (u.includes('/api/reader/content')) return u.includes('rid-diff')
        ? ok({ id: 'rid-diff', kind: 'diff', text: 'diff --git a/a b/a\n+aligned', files: [{status:'M',path:'a',additions:1,deletions:0}], file_count:1, additions:1, deletions:0, mtime: 1 })
        : u.includes('rid-commits') ? ok({ id:'rid-commits',kind:'commits',text:'commit abc\n    stabilize reader',count:1,mtime:1 })
        : ok({ id: 'rid-md', kind: 'markdown', text: '# 双路线\n\n**Codex** 接棒。', mtime: 1 });
      if (u.includes('/api/reader/hide') && opts.method === 'POST') { const {rid}=JSON.parse(opts.body);const at=resources.findIndex(x=>x.id===rid);if(at>=0)resources.splice(at,1);return ok({ok:true}); }
      if (u.includes('/api/set-anchor') && opts.method === 'POST') { const body=JSON.parse(opts.body);window.__ANCHOR_SAVES.push(body);if(body.id===child.id)child.name=body.anchor;return ok({ok:true,anchor:body.anchor}); }
      if (u.includes('/api/reader/state') && opts.method === 'POST') {
        const intent = JSON.parse(opts.body);
        window.__READER_SAVES.push(intent);
        readerRevision += 1;
        return ok({ workbench_revision: readerRevision, state: {} });
      }
      if (u.includes('/api/terminals')) return ok({ terminals: [{ sid: 'sid-1', url: 'about:blank' }] });
      if (u.includes('/api/terminal')) {
        const sid=JSON.parse(opts.body||'{}').sid;
        return ok({ sid, url: `about:blank#${sid}`, reused: true });
      }
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });
  await page.goto(COCKPIT+'?k=lan-token');
  await page.waitForFunction(() => typeof window.setActiveTerm === 'function');
  await page.evaluate(async () => {
    // Normal work surfaces use the AI-screened Delivery rail (covered by
    // delivery-map.spec.js).  This file owns the lower-level Reader fallback,
    // so explicitly model the exceptional partial-deploy/asset-failure case.
    window.StrayDeliveryMap=null;
    document.documentElement.classList.add('surface-host');document.body.classList.add('surface-mode');await loadData(); const modal=getTermModal(),frame=addTerm('sid-1','about:blank',true);frame.dataset.ready='1';_revealTerm(modal);setActiveTerm('sid-1');
  });

  const resource = page.locator('.termres .reader-res', { hasText: 'Agent 双路线设计' });
  await expect(page.locator('.termside .ws-kicker')).toHaveText('CURRENT WORKSET');
  await expect(page.locator('.termside .ws-nav-meta')).toContainText('1 / 5 个工作项');
  await expect(page.locator('.termside .family-nav-root')).toContainText('stray 长期主卡');
  await expect(page.locator('.termside .tside-item')).toHaveCount(1);
  await expect(page.locator('.termside .tside-item')).toContainText('生产界面对齐');
  const renamedChild = page.locator('.termside .tside-item', { hasText: '生产界面对齐' });
  await renamedChild.hover();
  await renamedChild.locator('.ts-rename').click();
  await page.locator('#rtName').fill('子卡标题已重命名');
  await page.locator('#rtGo').click();
  await expect.poll(() => page.evaluate(() => window.__ANCHOR_SAVES)).toEqual([{id:'card-child',anchor:'子卡标题已重命名'}]);
  await expect(page.locator('.termside .tside-item')).toContainText('子卡标题已重命名');
  await expect(page.locator('.termside .family-nav-children')).not.toContainText('stray 长期主卡');
  await expect(page.locator('.termidentity')).toContainText('webterminal · stray 长期主卡');
  await expect(page.locator('.termidentity .term-agent')).toHaveText('codex · connected');
  const sameTabAnimation = await page.evaluate(() => { const f=document.querySelector('.termstack iframe[data-sid="sid-1"]');f.style.animation='none';setActiveTerm('sid-1');return f.style.animation; });
  expect(sameTabAnimation).not.toContain('termSwap');
  await expect(page.locator('.termres .reader-res', { hasText: '补齐资源工作面层级' })).not.toContainText('claude-stray · !28591661');
  await expect(page.locator('.termres .reader-res', { hasText: '补齐资源工作面层级' }).locator('.rc-l')).toHaveAttribute('title', /claude-stray · !28591661/);
  await expect(page.locator('.termres .reader-res', { hasText: '补齐资源工作面层级' })).toContainText('已通过');
  await expect(page.locator('.reader-type-group')).toHaveCount(5);
  await expect(page.locator('.reader-type-group').nth(0).locator('.tr-h')).toContainText('MR · 2');
  await expect(page.locator('.reader-type-group').nth(1).locator('.tr-h')).toContainText('ISSUE · 1');
  await expect(page.locator('.reader-type-group').nth(2).locator('.tr-h')).toContainText('CR · 1');
  await expect(page.locator('.reader-type-group').nth(3).locator('.tr-h')).toContainText('DEPLOY · 1');
  await expect(page.locator('.reader-type-group').nth(4).locator('.tr-h')).toContainText('DOC · 1');
  await expect(page.locator('.reader-type-group[data-resource-type="mr"] .reader-external-row')).toHaveCount(2);
  await expect(page.locator('.reader-type-group[data-resource-type="mr"] .reader-external-row').nth(0)).toContainText('补齐资源工作面层级');
  await expect(page.locator('.reader-type-group[data-resource-type="mr"] .reader-external-row').nth(1)).toContainText('已沉淀排查手册');
  await expect(page.locator('.reader-type-group[data-resource-type="mr"]')).toContainText('已沉淀排查手册');
  await expect(page.locator('.reader-type-group[data-resource-type="mr"]')).toContainText('已合并');
  await expect(page.locator('.reader-external-row')).toHaveCount(6);
  await expect(page.locator('.reader-external-row .rc-ty')).toHaveCount(0);
  await expect(page.locator('.termres')).not.toContainText('待你处理');
  await expect(page.locator('.termres')).not.toContainText('关键资料');
  await expect(page.locator('.termres')).not.toContainText('更多资料');
  await expect(page.locator('.reader-materials')).not.toHaveAttribute('open', '');
  await expect(page.locator('.reader-materials summary')).toContainText(/本地资料\s*· 22/);
  await expect(page.locator('.reader-material-row')).toHaveCount(22);
  await expect(page.locator('.reader-material-search')).toHaveCount(1);
  const collapsedMaterialsStyle = await page.locator('.reader-materials').evaluate(el => {
    const box=getComputedStyle(el),summary=getComputedStyle(el.querySelector('summary'));
    return {border:box.borderTopWidth,radius:box.borderRadius,background:box.backgroundColor,summaryHeight:summary.height};
  });
  expect(collapsedMaterialsStyle).toEqual({border:'0px',radius:'0px',background:'rgba(0, 0, 0, 0)',summaryHeight:'25px'});
  await expect(page.locator('.termres .reader-res', { hasText: 'claude-stray 分支提交' })).toContainText('3 个');
  await expect(page.locator('.reader-rail-scroll .reschip.loc')).toHaveCount(2);
  const locationStyle = await page.locator('.reader-rail-scroll .reschip.loc').first().evaluate(el => {
    const row=getComputedStyle(el),copy=getComputedStyle(el.querySelector('.rc-copy'));
    return {height:row.height,columns:row.gridTemplateColumns,copyOpacity:copy.opacity};
  });
  expect(locationStyle.height).toBe('34px');
  expect(locationStyle.columns.split(' ').length).toBe(3);
  expect(locationStyle.copyOpacity).toBe('0');
  await page.locator('.reader-materials summary').click();
  await expect(page.locator('.reader-materials')).toHaveAttribute('open', '');
  await page.locator('.reader-material-search').fill('Agent 双路线');
  await expect(page.locator('.reader-material-row:visible')).toHaveCount(1);
  await expect(page.locator('.reader-material-row:visible')).toContainText('Agent 双路线设计');
  await page.evaluate(async () => {
    window.__READER_RESOURCES.find(item => item.id === 'rid-done').status = 'closed';
    const row = findRowForSid('sid-1'), rail = document.querySelector('.termres');
    delete rail.dataset.readerSig;
    await loadReaderResources(row, rail, codeLocList(row), true);
  });
  await expect(page.locator('.reader-materials')).toHaveAttribute('open', '');
  await expect(page.locator('.reader-material-search')).toHaveValue('Agent 双路线');
  await expect(page.locator('.reader-material-row:visible')).toHaveCount(1);
  await expect(page.locator('.reader-type-group[data-resource-type="mr"]')).toContainText('已关闭');
  await page.locator('.reader-material-search').fill('');
  await expect(page.locator('.reader-material-row:visible')).toHaveCount(22);
  await expect(resource.locator('.rc-sub')).toHaveCount(0);
  await expect(page.locator('.reader-rail-head .rail-title')).toHaveText('外部资源');
  await expect(page.locator('.reader-rail-head .rail-sub')).toHaveText('按对象类型分组 · 点击在中央展开');
  await page.waitForTimeout(700); // include the resource rail's delayed entrance animation
  const geometry = await page.evaluate(() => { const box=s=>document.querySelector(s).getBoundingClientRect();const l=box('.termside'),c=box('.termbox'),r=box('.termres');return {left:Math.round(l.width),center:Math.round(c.width),right:Math.round(r.width),leftGap:Math.round(c.left-l.right),rightGap:Math.round(r.left-c.right),railCenterGap:Math.round((r.top+r.bottom-c.top-c.bottom)/2),railBottomOver:Math.round(r.bottom-c.bottom)}; });
  expect(geometry.left).toBe(344); expect(geometry.right).toBe(302);
  expect(geometry.center).toBeGreaterThanOrEqual(1170);
  expect(geometry.leftGap).toBe(8); expect(geometry.rightGap).toBe(8);
  expect(Math.abs(geometry.railCenterGap)).toBeLessThanOrEqual(1); expect(Math.abs(geometry.railBottomOver)).toBeLessThanOrEqual(1);
  const resourceStyle=await resource.locator('.rc-l').evaluate(el=>({font:getComputedStyle(el).fontSize,whiteSpace:getComputedStyle(el).whiteSpace,lineHeight:getComputedStyle(el).lineHeight}));
  expect(resourceStyle).toEqual({font:'11.5px',whiteSpace:'nowrap',lineHeight:'34px'});
  await page.locator('.ttab.on > .tt-status:not(.ttd)').evaluate(el => el.classList.add('running'));
  const tabStyle = await page.locator('.ttab.on').evaluate(el => { const s=getComputedStyle(el),d=getComputedStyle(el.querySelector('.tt-status'));return {height:s.height,font:s.fontSize,weight:s.fontWeight,gap:s.gap,border:s.borderTopColor,bg:s.backgroundColor,dot:d.width,spin:d.animationName}; });
  expect(tabStyle).toMatchObject({height:'40px',font:'11.5px',weight:'500',gap:'7px',bg:'rgb(29, 29, 36)',dot:'9px',spin:'spin'});
  expect(tabStyle.border).not.toBe('rgb(45, 45, 54)');
  // A stale loader from another async open must disappear as soon as an
  // existing terminal is selected. Hidden durable tabs retain order without
  // becoming a second visible navigator.
  await page.evaluate(() => { showTermLoading('stale chat');setActiveTerm('sid-1'); });
  await expect(page.locator('.term-loading')).toBeHidden();
  await page.evaluate(() => { for(let i=2;i<=10;i++)addTerm(`sid-${i}`,'about:blank',true);WORKBENCH.dispatch({type:'TABS_REPLACE',sids:Array.from({length:10},(_,i)=>`sid-${i+1}`),active:'sid-10'});setActiveTerm('sid-10'); });
  await page.waitForTimeout(50);
  const tabScroll = await page.locator('.termtabs').evaluate(el => ({left:el.scrollLeft,width:el.clientWidth,full:el.scrollWidth,wrap:getComputedStyle(el).flexWrap}));
  expect(tabScroll.wrap).toBe('nowrap'); expect(tabScroll.width).toBe(0);
  expect(tabScroll.left).toBe(0);
  await page.evaluate(() => document.querySelector('.ttab')?.click());
  await expect.poll(() => page.locator('#termModal').getAttribute('data-sid')).toBe('sid-1');
  await page.mouse.move(0,0);
  const scrollbar = await page.locator('.reader-rail-scroll').evaluate(el => ({width:getComputedStyle(el,'::-webkit-scrollbar').width,rest:getComputedStyle(el,'::-webkit-scrollbar-thumb').backgroundColor}));
  expect(scrollbar.width).toBe('6px'); expect(scrollbar.rest).toBe('rgba(0, 0, 0, 0)');
  await page.locator('.reader-rail-scroll').hover();
  expect(await page.locator('.reader-rail-scroll').evaluate(el => getComputedStyle(el,'::-webkit-scrollbar-thumb').backgroundColor)).not.toBe('rgba(0, 0, 0, 0)');
  await expect(page.locator('.termres')).not.toContainText('??');
  if(process.env.STRAY_CAPTURE){await page.waitForTimeout(700);await page.screenshot({path:'/tmp/stray-v3-surface.png'});}
  await expect(resource).toContainText('Agent 双路线设计');
  await page.evaluate(() => {
    const original=window.refitTermFrame;
    window.__READER_OPEN_REFITS=0;
    window.refitTermFrame=(frame)=>{window.__READER_OPEN_REFITS++;return original(frame);};
    // Re-rendering the workbench while a slow document request is pending
    // must not invalidate/restart that request forever.
    const originalFetch=window.fetch;
    window.fetch=(url,...args)=>{
      const response=originalFetch(url,...args);
      return String(url).includes('/api/reader/content')&&String(url).includes('rid-md')
        ? new Promise((resolve,reject)=>setTimeout(()=>Promise.resolve(response).then(resolve,reject),250))
        : response;
    };
    window.__READER_RENDER_SPAM=setInterval(()=>renderReader('card-1'),25);
  });
  if (!(await page.locator('.reader-materials').evaluate(el => el.open))) {
    await page.locator('.reader-materials summary').click();
  }
  await resource.click();
  expect(await page.evaluate(() => ({ current: currentReaderCard(), state: WORKBENCH.readerSnapshot('card-1'), paneHidden: document.querySelector('.readerpane').hidden }))).toEqual({ current: 'card-1', state: { open: ['rid-md'], active: 'rid-md', mode: 'split', ratio: .52 }, paneHidden: false });
  await expect(page.locator('.readerdoc h1')).toHaveText('双路线');
  await page.evaluate(() => clearInterval(window.__READER_RENDER_SPAM));
  await expect(page.locator('.readerdoc strong')).toHaveText('Codex');
  await expect.poll(() => page.evaluate(() => window.__READER_OPEN_REFITS)).toBeGreaterThan(0);
  const splitGeometry=await page.evaluate(() => {
    const f=document.querySelector('.termstack iframe[data-sid="sid-1"]');
    const stack=document.querySelector('.termstack').getBoundingClientRect();
    const work=document.querySelector('.termwork').getBoundingClientRect();
    return {stack:stack.width,work:work.width,frame:f.getBoundingClientRect().width};
  });
  expect(splitGeometry.stack).toBeLessThan(splitGeometry.work * .55);
  expect(Math.abs(splitGeometry.frame-splitGeometry.stack)).toBeLessThanOrEqual(1);
  // AI may replace the display title with Chinese. Preview addressing must
  // still use the immutable locator/raw filename, never that friendly title.
  await page.locator('.termres .reader-res', { hasText: '资源工作面交互原型' }).click();
  await expect(page.locator('.readerbody iframe[data-rid="rid-html"]')).toHaveAttribute('src', /\/preview\/rid-html\/resource-workbench\.html\?k=lan-token$/);
  await page.evaluate(() => closeReaderResource(null, 'rid-html'));
  // Polling must preserve the local open-tab state instead of treating every
  // other snapshot as a first load and restoring stale server state.
  const stableRail = await page.evaluate(async () => { const row=findRowForSid('sid-1'),res=document.querySelector('.termres'),node=res.querySelector('.reader-res'),locs=codeLocList(row);window.__FIRST_READER_ROW=node;await loadReaderResources(row,res,locs,true);await loadReaderResources(row,res,locs,true);return res.querySelector('.reader-res')===node; });
  expect(stableRail).toBe(true);
  await expect(page.locator('.readertab')).toHaveCount(1);
  await expect(page.locator('.readertab')).toContainText('Agent 双路线设计');
  await page.locator('.reader-source').click();
  await expect(page.locator('.readercode')).toContainText('# 双路线');
  await expect(page.locator('.reader-source')).toHaveText('预览');
  await page.locator('.termres .reader-res', { hasText: 'claude-stray 工作区变更' }).click();
  await expect(page.locator('.readercode')).toContainText('+aligned');
  await page.evaluate(() => {
    const original=window.refitTermFrame;
    window.__READER_TERM_REFITS=0;
    window.__TTYD_FIT_CALLS=0;
    window.refitTermFrame=(frame)=>{window.__READER_TERM_REFITS++;return original(frame);};
  });
  await page.locator('.readeractions button', { hasText: '收起' }).click();
  await expect(page.locator('.readerpane')).toBeHidden();
  expect(await page.evaluate(() => {
    const stack=document.querySelector('#termModal .termstack').getBoundingClientRect();
    const work=document.querySelector('#termModal .termwork').getBoundingClientRect();
    return Math.abs(stack.width-work.width);
  })).toBeLessThanOrEqual(1);
  await expect.poll(() => page.evaluate(() => window.__READER_TERM_REFITS)).toBeGreaterThan(0);
  await page.evaluate(() => {
    const fakeFrame={
      dataset:{},
      classList:{contains:()=>false},
      getClientRects:()=>[{}],
      contentWindow:{
        term:{fit:()=>window.__TTYD_FIT_CALLS++},
        Event:window.Event,
        dispatchEvent:()=>{},
      },
    };
    refitTermFrame(fakeFrame);
  });
  await expect.poll(() => page.evaluate(() => window.__TTYD_FIT_CALLS)).toBeGreaterThan(0);
  await resource.hover();await expect(resource.locator('.rc-remove')).toBeVisible();
  await resource.locator('.rc-remove').click();
  await expect(page.locator('.termres .reader-res', { hasText: 'Agent 双路线设计' })).toHaveCount(0);
  if(process.env.STRAY_CAPTURE) await page.screenshot({path:'/tmp/stray-v3-reader-code.png'});
  await expect.poll(() => page.evaluate(() => window.__READER_SAVES.length)).toBeGreaterThan(0);
  const readerSaves = await page.evaluate(() => window.__READER_SAVES);
  expect(readerSaves.every(save => (
    typeof save.event_id === 'string'
    && Number.isInteger(save.expected_revision)
    && typeof save.action === 'string'
    && ['open', 'activate', 'close', 'mode', 'ratio'].includes(save.action)
    && !Object.hasOwn(save, 'state')
  ))).toBe(true);
  expect(readerSaves.map(save => save.action)).toEqual(
    expect.arrayContaining(['open', 'close', 'mode']),
  );
  expect(pageErrors).toEqual([]);
});

test('resource failures leave a truthful retry state instead of整理 forever', async ({ page }) => {
  await page.addInitScript(() => {
    const ok = body => Promise.resolve({
      ok: true, status: 200, json: () => Promise.resolve(body),
    });
    const card = {
      id: 'card-missing-resources',
      name: '资源失败态',
      agent: 'codex',
      status: 'active',
      sessions: ['sid-missing-resources'],
      artifacts: [],
      last_activity_at: new Date().toISOString(),
    };
    window.fetch = url => {
      const value = String(url);
      if (value.includes('/api/data')) {
        return ok({
          mindmap: { workspaces: [{ name: 'ws', initiatives: [card] }] },
          archived: [],
          config: { lang: 'zh' },
        });
      }
      if (value.includes('/api/reader/resources')) {
        return Promise.resolve({
          ok: false,
          status: 404,
          json: () => Promise.resolve({ error: 'card not found' }),
        });
      }
      if (value.includes('/api/live')) return ok({ live: {} });
      if (value.includes('/api/terminals')) return ok({ terminals: [] });
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof window.setActiveTerm === 'function');
  await page.evaluate(async () => {
    document.body.classList.add('surface-mode');
    await loadData();
    const modal = getTermModal();
    const frame = addTerm('sid-missing-resources', 'about:blank', true);
    frame.dataset.ready = '1';
    _revealTerm(modal);
    setActiveTerm('sid-missing-resources');
  });

  await expect(page.locator('.termres')).toContainText('卡片资料尚未建立');
  await expect(page.locator('.termres')).toContainText('重试');
  await expect(page.locator('.termres')).not.toContainText('正在整理');
});
