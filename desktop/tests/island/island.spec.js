// Sandboxed UI tests for the attention Dynamic Island (DD-044 切片2). Loads the
// REAL island/index.html in headless Chromium, injects mock /api/data + /api/live
// (via window.__ISLAND_MOCK) and a mock __TAURI__ bridge. Verifies the top-level
// independent parent/child Attention, grouping, rendering, and click→summon.
const { test, expect } = require('@playwright/test');
const path = require('path');

const ISLAND = 'file://' + path.resolve(__dirname, '../../island/index.html');

// A calm parent (c5) has a needs_you child (c5a). The child remains visible in
// family affordances, but cannot replace c5's own attention band.
const DATA = {
  mindmap: { workspaces: [
    { name: 'hsf-workspace', initiatives: [
      { id: 'c1', name: 'HSF E2E 仓库规范梳理', sessions: ['s1'], t: '5天' },
      { id: 'c2', name: 'HSF RPC 方向 OKR 梳理', sessions: ['s2'], t: '1h' },
      { id: 'c3', name: 'HSF 机器人人格库建设', sessions: ['s3'], t: '2m' },
      { id: 'c4', name: '新卡 · hsf-workspace', sessions: ['s4'], t: '2天' },
    ]},
    { name: 'claude-stray', initiatives: [
      { id: 'c5', name: 'claude-stray 驾驶舱', sessions: ['s5'], t: '6h' },
      // Stable Card ancestry must work without the legacy parent_session_id.
      { id: 'c5a', name: 'DD-044 桌面壳', sessions: ['s5a'], parent_id: 'c5', t: '3h' },
      { id: 'c5b', name: 'DD-030 归档周视图', sessions: ['s5b'], parent_session_id: 's5', t: '9天' }, // idle 子卡 → 默认收起
    ]},
    { name: 'ai-study', initiatives: [
      { id: 'c6', name: '第 0 课地图制作', sessions: ['s6'], t: '30天' },
    ]},
    { name: 'fitness', initiatives: [
      { id: 'c7', name: '健身计划完整协商与执行', sessions: ['s7'], t: '6天' },
    ]},
  ]},
};
const LIVE = {
  s1: { status: 'needs_you', reason: '确认是否落地 CI 性能分析文档' },
  s2: { status: 'needs_you', reason: '确认是否合并 KR4 进 O1' },
  s3: { status: 'running' },
  s4: { status: 'idle' },
  s5: { status: 'idle' },              // calm parent
  s5a: { status: 'needs_you', reason: '等你确认合并到主卡' }, // subcard → rolls up to c5
  s5b: { status: 'idle' },             // idle subcard → collapsed under c5 by default
  s6: { status: 'running' },
  s7: { status: 'idle' },
};

async function mount(page, { data = DATA, live = LIVE, workbench } = {}) {
  workbench=workbench||{sids:data.mindmap.workspaces.flatMap(w=>w.initiatives).map(c=>c.current_session_id||(c.sessions||[])[0]).filter(Boolean),active:'',tabs:[]};
  await page.addInitScript(({ data, live, workbench }) => {
    window.__MOCK_CALLS = [];
    window.__MOCK_INVOKE = (cmd, args) => { window.__MOCK_CALLS.push({ cmd, args }); return Promise.resolve(null); };
    window.__MOCK_LISTEN = () => Promise.resolve(() => {});
    window.__ISLAND_MOCK = { data, live, workbench };
  }, { data, live, workbench });
  await page.goto(ISLAND);
  // L1 is the always-rendered contract. Waiting for an L3 leaf made an
  // all-idle fixture burn the full timeout because quiet bands are collapsed.
  await page.waitForFunction(() => document.querySelector('#spectrum')?.children.length > 0);
}

