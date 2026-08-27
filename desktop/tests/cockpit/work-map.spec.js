const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

const now = new Date().toISOString();
const initiatives = [
  { id: 'family-ux', name: '统一 Card 导航', work_state: 'active', agent_activity: 'idle',
    activity_reason: '主卡自身闲置', progress: '三个表面正在验证', current_session_id: 'sid-ux', sessions: ['sid-ux'], last_activity_at: now },
  { id: 'child-board', parent_id: 'family-ux', name: '主看板工作脉络', work_state: 'active', agent_activity: 'running',
    activity_reason: '正在比较宽屏扫描密度', scan_line: '收口主行扫描文案', progress: '最新一轮宽屏回归已经排除了布局抖动，但主行仍塞入过长的证据摘要，需要收成一眼可读的当前结论。',
    current_session_id: 'sid-board', sessions: ['sid-board'], last_activity_at: now },
  { id: 'child-island', parent_id: 'family-ux', name: '灵动岛当前切片', work_state: 'active', agent_activity: 'needs_user',
    activity_reason: '等待确认 L2 密度', current_session_id: 'sid-island', sessions: ['sid-island'], last_activity_at: now },
  { id: 'family-life', name: 'DD-059 生命周期', work_state: 'active', agent_activity: 'done_unread',
    activity_reason: '边界回归已完成', current_session_id: 'sid-life', sessions: ['sid-life'], last_activity_at: now },
  { id: 'child-stop', parent_id: 'family-life', name: 'Stop 因果边界', work_state: 'active', agent_activity: 'needs_user',
    activity_reason: '缺失样本待确认', current_session_id: 'sid-stop', sessions: ['sid-stop'], last_activity_at: now },
  { id: 'family-reading', name: '阅读队列', work_state: 'active', agent_activity: 'needs_user',
    activity_reason: '选择三篇精读', current_session_id: 'sid-reading', sessions: ['sid-reading'], last_activity_at: now },
];
const shellInitiatives = [
  { id: 'family-shell', name: '稳定的原生工作入口', work_state: 'active', agent_activity: 'idle',
    activity_reason: '等待真机验证', current_session_id: 'sid-shell', sessions: ['sid-shell'], last_activity_at: now },
  { id: 'child-ime', parent_id: 'family-shell', name: '中文组合输入回归', work_state: 'active', agent_activity: 'running',
    activity_reason: '正在验证候选窗位置', current_session_id: 'sid-ime', sessions: ['sid-ime'], last_activity_at: now },
];

const snapshot = {
  run_id: 'work-map-browser-contract', state: 'current', memory_revision: 3,
  active_card_id: 'family-ux', focus_card_ids: ['family-ux', 'child-stop', 'family-reading'],
  ordering: {
    revision: 4, generated_at: now,
    project_keys: ['desktop-shell', 'claude-stray'],
    family_ids_by_project: {
      'claude-stray': ['family-life', 'family-ux', 'family-reading'],
      'desktop-shell': ['family-shell'],
    },
    child_ids_by_family: {
      'family-ux': ['child-island', 'child-board'],
      'family-life': ['child-stop'],
      'family-shell': ['child-ime'],
    },
  },
  projects: [{
    project_key: 'claude-stray', tier: 'main', display_name: 'Stray 注意力驾驶舱', summary: '统一、可靠的注意力驾驶舱',
    goals: [{ goal_id: 'goal-cockpit', title: '统一注意力驾驶舱',
      outcome: '沿同一脉络理解全局并进入当前 Card',
      assessment: '交互结构已经收束；生命周期边界正在验证三个表面不会漂移。',
      members: [
        { family_id: 'family-ux', role: '重构三个表面的共同信息架构' },
        { family_id: 'family-life', role: '守住 Card 身份与父子状态边界' },
      ] }],
    independent_family_ids: ['family-reading'],
  }, {
    project_key: 'desktop-shell', tier: 'side', display_name: '桌面原生入口', summary: '稳定、轻量的 macOS 工作入口',
    goals: [{ goal_id: 'goal-shell', title: '稳定的原生工作入口',
      outcome: '工作面与中文输入在真实 Space 中保持可用',
      assessment: '浏览器契约已绿，当前等待真机候选窗验收。',
      members: [{ family_id: 'family-shell', role: '负责原生输入与焦点验收' },
        { family_id: 'sealed::shell-acceptance', role: '保留已完成的浏览器验收证据' }] }],
    independent_family_ids: [],
  }],
  // Global assessments remain reasoning/audit data. An independent Card does
  // not get another visible AI explanation above its own triage summary.
  family_assessments: [{ family_id: 'family-ux', subject_label: 'Stray 导航', action_phrase: '验证三表面同构', phase: 'development', contribution: '统一交互',
    diagnosis: { kind: 'advancing', text: '正在真实前端验证三表面同构。' } },
  { family_id: 'family-reading', subject_label: '阅读队列', action_phrase: '挑选本周精读', phase: 'exploration', contribution: '建立每周精读输入节奏',
    diagnosis: { kind: 'waiting', text: '本周候选材料已经收齐，等待选择三篇。' } }],
  relations: [{ from_family_id: 'family-life', to_family_id: 'family-ux', type: 'validates', text: '生命周期边界验证子卡状态不会覆盖父卡。' }],
  portfolio_suggestions: [],
};

