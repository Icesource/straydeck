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

const TRIAGE_DATA = {
  ...DATA,
  config: { triage_snapshot: {
    run_id: 'triage-test-1', state: 'current',
    global_summary: '先看一个完成结果，再处理一个真实阻塞。',
    active_card_id: 'c5a', focus_card_ids: ['c5a', 'c1', 'c3', 'c6', 'c7'],
    items: [
      { card_id: 'c5a', lane: 'now', rank: 0, rationale: '子卡结果阻塞当前交付' },
      { card_id: 'c1', lane: 'now', rank: 1, rationale: '需要你确认落地边界' },
      { card_id: 'c3', lane: 'keep', rank: 0, rationale: 'AI 正在运行，不需要打断' },
      { card_id: 'c6', lane: 'keep', rank: 1, rationale: '仍在聚焦台观察' },
      { card_id: 'c7', lane: 'later', rank: 0, rationale: '近期无期限与依赖' },
      { card_id: 'c2', lane: 'later', rank: 1, rationale: '本轮不处理' },
    ],
  } },
};

const WORK_MAP_DATA = {
  ...DATA,
  config: {},
  work_map_snapshot: {
    run_id: 'work-map-test-1', state: 'current', memory_revision: 2,
    active_card_id: 'c5a', focus_card_ids: ['c5a', 'c1', 'c3', 'c6', 'c7'],
    projects: [{ project_key: 'claude-stray', summary: '可靠、连贯的注意力驾驶舱',
      goals: [{ goal_id: 'goal-desktop', title: '稳定的原生工作入口',
        outcome: '工作面和灵动岛在真实 macOS 场景可用',
        assessment: '当前被真机验收阻塞',
        members: [
          { family_id: 'c5', role: '负责桌面入口与三表面语义一致' },
          { family_id: 'c1', role: '约束 Card 生命周期与状态隔离' },
        ] }],
      independent_family_ids: [] }],
    family_assessments: [{ family_id: 'c5', contribution: '桌面入口',
      diagnosis: { kind: 'blocked', text: '浏览器契约已绿；等待全屏 Space 真机验收。' } }],
    relations: [{ from_family_id: 'c5', to_family_id: 'c1', type: 'blocks',
      text: '真机窗口验收约束下一步展开行为。' }],
  },
};

async function mount(page, { data = DATA, live = LIVE } = {}) {
  await page.addInitScript(({ data, live }) => {
    window.__MOCK_CALLS = [];
    window.__MOCK_INVOKE = (cmd, args) => { window.__MOCK_CALLS.push({ cmd, args }); return Promise.resolve(null); };
    window.__MOCK_LISTEN = () => Promise.resolve(() => {});
    window.__ISLAND_MOCK = { data, live };
  }, { data, live });
  await page.goto(ISLAND);
  // L1 is the always-rendered contract. Waiting for an L3 leaf made an
  // all-idle fixture burn the full timeout because quiet bands are collapsed.
  await page.waitForFunction(() => document.querySelector('#spectrum')?.children.length > 0);
}

test('L3 Family Atlas:顶层只列7个家族,子卡嵌套且不覆盖父卡 own band', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => window.__island.setLevel(3));
  // 顶层 leaf(非 .sub)= 主卡;子卡不在顶层
  let topNames = await page.$$eval('#mind .leaf:not(.sub) .ln', els => els.map(e => e.textContent));
  expect(topNames).not.toContain('DD-044 桌面壳');
  expect(await page.$eval('#l3all', e => e.textContent)).toContain('7 个家族');
  expect(await page.locator('#mind .family-card').count()).toBe(7);
  // 子卡嵌套在家族卡内，但仍是可以直接进入的独立节点。
  topNames = await page.$$eval('#mind .leaf:not(.sub) .ln', els => els.map(e => e.textContent));
  expect(topNames).toContain('claude-stray 驾驶舱');
  const subNames = await page.$$eval('#mind .leaf.sub .ln', els => els.map(e => e.textContent));
  expect(subNames).toContain('DD-044 桌面壳');
  // 父卡保持 idle；子卡的 needs 只形成 ⑃1 家族徽章。
  const c5 = page.locator('#mind .leaf:not(.sub)', { hasText: 'claude-stray 驾驶舱' });
  await expect(c5).toHaveClass(/idle/);
  await expect(c5.locator('.lsub')).toHaveText('⑃1');
});

test('counts:只统计主卡 own band,等你2 在跑2 闲置3', async ({ page }) => {
  await mount(page);
  const sum = await page.$eval('#l3sum', e => e.textContent);
  expect(sum).toContain('等你 2');
  expect(sum).toContain('在跑 2');
  expect(sum).toContain('闲置 3');
  // L1 head shows ⚠2 + 在跑转圈 spinner + 2(不再是静态 ◐ 字形)
  const head = await page.$eval('#head', e => e.textContent);
  expect(head).toContain('⚠2');
  expect(await page.locator('#head .rspin').count()).toBe(1);
  expect(await page.$eval('#head .runc', e => e.textContent)).toContain('2');
});