test('island hide button is available in each layer without expanding, dragging or opening a Card', async ({ page }) => {
  await mount(page);
  const hide = page.getByRole('button', { name: '隐藏灵动岛' });
  for (const [level, width] of [[1, 320], [2, 420], [3, 548]]) {
    await page.setViewportSize({ width, height: 600 });
    await page.evaluate(lv => { window.__island.setLevel(lv); document.body.classList.add('widget'); }, level);
    await expect(hide).toBeVisible();
    const position = await hide.boundingBox();
    expect(position.x + position.width).toBeLessThanOrEqual(width);
    expect(position.y).toBeLessThan(20);
    await hide.click();
    expect(await page.evaluate(() => window.__island.getLevel())).toBe(level);
  }
  const commands = await page.evaluate(() => window.__MOCK_CALLS.filter(call => call.cmd !== 'island_resize'));
  expect(commands.filter(call => call.cmd === 'hide_companion')).toHaveLength(3);
  expect(commands.some(call => /drag_|work_surface|open_dashboard/.test(call.cmd))).toBe(false);

  // An IPC failure keeps the action available for retry instead of pretending
  // the native window is hidden just because a DOM flag changed.
  await page.evaluate(() => {
    const invoke = window.__MOCK_INVOKE;
    window.__MOCK_INVOKE = (cmd, args) => cmd === 'hide_companion' ? Promise.reject(new Error('native failure')) : invoke(cmd, args);
  });
  await hide.click();
  await expect(hide).toBeEnabled();
  await expect(hide).toHaveAttribute('title', '隐藏失败，请重试');
});

test('L1 主卡条有可读基线,并随子卡数自动伸长包住所有状态点', async ({ page }) => {
  const children = Array.from({ length: 8 }, (_, i) => ({
    id: `child-${i}`, name: `子卡${i + 1}`, parent_id: 'root', sessions: [`child-sid-${i}`],
    attention_phase: ['running', 'done_unread', 'idle'][i % 3],
  }));
  await mount(page, { data: { mindmap: { workspaces: [{ name: 'width', initiatives: [
    { id: 'root', name: '多子卡主卡', sessions: ['root-sid'], attention_phase: 'idle' },
    ...children,
  ] }] } }, live: {} });

  const geometry = await page.locator('#spectrum .radar-card').evaluate(card => {
    const seg = card.querySelector('.seg').getBoundingClientRect();
    const dots = [...card.querySelectorAll('.subdot')].map(dot => dot.getBoundingClientRect());
    return { segWidth: seg.width, segLeft: seg.left, segRight: seg.right,
      firstDotLeft: dots[0].left, lastDotRight: dots[dots.length - 1].right };
  });
  expect(await page.locator('#spectrum .subdot').count()).toBe(8);
  expect(geometry.segWidth).toBeGreaterThanOrEqual(22);
  expect(geometry.segLeft).toBeLessThanOrEqual(geometry.firstDotLeft);
  expect(geometry.segRight).toBeGreaterThanOrEqual(geometry.lastDotRight);
});

test('L1 无子卡主卡使用紧凑的 22px 基线', async ({ page }) => {
  await mount(page, { data: { mindmap: { workspaces: [{ name: 'compact', initiatives: [
    { id: 'solo', name: '单卡', sessions: ['solo-sid'], attention_phase: 'running' },
  ] }] } }, live: {} });

  const width = await page.locator('#spectrum .seg').evaluate(
    segment => segment.getBoundingClientRect().width,
  );
  expect(width).toBe(22);
});

test('工作中的子卡只显示家族状态，不覆盖主卡待查看 band', async ({ page }) => {
  const initiatives = [
    { id: 'root', name: 'stray 长期主卡', sessions: ['root-sid'], attention_phase: 'done_unread' },
    { id: 'child', name: '状态修复子卡', parent_id: 'root', sessions: ['child-sid'], attention_phase: 'running' },
  ];
  await mount(page, { data: { mindmap: { workspaces: [{ name: 'rollup', initiatives }] } }, live: {} });

  expect(await page.locator('#spectrum .seg.review').count()).toBe(1);
  expect(await page.locator('#spectrum .subdot.running').count()).toBe(1);
  await page.evaluate(() => window.__island.setLevel(3));
  const root = page.locator('#mind .leaf:not(.sub)', { hasText: 'stray 长期主卡' });
  await expect(root).toHaveClass(/review/);
  await expect(root.locator('.lnote2')).not.toContainText('状态修复子卡');
});