test.beforeEach(async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.addInitScript(({ initiatives, shellInitiatives, snapshot }) => {
    localStorage.setItem('cockpit-view-mig', '1');
    localStorage.removeItem('cockpit-workmap-view-mig');
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    const tabs = [
      { sid: 'sid-ux', kind: 'card', card_id: 'family-ux', name: '统一 Card 导航', parent_card_id: '', parent_sid: '', origin_sid: 'sid-ux' },
      { sid: 'sid-stop', kind: 'card', card_id: 'child-stop', name: 'Stop 因果边界', parent_card_id: 'family-life', parent_sid: 'sid-life', origin_sid: 'sid-stop' },
      { sid: 'sid-reading', kind: 'card', card_id: 'family-reading', name: '阅读队列', parent_card_id: '', parent_sid: '', origin_sid: 'sid-reading' },
      { sid: 'sid-ime', kind: 'card', card_id: 'child-ime', name: '中文组合输入回归', parent_card_id: 'family-shell', parent_sid: 'sid-shell', origin_sid: 'sid-ime' },
    ];
    window.__workMapRefreshes = 0;
    window.__workMapRefreshBodies = [];
    window.__tabIntents = [];
    window.__projectLayoutBodies = [];
    window.__worklineLayoutBodies = [];
    window.__worklineStaleOnce = false;
    let projectLayout = {}, projectLayoutRevision = 0;
    let worklineLayout = {}, worklineLayoutRevision = 0;
    window.__setWorklineLayout = value => {
      worklineLayout = value || {};
      worklineLayoutRevision++;
    };
    let tabSids = tabs.map(t => t.sid), activeTab = 'sid-ux';
    window.fetch = (url, options = {}) => {
      const value = String(url);
      if (value.includes('/api/data')) return ok({
        mindmap: { workspaces: [{ name: 'claude-stray', initiatives }, { name: 'desktop-shell', initiatives: shellInitiatives }] }, archived: [],
        config: { lang: 'zh', mock_scenario: true, main_workspaces: ['claude-stray'] },
        work_map_snapshot: { ...snapshot, ordering: { ...snapshot.ordering, revision: snapshot.ordering.revision + window.__workMapRefreshes } },
        work_map_status: {
          state: 'idle', activity_pending: true, cooldown_seconds: 300,
          next_refresh_at: new Date(Date.now() + 245000).toISOString(),
          next_refresh_in_seconds: 245,
        },
        project_layout: projectLayout,
        project_layout_revision: projectLayoutRevision,
        workline_layout: worklineLayout,
        workline_layout_revision: worklineLayoutRevision,
      });
      if (value.includes('/api/project-layout') && options.method === 'POST') {
        const body=JSON.parse(options.body||'{}');window.__projectLayoutBodies.push(body);projectLayoutRevision++;
        if(body.reset)projectLayout={};else projectLayout={tiers:{...(projectLayout.tiers||{}),[body.project_key]:body.tier},orders:{main:body.main_order,side:body.side_order}};
        return ok({ok:true,project_layout:projectLayout,revision:projectLayoutRevision});
      }
      if (value.includes('/api/workline-layout') && options.method === 'POST') {
        const body=JSON.parse(options.body||'{}');window.__worklineLayoutBodies.push(body);
        if(window.__worklineStaleOnce){window.__worklineStaleOnce=false;worklineLayoutRevision++;return Promise.resolve({ok:false,status:409,json:()=>Promise.resolve({error:'stale_revision',detail:`expected revision ${body.expected_revision}, current ${worklineLayoutRevision}`,workline_layout:worklineLayout,revision:worklineLayoutRevision})});}
        worklineLayoutRevision++;
        worklineLayout={version:1,projects:{'claude-stray':{groups:[{id:'goal-cockpit',title:'统一注意力驾驶舱',outcome:'',family_ids:['family-life','family-ux','family-reading']}],independent_family_ids:[]}}};
        return ok({ok:true,workline_layout:worklineLayout,revision:worklineLayoutRevision});
      }
      if (value.includes('/api/terminal-tabs')) {
        const body=options.body&&JSON.parse(options.body||'{}')||{};
        if(body.action){window.__tabIntents.push(body);if(body.action==='close'){tabSids=tabSids.filter(sid=>sid!==body.sid);if(activeTab===body.sid)activeTab=tabSids[0]||'';}else if(!tabSids.includes(body.sid))tabSids.push(body.sid);if(body.action==='activate')activeTab=body.sid;}
        return ok({ sids: tabSids.slice(), active: activeTab, tabs: tabs.filter(tab=>tabSids.includes(tab.sid)) });
      }
      if (value.includes('/api/live')) return ok({ live: {} });
      if (value.includes('/api/terminals')) return ok({ terminals: [] });
      if (value.includes('/api/refresh') && options.method === 'POST') { window.__workMapRefreshes++;window.__workMapRefreshBodies.push(JSON.parse(options.body||'{}')); return ok({ ok: true, scheduled: true }); }
      return ok({});
    };
    window.EventSource = class { addEventListener() {} close() {} };
  }, { initiatives, shellInitiatives, snapshot });
  await page.goto(COCKPIT);
  await page.waitForSelector('.mind');
});