test('岛把顶层卡 band 计数推给托盘(sync_tray),数字与看板一致', async ({ page }) => {
  await mount(page);
  const calls = await page.evaluate(() => window.__MOCK_CALLS.filter(c => c.cmd === 'sync_tray'));
  expect(calls.length).toBeGreaterThan(0);
  // 与 counts 用例一致:等你2 在跑2 闲置3。
  expect(calls[calls.length - 1].args).toEqual({ needs: 2, running: 2, idle: 3 });
});

test('L1 微型家族图:7张主卡有短名,下排用2个小点显示子卡状态', async ({ page }) => {
  await mount(page);
  expect(await page.locator('#spectrum .seg').count()).toBe(7);
  expect(await page.locator('#spectrum .radar-card').count()).toBe(7);
  expect(await page.locator('#spectrum .subdot').count()).toBe(2);
  expect(await page.locator('#spectrum .subdot.needs').count()).toBe(1);
  expect(await page.locator('#spectrum .subdot.idle').count()).toBe(1);
  const childTitles = await page.locator('#spectrum .subdot').evaluateAll(els => els.map(e => e.title));
  expect(childTitles).toEqual(expect.arrayContaining([
    expect.stringContaining('DD-044 桌面壳'),
    expect.stringContaining('DD-030 归档周视图'),
  ]));
  const mainTitles = await page.locator('#spectrum .radar-card').evaluateAll(els => els.map(e => e.title));
  expect(mainTitles.join('\n')).not.toContain('DD-044 桌面壳');
  await expect(page.locator('#spectrum .radar-name').first()).not.toBeEmpty();
  // 注意力一等公民:按分带分组,不按目录 → 3 个分带组(needs/running/idle)
  expect(await page.locator('#spectrum .ws-grp').count()).toBe(3);
});

test('DD-060: L1 当前 Card、L2 当前脉络切片，继续展开直接进入看板', async ({ page }) => {
  await mount(page, { data: WORK_MAP_DATA, live: LIVE });

  await expect(page.locator('#spectrum .triage-glance')).toContainText('DD-044');
  await expect(page.locator('#spectrum .triage-glance')).toContainText('等你 2');
  await expect(page.locator('#l2title')).toContainText('当前工作脉络');
  await expect(page.locator('#l2list .context-slice')).toContainText('claude-stray');
  await expect(page.locator('#l2list .context-slice')).toContainText('稳定的原生工作入口');
  await expect(page.locator('#l2list .context-slice')).toContainText('DD-044 桌面壳');
  await expect(page.locator('#l2list .ctx-role')).toContainText('负责桌面入口与三表面语义一致');
  await expect(page.locator('#l2list .ctx-thread')).toContainText('当前被真机验收阻塞');
  await expect(page.locator('#l2list .ctx-diagnosis')).toHaveCount(0);
  await expect(page.locator('#l2list .ctx-relation')).toContainText('约束下一步展开行为');
  await expect(page.locator('#l2list .focus-switch')).toHaveCount(0);
  await expect(page.locator('#l2more')).toContainText('查看完整工作脉络');

  await page.evaluate(() => window.__island.setLevel(2));
  await page.locator('#l2list .context-slice').click();
  const workSurface = await page.evaluate(() => window.__MOCK_CALLS.filter(c => c.cmd === 'open_work_surface'));
  expect(workSurface.find(c => c.args.sid === 's5a')).toBeTruthy();

  await page.evaluate(() => window.__island.setLevel(2));
  await page.locator('#l2more .l3link').click();
  const opened = await page.evaluate(() => window.__MOCK_CALLS.filter(c => c.cmd === 'open_dashboard'));
  expect(opened.length).toBe(1);
  expect(await page.evaluate(() => window.__island.getLevel())).toBe(1);
});

test('L1 主卡短名有可读基线,家族节点包住所有子卡状态点', async ({ page }) => {
  const children = Array.from({ length: 8 }, (_, i) => ({
    id: `child-${i}`, name: `子卡${i + 1}`, parent_id: 'root', sessions: [`child-sid-${i}`],
    attention_phase: ['running', 'done_unread', 'idle'][i % 3],
  }));
  await mount(page, { data: { mindmap: { workspaces: [{ name: 'width', initiatives: [
    { id: 'root', name: '多子卡主卡', sessions: ['root-sid'], attention_phase: 'idle' },
    ...children,
  ] }] } }, live: {} });

  const geometry = await page.locator('#spectrum .radar-card').evaluate(card => {
    const box = card.getBoundingClientRect();
    const dots = [...card.querySelectorAll('.subdot')].map(dot => dot.getBoundingClientRect());
    return { cardWidth: box.width, cardLeft: box.left, cardRight: box.right,
      firstDotLeft: dots[0].left, lastDotRight: dots[dots.length - 1].right };
  });
  expect(await page.locator('#spectrum .subdot').count()).toBe(8);
  expect(geometry.cardWidth).toBeGreaterThanOrEqual(46);
  expect(geometry.cardLeft).toBeLessThanOrEqual(geometry.firstDotLeft);
  expect(geometry.cardRight).toBeGreaterThanOrEqual(geometry.lastDotRight);
});