test('岛立即采用不旧于整板快照的 revisioned SSE 状态', async ({ page }) => {
  const init = {
    id: 'card::live', name: '实时状态卡', work_state: 'active',
    agent_activity: 'needs_user', activity_reason: 'next_step', card_revision: 4,
    current_session_id: 'live-sid', sessions: ['live-sid'],
  };
  await mount(page, {
    data: { mindmap: { workspaces: [{ name: 'stray', initiatives: [init] }] } },
    live: { 'live-sid': {
      card_id: 'card::live', card_revision: 5, status: 'running',
      status_since: '2026-08-12T06:14:43.495Z',
    } },
  });

  expect(await page.locator('#spectrum .seg.running').count()).toBe(1);
  expect(await page.locator('#spectrum .seg.needs').count()).toBe(0);
});

test('控制面原因码不会作为 completed / next_step 裸露在岛上', async ({ page }) => {
  const initiatives = [
    { id: 'review-code', name: '结果卡', work_state: 'active',
      agent_activity: 'done_unread', activity_reason: 'completed', sessions: ['review-code-sid'] },
    { id: 'needs-code', name: '决策卡', work_state: 'active',
      agent_activity: 'needs_user', activity_reason: 'next_step', sessions: ['needs-code-sid'] },
  ];
  await mount(page, { data: { mindmap: { workspaces: [{ name: 'reason-copy', initiatives }] } }, live: {} });

  await expect(page.locator('#l2list .row.review .note')).toHaveText('有新结果，待你查看');
  await expect(page.locator('#l2list .row.needs .note')).toHaveText('待你决定下一步');
});

test('18 张主卡：进展不被通用状态覆盖，颜色与看板一致，头部完整可读', async ({ page }) => {
  await page.setViewportSize({ width: 548, height: 1100 });
  const card = (id, agent_activity, activity_reason, rest = {}) => ({
    id, name: id, sessions: [id], work_state: 'active', agent_activity, activity_reason, ...rest,
  });
  const initiatives = [
    card('HSF 问题排查', 'needs_user', 'next_step', { scan_line: '可信度修复已推送，待 CI' }),
    card('预热调用次数计算', 'needs_user', 'next_step', { parent_id: 'HSF 问题排查', scan_line: 'lifecycleLock 已移除，待压测确认' }),
    card('子卡结果', 'done_unread', 'completed', { parent_id: 'HSF 问题排查', scan_line: '压测结果已返回' }),
    card('AE 网关多租户校验', 'running', 'executing', { scan_line: '两个 MR 已推送，待远端验证' }),
    card('执行失败', 'needs_user', 'turn_failed', { scan_line: '上轮已通过' }),
    card('新结果', 'done_unread', 'completed', { progress: '测试通过，待合并\n完整明细' }),
    card('挂起卡', null, null, { work_state: 'snoozed' }),
    card('闲置卡', 'idle', 'user_deferred'),
    ...Array.from({ length: 12 }, (_, i) => card(`其他主卡 ${i + 1}`, 'needs_user', 'next_step')),
  ];
  await mount(page, { data: { mindmap: { workspaces: [{ name: 'work', initiatives }] } }, live: {} });
  await page.evaluate(() => window.__island.setLevel(3));
  for (const [id, note] of [
    ['HSF 问题排查', '可信度修复已推送，待 CI'],
    ['AE 网关多租户校验', '两个 MR 已推送，待远端验证'],
    ['执行失败', '执行遇到问题，待你处理'],
    ['新结果', '测试通过，待合并'],
  ]) {
    await expect(page.locator(`#mind .leaf[data-sid="${id}"] .lnote2`)).toHaveText(note);
    await expect(page.locator(`#l2list .row[data-sid="${id}"] .note`)).toHaveText(note);
  }
  await expect(page.locator('#mind .leaf.sub[data-sid="预热调用次数计算"] .lnote')).toHaveText('lifecycleLock 已移除，待压测确认');
  for (const [band, color] of [['needs', 'rgb(116, 176, 127)'], ['review', 'rgb(255, 180, 84)']]) {
    for (const selector of [`.seg.${band}`, `.subdot.${band}`, `.leaf.${band} .ld`, `.row.${band} .dot`]) {
      const styles = await page.locator(selector).evaluateAll(nodes => nodes.map(n => {
        const s = getComputedStyle(n); return [s.backgroundColor, s.animationName];
      }));
      expect(styles.length).toBeGreaterThan(0);
      expect(styles.every(([c, animation]) => c === color && animation === 'none')).toBe(true);
    }
  }
  await expect(page.locator('#mind .leaf.running .ld')).toHaveCSS('animation-name', 'ldspin');
  await expect(page.locator('#l3all')).toHaveText('当前工作集 · 20 项 · 18 个 family');
  await expect(page.locator('#l3sum .s-parked')).toHaveText('挂起 1');
  const counts = await page.locator('#l3sum b').allTextContents();
  expect(counts.reduce((sum, text) => sum + Number(text.split(' ').pop()), 0)).toBe(20);
  const header = await page.locator('.L3 .h').evaluate(h => {
    const title = h.querySelector('.all'), range = document.createRange(); range.selectNodeContents(title);
    return { titleLines: range.getClientRects().length, width: h.clientWidth, scrollWidth: h.scrollWidth,
      labels: [...h.querySelectorAll('.sum b')].map(b => b.getBoundingClientRect().top) };
  });
  expect(header.titleLines).toBe(1);
  expect(header.scrollWidth).toBeLessThanOrEqual(header.width);
  expect(new Set(header.labels).size).toBe(1);
});