test('Work Map enriches the native project view instead of replacing its grammar', async ({ page }) => {
  await expect(page.locator('#viewtog button[data-v="project"]')).toHaveText('工作脉络');
  await expect(page.locator('.wm-overview,.wm-project,.atlas-grid')).toHaveCount(0);
  await expect(page.locator('.mind-branches .mbranch')).toHaveCount(2);
  await expect(page.locator('.proj')).toHaveCount(2);
  await expect(page.locator('.proj:not(.collapsed)')).toHaveCount(1);
  await expect(page.locator('.proj:not(.collapsed)')).toHaveAttribute('data-ws', 'claude-stray');
  const project=page.locator('.proj[data-ws="claude-stray"]');
  await expect(project.locator('.proj-head .pkind')).toHaveText('项目');
  await expect(project.locator('.proj-head .pname')).toHaveText('Stray 注意力驾驶舱');
  await expect(project.locator('.proj-head .psummary')).toHaveText('统一、可靠的注意力驾驶舱');
  // A project is a section, not an aggregate Card: no attention icon, state
  // background or fake last-activity timer belongs in its header.
  await expect(project.locator('.proj-head > .sic,.proj-head > .ptimer')).toHaveCount(0);
  await expect(project.locator('.proj-head')).not.toHaveAttribute('data-urg');

  // This is the visible value of global AI: shared families are organized into
  // one named work line. Longer outcome, assessment and relation copy remains
  // available as context without occupying the default scan surface.
  const thread=project.locator('.work-thread[data-goal-id="goal-cockpit"]');
  await expect(thread.locator('.work-thread-title')).toHaveText('统一注意力驾驶舱');
  await expect(thread.locator('.work-thread-copy,.work-thread-assessment,.work-thread-relations')).toHaveCount(0);
  await expect(thread).toHaveAttribute('title', /沿同一脉络理解全局.*生命周期边界正在验证.*生命周期边界验证子卡状态不会覆盖父卡/);
  await expect(thread.locator('.row[data-id="family-ux"]')).toHaveCount(1);
  await expect(thread.locator('.row[data-id="family-life"]')).toHaveCount(1);
  const other=project.locator('.work-thread.work-other');
  await expect(other.locator('.work-thread-title')).toHaveText('独立工作');
  await expect(other.locator('.row[data-id="family-reading"]')).toHaveCount(1);
  await expect(project.getByText('建立每周精读输入节奏')).toHaveCount(0);
  // The project row is a scan surface: identity stays in the Card title, state
  // stays in the icon, and the same compact global judgment used by the map
  // answers what the family is doing. Full per-card evidence remains native.
  const familyRow=page.locator('.proj[data-ws="claude-stray"] .row[data-id="family-ux"]');
  await expect(familyRow.locator('.mid .rtext')).toHaveText('验证三表面同构');
  await expect(familyRow.locator('.mid .phase-note')).toHaveText('开发');
  await expect(familyRow.locator('.mid')).toHaveAttribute('title', /三个表面正在验证/);
  await expect(familyRow.locator('.mid')).not.toContainText('正在真实前端验证三表面同构');
  // A returned/needs-user lifecycle fact stays ambient in the project view:
  // it cannot replace the AI's useful scan phrase or paint the whole row.
  const readingRow=page.locator('.proj[data-ws="claude-stray"] .row[data-id="family-reading"]');
  await expect(readingRow.locator('.mid .rtext')).toHaveText('挑选本周精读');
  await expect(readingRow.locator('.mid .phase-note')).toHaveText('探索');
  await expect(readingRow.locator('.mid .state-note')).toHaveText('· 待续');
  await expect(readingRow.locator('.mid')).not.toContainText('待你决定下一步');
  const readingStyle=await readingRow.evaluate(el=>({background:getComputedStyle(el).backgroundColor,shadow:getComputedStyle(el).boxShadow}));
  expect(readingStyle.background).toBe('rgba(0, 0, 0, 0)');
  expect(readingStyle.shadow).toBe('none');
  expect(await readingRow.locator('.ndot .core').evaluate(el=>{
    const probe=document.createElement('i');probe.style.color='var(--done)';document.body.appendChild(probe);
    const matches=getComputedStyle(el).backgroundColor===getComputedStyle(probe).color;probe.remove();return matches;
  })).toBe(true);
  const resultRow=page.locator('.proj[data-ws="claude-stray"] .row[data-id="family-life"]');
  await expect(resultRow.locator('.mid .rtext')).toHaveText('边界回归已完成');
  await expect(resultRow.locator('.mid .state-note')).toHaveText('· 新结果');
  expect(await resultRow.evaluate(el=>getComputedStyle(el).boxShadow)).toBe('none');
  expect(await resultRow.locator('.rdot').evaluate(el=>{
    const probe=document.createElement('i');probe.style.color='var(--needs)';document.body.appendChild(probe);
    const matches=getComputedStyle(el,'::before').backgroundColor===getComputedStyle(probe).color;probe.remove();return matches;
  })).toBe(true);
  // The status lens changes only grouping/order. It reuses the exact same Card
  // content resolver instead of replacing scan copy with lifecycle wording.
  await page.locator('#viewtog button[data-v="attention"]').click();
  const attentionReading=page.locator('.band[data-band="needs_you"] .row[data-id="family-reading"]');
  await expect(attentionReading.locator('.mid .rtext')).toHaveText('挑选本周精读');
  await expect(attentionReading.locator('.mid .phase-note')).toHaveText('探索');
  await expect(attentionReading.locator('.mid .state-note')).toHaveText('· 待续');
  await expect(attentionReading.locator('.mid')).not.toContainText('待你决定下一步');
  await page.locator('#viewtog button[data-v="project"]').click();
  await expect(page.locator('.map-diagnosis')).toHaveCount(0);
  // A multi-member goal remains visible when only one live Card is left; the
  // sealed member is summarized as delivery context, not rendered as a Card.
  const shellProject=page.locator('.proj[data-ws="desktop-shell"]');
  await page.locator('.mnode[data-ws="desktop-shell"]').click();
  await expect(shellProject.locator('.work-thread')).toHaveCount(1);
  await expect(shellProject.locator('.work-thread-title')).toHaveText('稳定的原生工作入口');
  await expect(shellProject.locator('.work-thread-count')).toHaveText('1 会话 · 1 交付结果');
  await expect(shellProject.locator('.row[data-id="family-shell"]')).toHaveCount(1);
  await expect(page.locator('.mfamily-leaf[data-family-id="family-ux"] .mchild-dot')).toHaveCount(2);
  await expect(page.locator('.mfamily-leaf[data-family-id="family-ux"] .mleaf-subject')).toHaveText('Stray 导航');
  await expect(page.locator('.mfamily-leaf[data-family-id="family-ux"] .mleaf-action')).toHaveText('验证三表面同构');
  await expect(page.locator('.mfamily-leaf[data-family-id="family-ux"] .mleaf')).not.toContainText('统一 Card 导航');
  await expect(page.locator('.mnode[data-ws="claude-stray"] .mgoal')).toHaveText('统一注意力驾驶舱');
  // AI structure is visible at L1: the overview is a relationship map, not a
  // flat Card directory whose only useful information is hidden behind click.
  await expect(page.locator('.mbranch[data-ws="claude-stray"] .mline-head b')).toHaveText(['工作线', '其他']);
  await expect(page.locator('.mrelation-note,.mind-inspector,.mind-jump')).toHaveCount(0);
  // The map keeps one stable density. Exact Card identity and the longer
  // diagnosis remain available as a native tooltip without another panel.
  await expect(page.locator('.mbranch.focused')).toHaveCount(0);
  await expect(page.locator('.mleaf-context')).toHaveCount(0);
  await expect(page.locator('.mind-lens,[data-lens-kind]')).toHaveCount(0);
  await expect(page.locator('.mfamily-leaf[data-family-id="family-reading"] .mleaf'))
    .toHaveAttribute('title', /阅读队列.*挑选本周精读.*等待选择三篇/);
  await expect(page.locator('.mbranch[data-ws="claude-stray"] .mline-head').first())
    .toHaveAttribute('title', /子卡状态不会覆盖父卡/);
  await expect(page.locator('.mbranch.focused')).toHaveCount(0);
  await expect(shellProject).not.toHaveClass(/collapsed/);
  await expect(page.locator('.mbranch.focused')).toHaveCount(0);
  // The mindmap remains the compact project/family overview.
  await expect(page.locator('.mnode[data-ws="desktop-shell"] .mgoal')).toHaveText('稳定的原生工作入口');
  await expect(page.locator('.mnode .sic')).toHaveCount(0);
  await expect(page.getByText(/重要度|now|later/)).toHaveCount(0);

  // The shared work-line explanation is the parent context. Families sit one
  // visual step deeper instead of making the explanation look like a child.
  const indentation=await thread.evaluate(el=>{
    const head=el.querySelector('.work-thread-head').getBoundingClientRect();
    const cards=el.querySelector('.work-thread-cards').getBoundingClientRect();
    const row=el.querySelector('.work-thread-cards .row').getBoundingClientRect();
    return {head:Math.round(head.left),cards:Math.round(cards.left),row:Math.round(row.left)};
  });
  expect(indentation.cards).toBeGreaterThan(indentation.head+20);
  expect(indentation.row).toBeGreaterThan(indentation.head+20);
  const familyLefts=await project.locator('.work-thread-cards > .family-board-item > .row,.work-direct-cards > .family-board-item > .row').evaluateAll(rows=>rows.map(row=>Math.round(row.getBoundingClientRect().left)));
  expect(new Set(familyLefts).size).toBe(1);

  // Parent own activity stays idle even though a child is running.
  expect(await page.evaluate(() => ({ root: findRowForSid('sid-ux').band, child: findRowForSid('sid-board').band })))
    .toEqual({ root: 'idle', child: 'running' });
});

