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

test('L3 主卡-子卡:顶层只列主卡(7),子卡嵌套且不覆盖父卡 own band', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => window.__island.setLevel(3));
  // 顶层 leaf(非 .sub)= 主卡;子卡不在顶层
  let topNames = await page.$$eval('#mind .leaf:not(.sub) .ln', els => els.map(e => e.textContent));
  expect(topNames).not.toContain('DD-044 桌面壳');
  // 顶层主卡共 7 张(闲置带默认收起,不都渲染成 leaf,所以看带头计数)
  expect(await page.$eval('#l3all', e => e.textContent)).toContain('7 张主卡');
  // 子卡现在嵌套渲染成 .sub leaf(L3 重定义的核心)
  await page.locator('#mind .wsh.bh-toggle[data-band="idle"]').click();
  topNames = await page.$$eval('#mind .leaf:not(.sub) .ln', els => els.map(e => e.textContent));
  expect(topNames).toContain('claude-stray 驾驶舱');
  const subNames = await page.$$eval('#mind .leaf.sub .ln', els => els.map(e => e.textContent));
  expect(subNames).toContain('DD-044 桌面壳');
  // 父卡保持 idle；子卡的 needs 只形成 ⑃1 家族徽章。
  const c5 = page.locator('#mind .leaf:not(.sub)', { hasText: 'claude-stray 驾驶舱' });
  await expect(c5).toHaveClass(/idle/);
  await expect(c5.locator('.lsub')).toHaveText('⑃1');
});

test('counts:只统计主卡 own band,待你处理2 处理中2 闲置3', async ({ page }) => {
  await mount(page);
  const sum = await page.$eval('#l3sum', e => e.textContent);
  expect(sum).toContain('待你处理 2');
  expect(sum).toContain('处理中 2');
  expect(sum).toContain('闲置 3');
  // L1 head shows a quiet waiting count + running spinner.
  const head = await page.$eval('#head', e => e.textContent);
  expect(head).toContain('●2');
  expect(await page.locator('#head .rspin').count()).toBe(1);
  expect(await page.$eval('#head .runc', e => e.textContent)).toContain('2');
});

test('岛把顶层卡 band 计数推给托盘(sync_tray),数字与看板一致', async ({ page }) => {
  await mount(page);
  const calls = await page.evaluate(() => window.__MOCK_CALLS.filter(c => c.cmd === 'sync_tray'));
  expect(calls.length).toBeGreaterThan(0);
  // 与 counts 用例一致:待你处理2 处理中2 闲置3。
  expect(calls[calls.length - 1].args).toEqual({ needs: 2, running: 2, idle: 3 });
});

test('L1 两排光谱:上排只有7张主卡,下排用2个小点显示子卡状态', async ({ page }) => {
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
  const mainTitles = await page.locator('#spectrum .seg').evaluateAll(els => els.map(e => e.title));
  expect(mainTitles.join('\n')).not.toContain('DD-044 桌面壳');
  // 注意力一等公民:按分带分组,不按目录 → 3 个分带组(needs/running/idle)
  expect(await page.locator('#spectrum .ws-grp').count()).toBe(3);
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
  await expect(page.locator('#mind .wsh', { hasText: '待查看' }).locator('.cnt')).toHaveText('5');
  await expect(page.locator('#mind .wsh[data-band="idle"] .cnt')).toHaveText('1');
  await expect(page.locator('#l3all')).toContainText('6 张主卡');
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
  await expect(page.locator('#l3all')).toHaveText('全部任务 · 18 张主卡');
  await expect(page.locator('#l3sum .s-parked')).toHaveText('挂起 1');
  const counts = await page.locator('#l3sum b').allTextContents();
  expect(counts.reduce((sum, text) => sum + Number(text.split(' ').pop()), 0)).toBe(18);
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

test('L2 active list shows only root needs+running (4), idle collapsed', async ({ page }) => {
  await mount(page);
  // force L2 by simulating the level event path: set data-level + render is hover-driven;
  // assert the L2 list content directly
  const rows = await page.$$eval('#l2list .row .nm', els => els.map(e => e.textContent));
  expect(rows.length).toBe(4); // 2 needs + 2 running
  const more = await page.$eval('#l2more', e => e.textContent);
  expect(more).toContain('闲置');
});

test('L3 闲置子卡默认收起,点「+N 张闲置子卡」展开', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => window.__island.setLevel(3));
  await page.locator('#mind .wsh.bh-toggle[data-band="idle"]').click();
  // 活跃子卡(needs)默认展开;闲置子卡默认不渲染
  let subNames = await page.$$eval('#mind .leaf.sub .ln', els => els.map(e => e.textContent));
  expect(subNames).toContain('DD-044 桌面壳');        // needs 子卡 → 默认展开
  expect(subNames).not.toContain('DD-030 归档周视图'); // idle 子卡 → 默认收起
  // 父卡下有个「+N 张闲置子卡」胶囊
  const more = page.locator('#mind .submore', { hasText: '闲置子卡' });
  await expect(more).toBeVisible();
  await more.click();
  // 展开后闲置子卡出现
  subNames = await page.$$eval('#mind .leaf.sub .ln', els => els.map(e => e.textContent));
  expect(subNames).toContain('DD-030 归档周视图');
});

test('L3 不把子卡 reason 伪装成父卡下一步', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => window.__island.setLevel(3));
  await page.locator('#mind .wsh.bh-toggle[data-band="idle"]').click();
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

test('L3 挂起/闲置分带默认收起,点带头展开', async ({ page }) => {
  await mount(page);
  await page.evaluate(() => window.__island.setLevel(3));
  // 闲置带的卡默认不渲染(c4 新卡 / c7 健身计划 都是 idle)
  let names = await page.$$eval('#mind .leaf:not(.sub) .ln', els => els.map(e => e.textContent));
  expect(names).not.toContain('新卡 · hsf-workspace');
  expect(names).not.toContain('健身计划完整协商与执行');
  // 有个可点的闲置带头(带 chevron)
  const idleHead = page.locator('#mind .wsh.bh-toggle[data-band="idle"]');
  await expect(idleHead).toBeVisible();
  await expect(idleHead.locator('.cnt')).toHaveText('3'); // idle 3 张
  await idleHead.click();
  // 展开后闲置卡出现
  names = await page.$$eval('#mind .leaf:not(.sub) .ln', els => els.map(e => e.textContent));
  expect(names).toContain('健身计划完整协商与执行');
  // 等你带常展开、不可折叠(无 bh-toggle)
  expect(await page.locator('#mind .wsh.bh-toggle[data-band="needs"]').count()).toBe(0);
});