test('L1 无子卡主卡仍显示状态和可读短名', async ({ page }) => {
  await mount(page, { data: { mindmap: { workspaces: [{ name: 'compact', initiatives: [
    { id: 'solo', name: '单卡', sessions: ['solo-sid'], attention_phase: 'running' },
  ] }] } }, live: {} });

  const width = await page.locator('#spectrum .radar-card').evaluate(
    card => card.getBoundingClientRect().width,
  );
  expect(width).toBeGreaterThanOrEqual(46);
  await expect(page.locator('#spectrum .radar-name')).toHaveText('单卡');
});

test('主卡计数与看板对齐:隐藏父卡的子卡不升根,权威状态避免旧暂停卡变闲置', async ({ page }) => {
  const initiatives = [
    { id: 'idle-main', name: '唯一闲置主卡', sessions: ['idle-main-sid'], attention_phase: 'idle' },
    ...Array.from({ length: 5 }, (_, i) => ({
      id: `review-main-${i}`, name: `待查看主卡${i + 1}`,
      sessions: [`review-main-sid-${i}`], attention_phase: 'done_unread',
    })),
    // 父卡已退出当前投影；这些仍是子卡，不能变成岛上主卡。
    ...Array.from({ length: 3 }, (_, i) => ({
      id: `orphan-idle-${i}`, name: `历史闲置子卡${i + 1}`,
      parent_id: 'retired-parent', sessions: [`orphan-idle-sid-${i}`], attention_phase: 'idle',
    })),
    { id: 'orphan-review', name: '历史待查看子卡', parent_id: 'retired-parent',
      sessions: ['orphan-review-sid'], attention_phase: 'done_unread' },
    // 旧实现在无 live 行时把它们都兜底成 idle，造成 1 -> 6。
    { id: 'paused-1', name: '旧暂停卡1', status: 'paused', attention_phase: 'unknown',
      sessions: ['paused-sid-1'], last_activity_at: '2026-01-01T00:00:00Z' },
    { id: 'paused-2', name: '旧暂停卡2', status: 'paused', attention_phase: 'unknown',
      sessions: ['paused-sid-2'], last_activity_at: '2026-01-01T00:00:00Z' },
  ];
  await mount(page, { data: { mindmap: { workspaces: [{ name: 'alignment', initiatives }] } }, live: {} });

  expect(await page.locator('#spectrum .seg').count()).toBe(6);
  expect(await page.locator('#spectrum .seg.idle').count()).toBe(1);
  expect(await page.locator('#spectrum .seg.review').count()).toBe(5);
  await page.evaluate(() => window.__island.setLevel(3));
  await expect(page.locator('#mind .family-card[data-family-band="review"]')).toHaveCount(5);
  await expect(page.locator('#mind .family-card[data-family-band="idle"]')).toHaveCount(1);
  await expect(page.locator('#l3all')).toContainText('6 个家族');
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

test('L2 焦点透镜按活跃家族展示主卡自身与活跃子卡', async ({ page }) => {
  await mount(page);
  // force L2 by simulating the level event path: set data-level + render is hover-driven;
  // assert the L2 list content directly
  const rows = await page.$$eval('#l2list .row .nm', els => els.map(e => e.textContent));
  expect(await page.locator('#l2list .focus-family').count()).toBe(5);
  expect(rows).toContain('claude-stray 驾驶舱');
  expect(rows).toContain('DD-044 桌面壳');
  const parent = page.locator('#l2list .focus-root', { hasText: 'claude-stray 驾驶舱' });
  await expect(parent).toHaveClass(/idle/);
  await expect(parent.locator('.own-state')).toContainText('主卡自身 · 闲置');
  const more = await page.$eval('#l2more', e => e.textContent);
  expect(more).toContain('Family Atlas');
});

test('L3 以双列密度直接展示活跃与闲置子卡', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => window.__island.setLevel(3));
  const subNames = await page.$$eval('#mind .leaf.sub .ln', els => els.map(e => e.textContent));
  expect(subNames).toContain('DD-044 桌面壳');
  expect(subNames).toContain('DD-030 归档周视图');
  expect(await page.locator('#mind .island-atlas').evaluate(e => getComputedStyle(e).gridTemplateColumns)).not.toBe('none');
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

test('L3 完整家族图不按颜色分带割裂,闲置主卡仍可直接进入', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => window.__island.setLevel(3));
  const names = await page.$$eval('#mind .leaf:not(.sub) .ln', els => els.map(e => e.textContent));
  expect(names).toContain('新卡 · hsf-workspace');
  expect(names).toContain('健身计划完整协商与执行');
  expect(await page.locator('#mind .wsh').count()).toBe(0);
});

test('L1 → L2 → L3 是渐进披露而非直接跳到完整列表', async ({ page }) => {
  await mount(page);
  await page.mouse.move(319, 419);
  await page.mouse.move(8, 8);
  expect(await page.evaluate(() => window.__island.getLevel())).toBe(2);
  await page.evaluate(() => document.querySelector('#island').click());
  expect(await page.evaluate(() => window.__island.getLevel())).toBe(3);
});