test('AI tiers yield to cross-zone drag and empty zones remain resettable', async ({ page }) => {
  const main=page.locator('.zone[data-tier="main"]');
  const side=page.locator('.zone[data-tier="side"]');
  await expect(main.locator('.proj')).toHaveAttribute('data-ws','claude-stray');
  await expect(side.locator('.proj')).toHaveAttribute('data-ws','desktop-shell');

  await side.locator('.proj').dragTo(main);
  await expect.poll(()=>page.evaluate(()=>window.__projectLayoutBodies.length)).toBe(1);
  await expect(side.locator('.proj')).toHaveCount(0);
  await expect(side).toBeVisible();
  await expect(page.getByRole('button',{name:'恢复 AI 判断'}).first()).toBeVisible();

  await page.getByRole('button',{name:'恢复 AI 判断'}).first().click();
  await expect.poll(()=>page.evaluate(()=>window.__projectLayoutBodies.at(-1).reset)).toBe(true);
  await expect(side.locator('.proj')).toHaveAttribute('data-ws','desktop-shell');
});

test('a card can be dragged from its body onto any grouped card', async ({ page }) => {
  const project=page.locator('.proj[data-ws="claude-stray"]');
  const source=project.locator('.family-board-item[data-family-id="family-reading"]');
  const target=project.locator('.family-board-item[data-family-id="family-ux"] .row');
  await expect(source).toHaveAttribute('draggable','true');
  await source.dragTo(target);
  await expect.poll(()=>page.evaluate(()=>window.__worklineLayoutBodies.length)).toBe(1);
  const command=await page.evaluate(()=>window.__worklineLayoutBodies[0]);
  expect(command).toMatchObject({
    action:'move_family', project_key:'claude-stray',
    family_id:'family-reading', target_family_id:'family-ux',
  });
  await expect(project.locator('.work-thread[data-goal-id="goal-cockpit"] .family-board-item')).toHaveCount(3);
  await expect(project.locator('.work-other')).toHaveCount(0);
});

test('card-on-card forms a new pair across two existing work lines', async ({ page }) => {
  await page.evaluate(async()=>{
    window.__setWorklineLayout({version:1,projects:{'claude-stray':{
      groups:[
        {id:'goal-life',title:'生命周期',outcome:'',family_ids:['family-life']},
        {id:'goal-ux',title:'导航体验',outcome:'',family_ids:['family-ux']},
      ],
      independent_family_ids:['family-reading'],
    }}});
    await loadData();
  });
  const project=page.locator('.proj[data-ws="claude-stray"]');
  await project.locator('.family-board-item[data-family-id="family-life"]')
    .dragTo(project.locator('.family-board-item[data-family-id="family-ux"] .row'));
  await expect.poll(()=>page.evaluate(()=>window.__worklineLayoutBodies.length)).toBe(1);
  expect(await page.evaluate(()=>window.__worklineLayoutBodies[0])).toMatchObject({
    action:'move_family', project_key:'claude-stray',
    family_id:'family-life', target_family_id:'family-ux',
  });
});

test('card-on-card still forms a new pair inside the same work line', async ({ page }) => {
  await page.evaluate(async()=>{
    window.__setWorklineLayout({version:1,projects:{'claude-stray':{
      groups:[{id:'goal-cockpit',title:'统一注意力驾驶舱',outcome:'',family_ids:['family-life','family-ux','family-reading']}],
      independent_family_ids:[],
    }}});
    await loadData();
  });
  const project=page.locator('.proj[data-ws="claude-stray"]');
  await project.locator('.family-board-item[data-family-id="family-reading"]')
    .dragTo(project.locator('.family-board-item[data-family-id="family-ux"] .row'));
  await expect.poll(()=>page.evaluate(()=>window.__worklineLayoutBodies.length)).toBe(1);
  expect(await page.evaluate(()=>window.__worklineLayoutBodies[0])).toMatchObject({
    action:'move_family', project_key:'claude-stray',
    family_id:'family-reading', target_family_id:'family-ux',
  });
  expect(await page.evaluate(()=>window.__worklineLayoutBodies[0])).not.toHaveProperty('position');
});