test('三视图闭环(反转):点卡 → 呼出工作面(terminal);点 ▦ 小按钮 → 大看板定位卡', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => window.__island.setLevel(3));
  // 点卡(leaf 主体)→ 工作面(主操作,直接进去干活)
  await page.locator('#mind .leaf', { hasText: 'HSF E2E 仓库规范梳理' }).click();
  const ws = await page.evaluate(() => window.__MOCK_CALLS.filter(c => c.cmd === 'open_work_surface'));
  expect(ws.find(c => c.args.sid === 's1' && c.args.view === 'terminal')).toBeTruthy();

  // 点卡后岛收起(setLevel 1),重新展开 L3 再验小按钮
  await page.evaluate(() => window.__island.setLevel(3));
  // 点 ▦ 小按钮 → 大看板,定位到该卡
  await page.locator('#mind .leaf', { hasText: 'HSF E2E 仓库规范梳理' }).locator('.ldash').click();
  const dash = await page.evaluate(() => window.__MOCK_CALLS.filter(c => c.cmd === 'open_dashboard'));
  expect(dash.find(c => c.args.sid === 's1')).toBeTruthy();
});

test('顶部与浮动模式在明暗桌面上都保持小字可读对比度', async ({ page }) => {
  await page.setViewportSize({ width: 548, height: 1100 });
  await mount(page);
  await page.evaluate(() => window.__island.setLevel(3));
  for (const widget of [false, true]) {
    const minimum = await page.evaluate(widget => {
      document.body.classList.toggle('widget', widget);
      const rgb = color => color.match(/[\d.]+/g).map(Number);
      const luminance = channels => channels.slice(0, 3).map(n => {
        n /= 255; return n <= .04045 ? n / 12.92 : ((n + .055) / 1.055) ** 2.4;
      }).reduce((sum, n, i) => sum + n * [.2126, .7152, .0722][i], 0);
      const bg = rgb(getComputedStyle(document.querySelector('.island')).backgroundColor);
      const alpha = bg[3] ?? 1;
      return Math.min(...[0, 255].flatMap(desktop => {
        const background = luminance(bg.slice(0, 3).map(n => n * alpha + desktop * (1 - alpha)));
        return [...document.querySelectorAll('#mind .ln, #mind .lnote, #mind .lnote2, #mind .lt, #l3sum b')]
          .filter(node => node.textContent.trim())
          .map(node => {
            const foreground = luminance(rgb(getComputedStyle(node).color));
            return (Math.max(foreground, background) + .05) / (Math.min(foreground, background) + .05);
          });
      }));
    }, widget);
    expect(minimum).toBeGreaterThanOrEqual(4.5);
  }
});