test('card center and card gap expose distinct grouping and reorder feedback', async ({ page }) => {
  await page.evaluate(async()=>{
    window.__setWorklineLayout({version:1,projects:{'claude-stray':{
      groups:[{id:'goal-cockpit',title:'统一注意力驾驶舱',outcome:'',family_ids:['family-life','family-ux','family-reading']}],
      independent_family_ids:[],
    }}});
    await loadData();
  });
  const project=page.locator('.proj[data-ws="claude-stray"]');
  const source=project.locator('.family-board-item[data-family-id="family-reading"]');
  const gap=project.locator('.family-drop-line[data-group-id="goal-cockpit"][data-index="1"]');
  const nextRow=project.locator('.family-board-item[data-family-id="family-ux"] > .row');
  const beforeTop=await nextRow.evaluate(el=>el.getBoundingClientRect().top);
  const transfer=await page.evaluateHandle(()=>new DataTransfer());
  await source.dispatchEvent('dragstart',{dataTransfer:transfer});
  await gap.dispatchEvent('dragover',{dataTransfer:transfer});
  await expect(gap).toHaveClass(/family-gap-target/);
  await expect.poll(()=>gap.evaluate(el=>parseFloat(getComputedStyle(el).height))).toBeGreaterThanOrEqual(32);
  await expect.poll(()=>nextRow.evaluate(el=>el.getBoundingClientRect().top)).toBeGreaterThan(beforeTop+12);
  expect(await gap.evaluate(el=>getComputedStyle(el,'::before').content)).toContain('调整顺序');
  await source.dispatchEvent('dragend',{dataTransfer:transfer});

  const transfer2=await page.evaluateHandle(()=>new DataTransfer());
  const target=project.locator('.family-board-item[data-family-id="family-life"]');
  const rowAfterTarget=project.locator('.family-board-item[data-family-id="family-ux"] > .row');
  const beforePairTop=await rowAfterTarget.evaluate(el=>el.getBoundingClientRect().top);
  await source.dispatchEvent('dragstart',{dataTransfer:transfer2});
  await target.locator(':scope > .row').dispatchEvent('dragover',{dataTransfer:transfer2});
  await expect(target).toHaveClass(/card-drop-target/);
  await expect.poll(()=>target.evaluate(el=>parseFloat(getComputedStyle(el).paddingBottom))).toBeGreaterThanOrEqual(40);
  await expect.poll(()=>rowAfterTarget.evaluate(el=>el.getBoundingClientRect().top)).toBeGreaterThan(beforePairTop+30);
  await expect(target.locator('xpath=ancestor::section[contains(@class,"work-thread")]')).not.toHaveClass(/workline-drop-target/);
  expect(await target.locator(':scope > .row').evaluate(el=>getComputedStyle(el,'::after').content)).toContain('松开：两张卡单独组成新工作线');
  await source.dispatchEvent('dragend',{dataTransfer:transfer2});
});

test('an exact two-card work line is not redundantly recreated', async ({ page }) => {
  await page.evaluate(async()=>{
    window.__setWorklineLayout({version:1,projects:{'claude-stray':{
      groups:[{id:'goal-pair',title:'稳定工作线',outcome:'',family_ids:['family-life','family-ux']}],
      independent_family_ids:['family-reading'],
    }}});
    await loadData();
  });
  const project=page.locator('.proj[data-ws="claude-stray"]');
  const source=project.locator('.family-board-item[data-family-id="family-life"]');
  const target=project.locator('.family-board-item[data-family-id="family-ux"]');
  await expect(source).toHaveAttribute('data-group-size','2');
  const transfer=await page.evaluateHandle(()=>new DataTransfer());
  await source.dispatchEvent('dragstart',{dataTransfer:transfer});
  await target.locator(':scope > .row').dispatchEvent('dragover',{dataTransfer:transfer});
  await expect(target).not.toHaveClass(/card-drop-target/);
  await target.locator(':scope > .row').dispatchEvent('drop',{dataTransfer:transfer});
  expect(await page.evaluate(()=>window.__worklineLayoutBodies)).toEqual([]);
});

test('dropping on a work-line header remains the join-existing-group gesture', async ({ page }) => {
  await page.evaluate(async()=>{
    window.__setWorklineLayout({version:1,projects:{'claude-stray':{
      groups:[{id:'goal-cockpit',title:'统一注意力驾驶舱',outcome:'',family_ids:['family-life','family-ux']}],
      independent_family_ids:['family-reading'],
    }}});
    await loadData();
  });
  const project=page.locator('.proj[data-ws="claude-stray"]');
  await project.locator('.family-board-item[data-family-id="family-reading"]')
    .dragTo(project.locator('.work-thread[data-goal-id="goal-cockpit"] .work-thread-head'));
  await expect.poll(()=>page.evaluate(()=>window.__worklineLayoutBodies.length)).toBe(1);
  expect(await page.evaluate(()=>window.__worklineLayoutBodies[0])).toMatchObject({
    action:'move_family', project_key:'claude-stray',
    family_id:'family-reading', target_group_id:'goal-cockpit',
  });
});

test('one stale work-line revision rebases and retries without alarming the user', async ({ page }) => {
  await page.evaluate(async()=>{
    window.__setWorklineLayout({version:1,projects:{'claude-stray':{
      groups:[{id:'goal-cockpit',title:'统一注意力驾驶舱',outcome:'',family_ids:['family-life','family-ux']}],
      independent_family_ids:['family-reading'],
    }}});
    window.__worklineStaleOnce=true;
    await loadData();
  });
  const project=page.locator('.proj[data-ws="claude-stray"]');
  await project.locator('.family-board-item[data-family-id="family-reading"]')
    .dragTo(project.locator('.work-thread[data-goal-id="goal-cockpit"] .work-thread-head'));
  await expect.poll(()=>page.evaluate(()=>window.__worklineLayoutBodies.length)).toBe(2);
  const bodies=await page.evaluate(()=>window.__worklineLayoutBodies);
  expect(bodies[1].expected_revision).toBe(bodies[0].expected_revision+1);
  expect(bodies[1].event_id).toBe(bodies[0].event_id);
  await expect(page.locator('#toast')).not.toContainText('工作线保存失败');
});

test('cards can be reordered inside one work line with a readable insertion target', async ({ page }) => {
  await page.evaluate(async()=>{
    window.__setWorklineLayout({version:1,projects:{'claude-stray':{
      groups:[{id:'goal-cockpit',title:'统一注意力驾驶舱',outcome:'',family_ids:['family-life','family-ux','family-reading']}],
      independent_family_ids:[],
    }}});
    await loadData();
  });
  const project=page.locator('.proj[data-ws="claude-stray"]');
  const source=project.locator('.family-board-item[data-family-id="family-life"]');
  const target=project.locator('.family-drop-line[data-group-id="goal-cockpit"][data-index="3"]');
  await source.dragTo(target);
  await expect.poll(()=>page.evaluate(()=>window.__worklineLayoutBodies.length)).toBe(1);
  expect(await page.evaluate(()=>window.__worklineLayoutBodies[0])).toMatchObject({
    action:'move_family', project_key:'claude-stray',
    family_id:'family-life', target_group_id:'goal-cockpit', index:3,
  });
  const gutter=project.locator('.family-drop-line').first();
  expect(await gutter.evaluate(el=>parseFloat(getComputedStyle(el).height))).toBeGreaterThanOrEqual(16);
});

test('the whole work-line header can reorder work lines', async ({ page }) => {
  await page.evaluate(async()=>{
    window.__setWorklineLayout({version:1,projects:{'claude-stray':{
      groups:[
        {id:'goal-one',title:'生命周期边界',outcome:'',family_ids:['family-life','family-ux']},
        {id:'goal-two',title:'知识输入',outcome:'',family_ids:['family-reading']},
      ],
      independent_family_ids:[],
    }}});
    await loadData();
  });
  const project=page.locator('.proj[data-ws="claude-stray"]');
  const source=project.locator('.work-thread[data-goal-id="goal-one"]');
  const target=project.locator('.workline-drop-line[data-index="2"]');
  await expect(source).not.toHaveAttribute('draggable','true');
  await expect(source.locator(':scope > .work-thread-head')).toHaveAttribute('draggable','true');
  await source.locator(':scope > .work-thread-head').dragTo(target);
  await expect.poll(()=>page.evaluate(()=>window.__worklineLayoutBodies.length)).toBe(1);
  expect(await page.evaluate(()=>window.__worklineLayoutBodies[0])).toMatchObject({
    action:'reorder_group', project_key:'claude-stray',
    group_id:'goal-one', index:2, after_group_id:'goal-two',
  });
});

test('work-line gaps expand and anchor ordering to visible neighbour ids', async ({ page }) => {
  await page.evaluate(async()=>{
    window.__setWorklineLayout({version:1,projects:{'claude-stray':{
      groups:[
        {id:'hidden-memory',title:'历史工作线',outcome:'',family_ids:[]},
        {id:'goal-one',title:'生命周期边界',outcome:'',family_ids:['family-life','family-ux']},
        {id:'goal-two',title:'知识输入',outcome:'',family_ids:['family-reading']},
      ],
      independent_family_ids:[],
    }}});
    await loadData();
  });
  const project=page.locator('.proj[data-ws="claude-stray"]');
  const source=project.locator('.work-thread[data-goal-id="goal-two"] > .work-thread-head');
  const target=project.locator('.workline-drop-line[data-index="0"]');
  const first=project.locator('.work-thread[data-goal-id="goal-one"]');
  const beforeTop=await first.evaluate(el=>el.getBoundingClientRect().top);
  const transfer=await page.evaluateHandle(()=>new DataTransfer());
  await source.dispatchEvent('dragstart',{dataTransfer:transfer});
  await target.dispatchEvent('dragover',{dataTransfer:transfer});
  await expect(target).toHaveClass(/workline-gap-target/);
  await expect.poll(()=>target.evaluate(el=>parseFloat(getComputedStyle(el).height))).toBeGreaterThanOrEqual(38);
  await expect.poll(()=>first.evaluate(el=>el.getBoundingClientRect().top)).toBeGreaterThan(beforeTop+18);
  expect(await target.evaluate(el=>getComputedStyle(el,'::before').content)).toContain('调整工作线顺序');
  await target.dispatchEvent('drop',{dataTransfer:transfer});
  await expect.poll(()=>page.evaluate(()=>window.__worklineLayoutBodies.length)).toBe(1);
  expect(await page.evaluate(()=>window.__worklineLayoutBodies[0])).toMatchObject({
    action:'reorder_group', project_key:'claude-stray', group_id:'goal-two',
    before_group_id:'goal-one', index:0,
  });
});

test('a newly formed work line appears immediately while its name resolves', async ({ page }) => {
  await page.evaluate(async()=>{
    window.__setWorklineLayout({version:1,projects:{'claude-stray':{
      groups:[{id:'goal-new',title:'新工作线',naming_state:'pending',outcome:'',family_ids:['family-life','family-ux']}],
      independent_family_ids:['family-reading'],
    }}});
    await loadData();
  });
  const group=page.locator('.work-thread[data-goal-id="goal-new"]');
  await expect(group.locator('.work-thread-title')).toHaveText('新工作线');
  await expect(group.locator('.work-thread-name-state')).toHaveText('AI 命名中');

  await page.evaluate(async()=>{
    window.__setWorklineLayout({version:1,projects:{'claude-stray':{
      groups:[{id:'goal-new',title:'Stray 生命周期与导航',outcome:'',family_ids:['family-life','family-ux']}],
      independent_family_ids:['family-reading'],
    }}});
    await loadData();
  });
  await expect(group.locator('.work-thread-title')).toHaveText('Stray 生命周期与导航');
  await expect(group.locator('.work-thread-name-state')).toHaveCount(0);
});