test('L3 不把子卡 reason 伪装成父卡下一步', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => window.__island.setLevel(3));
  const c5 = page.locator('#mind .leaf.top', { hasText: 'claude-stray 驾驶舱' });
  // 名字在标题行；父卡自己没有 reason 时，不制造第二行。
  await expect(c5.locator('.lhead .ln')).toHaveText('claude-stray 驾驶舱');
  await expect(c5.locator('.lnote2')).toHaveCount(0);
});

test('L3 头部 ▦ 按钮 → open_dashboard(全局看板,无 sid)', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => window.__island.setLevel(3));
  await page.click('#l3dash');
  const calls = await page.evaluate(() => window.__MOCK_CALLS.filter(c => c.cmd === 'open_dashboard'));
  expect(calls.length).toBeGreaterThan(0);
  expect(calls[calls.length - 1].args.sid).toBeFalsy(); // 无 sid = 回全局看板
});

function worksetFixture() {
  const card=(id, activity, rest={})=>({id,name:id,sessions:[id],current_session_id:id,
    work_state:'active',agent_activity:activity,activity_reason:activity==='running'?'executing':'next_step',card_revision:4,...rest});
  const data={mindmap:{workspaces:[{name:'fixture',initiatives:[
    card('A','needs_user'),card('A-child','done_unread',{parent_id:'A',sessions:['old-child'],current_session_id:'new-child',subtitle:'当前子任务'}),
    card('B','idle'),card('B-child','running',{parent_id:'B'}),card('B-quiet','idle',{parent_id:'B'}),
    card('outside','running'),card('orphan','needs_user',{parent_id:'missing'}),
    card('archived-child',null,{parent_id:'B',work_state:'archived'}),
  ]}]}};
  const workbench={sids:['chat-sid','B-child','new-child','A','old-child'],active:'new-child',tabs:[
    {sid:'chat-sid',kind:'chat',agent:'codex'},
    {sid:'new-child',kind:'card',card_id:'A-child',origin_sid:'old-child',parent_card_id:'A'},
  ]};
  const live={'chat-sid':{status:'done_unread'}};
  return {data,live,workbench};
}