test('scan copy stays readable and preserves full evidence behind progressive disclosure', async ({ page }) => {
  const root=page.locator('.proj[data-ws="claude-stray"] .row[data-id="family-ux"]');
  await expect(root.locator('.mid .rtext')).toHaveText('验证三表面同构');
  await expect(root.locator('.mid .phase-note')).toHaveText('开发');
  await expect(root.locator('.mid .state-note.child-running')).toHaveText('· 1 个子卡处理中');

  const child=page.locator('.proj[data-ws="claude-stray"] .subrow[data-card-id="child-board"]');
  const childScan=await child.locator('.sr-prog').innerText();
  expect(childScan).toBe('收口主行扫描文案');
  await expect(child).toHaveAttribute('title', /主行仍塞入过长的证据摘要/);
  await child.locator('.sr-exp').click();
  await expect(child.locator('xpath=..').locator('.subdetail')).toContainText('需要收成一眼可读的当前结论');

  const readability=await page.evaluate(()=>{
    const rgb=value=>(value.match(/[\d.]+/g)||[]).slice(0,3).map(Number);
    const lum=value=>{const [r,g,b]=rgb(value).map(v=>v/255).map(v=>v<=.03928?v/12.92:Math.pow((v+.055)/1.055,2.4));return .2126*r+.7152*g+.0722*b;};
    const ratio=(a,b)=>{const [x,y]=[lum(a),lum(b)].sort((m,n)=>n-m);return (x+.05)/(y+.05);};
    const bg=getComputedStyle(document.body).backgroundColor;
    return ['.psummary','.work-thread-title','.mnode .mgoal','.subrow .sr-prog'].map(selector=>{
      const el=document.querySelector(selector),style=getComputedStyle(el);
      return {selector,contrast:ratio(style.color,bg),fontSize:parseFloat(style.fontSize)};
    });
  });
  for(const item of readability){
    expect(item.contrast,`${item.selector} contrast`).toBeGreaterThanOrEqual(4.5);
    expect(item.fontSize,`${item.selector} font size`).toBeGreaterThanOrEqual(9.5);
  }

  // Attention changes the grouping, not the Card content. The shared scan
  // phrase remains primary while exact child activity survives as a weak note.
  await page.locator('#viewtog button[data-v="attention"]').click();
  const attentionRoot=page.locator('.row[data-id="family-ux"] .mid');
  await expect(attentionRoot.locator('.rtext')).toHaveText('验证三表面同构');
  await expect(attentionRoot.locator('.phase-note')).toHaveText('开发');
  await expect(attentionRoot.locator('.state-note.child-running')).toHaveText('· 1 个子卡处理中');
});

test('one stable AI order drives projects, families, children and the mindmap', async ({ page }) => {
  const projectOrder=await page.locator('.proj').evaluateAll(nodes=>nodes.map(node=>node.dataset.ws));
  const mindProjectOrder=await page.locator('.mbranch .mname').allTextContents();
  expect(projectOrder).toEqual(['claude-stray', 'desktop-shell']);
  expect(mindProjectOrder).toEqual(['Stray 注意力驾驶舱', '桌面原生入口']);
  await expect(page.locator('.tier-head')).toHaveText(['主线', '支线 · 个人 / 兴趣']);
  await expect(page.locator('.zone[data-tier="main"] .proj')).toHaveAttribute('data-ws', 'claude-stray');
  await expect(page.locator('.zone[data-tier="side"] .proj')).toHaveAttribute('data-ws', 'desktop-shell');

  const project=page.locator('.proj[data-ws="claude-stray"]');
  const boardFamilies=await project.locator('.row[data-id] .name .t').allTextContents();
  const boardFamilyIds=await project.locator('.row[data-id]').evaluateAll(nodes=>nodes.map(node=>node.dataset.id));
  const mindFamilyIds=await page.locator('.mbranch[data-ws="claude-stray"] .mfamily-leaf').evaluateAll(nodes=>nodes.map(node=>node.dataset.familyId));
  expect(boardFamilies).toEqual(['DD-059 生命周期', '统一 Card 导航', '阅读队列']);
  // The same stable Card ids drive both surfaces even though the board keeps
  // precise Card names while the map uses globally-disambiguated work phrases.
  expect(mindFamilyIds).toEqual(boardFamilyIds);

  const childOrder=await project.locator('.row[data-id="family-ux"] ~ .subcards .subrow').evaluateAll(nodes=>nodes.map(node=>node.dataset.cardId));
  const mindChildOrder=await page.locator('.mfamily-leaf[data-family-id="family-ux"] .mchild-dot').evaluateAll(nodes=>nodes.map(node=>node.dataset.cardId));
  expect(childOrder).toEqual(['child-island', 'child-board']);
  expect(mindChildOrder).toEqual(childOrder);

  const omittedAreStable=await page.evaluate(()=>orderedCards([
    {id:'ranked',band:'idle'}, {id:'new-running',band:'running'}, {id:'new-needs',band:'needs_you'},
  ],['ranked'],item=>item.id,(a,b)=>RANK[a.band]-RANK[b.band]).map(item=>item.id));
  expect(omittedAreStable).toEqual(['ranked','new-running','new-needs']);

  // Main/side classification and explicit user order remain user-owned. The
  // status plate exposes the low-frequency automatic run and one explicit
  // manual override without making manual confirmation part of the pipeline.
  await page.evaluate(()=>{localStorage.setItem('cockpit-order-main',JSON.stringify(['claude-stray']));localStorage.setItem('cockpit-order-side',JSON.stringify(['desktop-shell']));renderProject();});
  await expect(page.locator('.proj').first()).toHaveAttribute('data-ws','claude-stray');
  await expect(page.locator('.mind-sort')).toHaveCount(0);
  await expect(page.locator('.workmap-control')).toHaveClass(/pending/);
  await expect(page.locator('.workmap-control .wm-copy')).toHaveText(/全局 AI · 4:0\d 后梳理/);
  await expect(page.locator('.workmap-control')).toHaveAttribute('title', /冷却结束后自动梳理/);
  await expect(page.locator('.mind-rev')).toHaveText('r4');
  expect(await page.evaluate(()=>[localStorage.getItem('cockpit-order-main'),localStorage.getItem('cockpit-order-side')])).toEqual([
    JSON.stringify(['claude-stray']), JSON.stringify(['desktop-shell']),
  ]);
  await page.locator('.workmap-control .wm-refresh').click();
  expect(await page.evaluate(()=>window.__workMapRefreshBodies)).toEqual([{scope:'work_map'}]);
  expect(await page.evaluate(()=>window.__workMapRefreshes)).toBe(1);
});

test('a topology-stale map is waiting for convergence, not shown as an AI failure', async ({ page }) => {
  await page.evaluate(() => {
    WORKMAP_STATUS = {
      state: 'stale', activity_pending: false,
      error: 'Card topology changed while AI was organizing; previous snapshot retained',
    };
    refreshUI(true);
  });
  const control=page.locator('.workmap-control');
  await expect(control).toHaveClass(/pending/);
  await expect(control).not.toHaveClass(/error/);
  await expect(control.locator('.wm-copy')).toHaveText('全局 AI · 等待更新');
  await expect(control.locator('.wm-refresh')).toHaveText('立即梳理');
});

test('one project can request a complete AI regroup without clearing first', async ({ page }) => {
  const project=page.locator('.proj[data-ws="claude-stray"]');
  await project.evaluate(el=>el.classList.remove('collapsed'));
  const button=project.locator('.project-regroup');
  await expect(button).toHaveText('重新分组');
  await button.click();
  await expect(page.locator('#cfDlg h3')).toHaveText('完整重新分组「Stray 注意力驾驶舱」？');
  await expect(page.locator('#cfDlg .nssub')).toContainText('现有分组会保留到新结果成功完成');
  await page.locator('#cfYes').click();
  await expect.poll(()=>page.evaluate(()=>window.__workMapRefreshBodies.length)).toBe(1);
  expect(await page.evaluate(()=>window.__workMapRefreshBodies[0])).toEqual({
    scope:'work_map',regroup_project_key:'claude-stray',
  });
  await expect(project.locator('.work-thread[data-goal-id="goal-cockpit"]')).toBeVisible();
  await expect(project.locator('.project-regroup')).toHaveText('AI 分组中');
});

test('a collapsed project still exposes child state and opens that child in one click', async ({ page }) => {
  const project = page.locator('.proj[data-ws="desktop-shell"]');
  await expect(project).toHaveClass(/collapsed/);
  await expect(project.locator('.project-regroup')).toBeVisible();
  const child = project.locator('.pstrip .mchild-dot[data-card-id="child-ime"]');
  await expect(child).toBeVisible();
  await expect(child).toHaveAttribute('title', /处理中|working/);
  await child.click();
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'sid-ime');
});

test('work surface has one visible navigator and reaches another family child in one click', async ({ page }) => {
  await page.evaluate(async () => {
    await serverTerminalTabs();
    WORKBENCH.dispatch({ type: 'TABS_REPLACE', sids: ['sid-ux', 'sid-stop', 'sid-reading'], active: 'sid-ux' });
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    const modal = getTermModal(); _revealTerm(modal); setActiveTerm('sid-ux');
  });
  await expect(page.locator('.termtabs')).toBeHidden();
  await expect(page.locator('.ttab')).toHaveCount(3); // durable stream remains intact
  await expect(page.locator('.surface-card-title')).toBeVisible();
  await expect(page.locator('.termside .ws-kicker')).toHaveText('CURRENT WORKSET');
  await expect(page.locator('.termside .family-nav-group')).toHaveCount(3);
  await expect(page.locator('.termside .ws-nav-meta')).toContainText('3 / 5 个工作项');
  await expect(page.locator('.termside')).not.toContainText('工作中');
  await expect(page.locator('.termside .delivery-nav')).toHaveCount(0);
  await expect(page.locator('.termside .ts-workset-remove')).toHaveCount(3);
  await expect(page.locator('.termside .family-nav-children .ts-workset-remove')).toHaveCount(0);
  await expect(page.locator('.family-nav-group[data-family-id="family-life"] .family-nav-root')).toContainText('DD-059 生命周期');
  const target = page.locator('.family-nav-group[data-family-id="family-life"] .tside-item', { hasText: 'Stop 因果边界' });
  await expect(target).toBeVisible();
  await target.click({ force: true });
  await expect(page.locator('#termModal')).toHaveAttribute('data-sid', 'sid-stop');
  expect(await page.evaluate(() => findRowForSid('sid-life').band)).toBe('done_unread');

  const readability=await page.locator('.termside').evaluate(side=>{
    const value=selector=>parseFloat(getComputedStyle(side.querySelector(selector)).fontSize);
    return {title:value('.ws-nav-title'),guide:value('.ws-nav-guide'),family:value('.fn-name'),child:value('.ts-name')};
  });
  expect(readability).toEqual({title:17,guide:11.5,family:13,child:12.5});

  // Removing the family's only focused Card removes that family from this
  // finite Workbench, but it must not delete the Card or its children.
  const removeRoot=page.locator('.family-nav-group[data-family-id="family-ux"] .family-nav-root .ts-workset-remove');
  await expect(removeRoot).toHaveText('移出');
  await removeRoot.click();
  await expect(page.locator('.family-nav-group[data-family-id="family-ux"]')).toHaveCount(0);
  expect(await page.evaluate(()=>window.__tabIntents.filter(x=>x.action==='close').map(x=>x.sid))).toEqual(['sid-ux']);
  expect(await page.evaluate(()=>WORKBENCH.tabs().sids)).not.toContain('sid-ux');
  expect(await page.evaluate(()=>({root:findRowForSid('sid-ux').id,children:findRowForSid('sid-ux').children.map(row=>row.id)}))).toEqual({root:'family-ux',children:['child-island','child-board']});
});

test('native board width and one-column rhythm remain stable across window sizes', async ({ page }) => {
  for (const width of [820, 1280, 1440, 1728, 2560]) {
    await page.setViewportSize({ width, height: 900 });
    const geometry = await page.locator('.board').evaluate(el => {
      const board = el.getBoundingClientRect(), project = el.querySelector('.proj').getBoundingClientRect();
      const mind=document.querySelector('.mind'),root=mind.querySelector('.mind-root').getBoundingClientRect(),branches=mind.querySelector('.mind-branches').getBoundingClientRect(),mindBox=mind.getBoundingClientRect();
      const contentLeft=Math.min(root.left,branches.left),contentRight=Math.max(root.right,branches.right);
      return {
        boardWidth: Math.round(board.width), projectWidth: Math.round(project.width),
        columns: getComputedStyle(el.querySelector('.zone')).gridTemplateColumns.split(' ').length,
        mindCenterDelta: Math.round(((contentLeft+contentRight)/2)-((mindBox.left+mindBox.right)/2)),
      };
    });
    expect(geometry.boardWidth).toBeLessThanOrEqual(1080);
    expect(geometry.projectWidth).toBeGreaterThan(geometry.boardWidth * .9);
    expect(geometry.columns).toBe(1);
    if(width>=820)expect(Math.abs(geometry.mindCenterDelta),`mindmap center at ${width}px`).toBeLessThanOrEqual(2);
  }
  const compactStrip=await page.locator('.proj[data-ws="claude-stray"] .pstrip').evaluate(el=>({
    wrap:getComputedStyle(el).flexWrap,
    families:el.querySelectorAll('.it-family').length,
    remainder:el.querySelector('.it.more')?.textContent,
    clipped:el.scrollHeight>el.clientHeight,
  }));
  expect(compactStrip).toEqual({wrap:'nowrap',families:2,remainder:'+1',clipped:false});
});