test('工作集与真实左翼共享成员、顺序、闲聊和当前项；父卡自身状态独立',async({page,context})=>{
  const fixture=worksetFixture();
  await mount(page,fixture);
  await page.evaluate(()=>window.__island.setLevel(3));
  const islandNames=await page.locator('#mind .leaf .ln').allTextContents();
  expect(islandNames).toEqual(['闲聊','B','B-child','B-quiet','A','A-child']);
  await expect(page.locator('#l3all')).toHaveText('当前工作集 · 4 项 · 2 个 family');
  await expect(page.locator('#mind .leaf[data-sid="B"]')).toHaveClass(/idle/);
  await expect(page.locator('#mind .leaf.current .ln')).toHaveText('A-child');
  expect(await page.locator('#mind .leaf').allTextContents()).not.toContain('outside');
  await expect(page.locator('#l3sum .s-run')).toHaveText('处理中 1');
  await expect(page.locator('#l3sum .s-review')).toHaveText('结果待查看 1'); // chat is not a Card
  expect(await page.evaluate(()=>window.__MOCK_CALLS.filter(c=>c.cmd==='sync_tray'))).toEqual([]);

  const rail=await context.newPage();
  await rail.addInitScript(({data,live,workbench})=>{
    const ok=body=>Promise.resolve({ok:true,status:200,json:async()=>body});
    window.fetch=url=>{
      const path=String(url);
      if(path.includes('/api/data'))return ok(data);
      if(path.includes('/api/live'))return ok({live});
      if(path.includes('/api/terminal-tabs'))return ok(workbench);
      if(path.includes('/api/terminals'))return ok({terminals:[]});
      return ok({});
    };
    window.EventSource=class{addEventListener(){}close(){}};
    window.__WORKSET_FIXTURE=workbench;
  },fixture);
  await rail.goto('file://'+path.resolve(__dirname,'../../../bin/cockpit.html'));
  await rail.evaluate(async()=>{
    document.body.classList.add('surface-mode');
    await loadData();await serverTerminalTabs();
    const state=window.__WORKSET_FIXTURE;
    WORKBENCH.dispatch({type:'TABS_REPLACE',sids:state.sids,active:state.active});
    const modal=getTermModal();addTerm(state.active,'about:blank',true);_revealTerm(modal);setActiveTerm(state.active);
  });
  await expect(rail.locator('.termside')).toBeVisible();
  const railNames=await rail.locator('.termside .fn-name,.termside .ts-name').allTextContents();
  expect(railNames).toEqual(islandNames);
  await expect(rail.locator('.termside .tside-item[aria-current="true"] .ts-name')).toHaveText('A-child');
  await rail.close();

  // Activity changes may update symbols but never reorder this navigation.
  await page.evaluate(f=>{
    CARDS=computeCards(f.data,{'new-child':{card_id:'A-child',card_revision:5,status:'running'}},f.workbench);render();
  },fixture);
  expect(await page.locator('#mind .leaf .ln').allTextContents()).toEqual(islandNames);
  await expect(page.locator('#mind .leaf[data-sid="new-child"]')).toHaveClass(/running/);
  await page.locator('#mind .leaf[data-sid="new-child"]').click();
  expect(await page.evaluate(()=>window.__MOCK_CALLS.filter(c=>c.cmd==='open_work_surface').at(-1).args.sid)).toBe('new-child');
});

test('工作集读失败不展示全量看板；移出后空工作集在三个层级都保持为空',async({page})=>{
  const fixture=worksetFixture();
  await page.addInitScript(({data,live,workbench})=>{
    window.__MOCK_CALLS=[];
    window.__MOCK_INVOKE=(cmd,args)=>{window.__MOCK_CALLS.push({cmd,args});return Promise.resolve(null)};
    window.__MOCK_LISTEN=()=>Promise.resolve(()=>{});
    window.__READ_FAIL=true;window.__WORKSET=workbench;
    const ok=body=>Promise.resolve({ok:true,status:200,json:async()=>body});
    window.fetch=(url,options)=>{
      const path=String(url);
      if(path.includes('/api/data'))return ok(data);
      if(path.includes('/api/live'))return ok({live});
      if(path.includes('/api/terminal-tabs')){
        if(options.body!=='{}')throw Error('preview must only read workbench');
        return window.__READ_FAIL?Promise.resolve({ok:false,status:503}):ok(window.__WORKSET);
      }
      throw Error('unexpected request '+path);
    };
    window.EventSource=class{addEventListener(){}close(){}};
  },fixture);
  await page.goto(ISLAND);
  await page.waitForFunction(()=>window.__island);
  await page.evaluate(async()=>{window.__island.setLevel(3);await loadWorkset()});
  await expect(page.locator('#mind .leaf')).toHaveCount(0);
  await expect(page.locator('#l3all')).toContainText('工作集同步失败');
  await page.evaluate(async()=>{window.__READ_FAIL=false;await loadWorkset()});
  await expect(page.locator('#mind .leaf')).toHaveCount(6);
  await page.evaluate(async()=>{window.__WORKSET={sids:[],tabs:[],active:''};await loadWorkset()});
  await expect(page.locator('#mind .leaf')).toHaveCount(0);
  await expect(page.locator('#spectrum .seg')).toHaveCount(0);
  await expect(page.locator('#l2list .row')).toHaveCount(0);
  await expect(page.locator('#mind')).toContainText('工作集为空');
});
