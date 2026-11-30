const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

async function mount(page) {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.addInitScript(() => {
    localStorage.setItem('cockpit-view-mig', '1');
    localStorage.setItem('cockpit-view', 'attention');
    const initiatives = [
      { id: 'card-needs', name: '需要决策', sessions: ['sid-needs'],
        work_state: 'active', runtime_policy: 'active', agent_activity: 'needs_user',
        activity_reason: 'next_step', scan_line: '等待发包门禁恢复后复跑验证', card_revision: 3 },
      { id: 'card-review', name: '新结果', sessions: ['sid-review'],
        work_state: 'active', runtime_policy: 'active', agent_activity: 'done_unread',
        activity_reason: 'completed', scan_line: '已提交 MR，等待评审', activity_turn_id: 'turn::review', card_revision: 7 },
      { id: 'card-running', name: '正在执行', sessions: ['sid-running'],
        work_state: 'active', runtime_policy: 'active', agent_activity: 'running',
        progress: '正在定位旧 Provider 残留的来源。', card_revision: 2 },
      { id: 'card-idle', name: '暂时不处理', sessions: ['sid-idle'],
        work_state: 'active', runtime_policy: 'active', agent_activity: 'idle', card_revision: 1 },
      { id: 'card-snoozed', name: '等待外部条件', sessions: ['sid-snoozed'],
        work_state: 'snoozed', runtime_policy: 'hibernated', snoozed_until: '2030-01-01T00:00:00Z' },
      { id: 'card-archived', name: '已经收起', sessions: ['sid-archived'],
        work_state: 'archived', runtime_policy: 'hibernated', archived_at: '2026-08-24T00:00:00Z' },
    ];
    window.__TRANSCRIPT_TURNS = [
      { role: 'assistant', text: '这是上一轮的旧结果' },
      { role: 'user', text: '请处理这个新任务' },
    ];
    window.__FETCHES = [];
    const response = body => Promise.resolve({
      ok: true, status: 200, json: () => Promise.resolve(body),
    });
    window.fetch = (url, options = {}) => {
      const value = String(url);
      window.__FETCHES.push({ url: value, options });
      if (value.includes('/api/terminal-tabs')) return response({sids:(window.__READY_TERMS||[]).map(t=>t.sid),active:window.__READY_TERMS?.[0]?.sid||''});
      if (value.includes('/api/terminals')) return response({terminals:window.__READY_TERMS||[]});
      if (value.includes('/api/data')) return response({
        mindmap: { workspaces: [{ name: 'status-copy', initiatives }] },
        live: {}, archived: [], config: { lang: 'zh' },
      });
      if (value.includes('/api/transcript')) return response({ turns: window.__TRANSCRIPT_TURNS });
      if (value.includes('/api/cards/acknowledge-result')) return response({
        ok: true, card_id: 'card-review', agent_activity: 'needs_user',
        activity_reason: 'next_step', activity_turn_id: 'turn::review', card_revision: 8,
      });
      return response({ live: {}, terminals: [], sids: [], tabs: [] });
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });
  await page.goto(COCKPIT);
  await page.waitForFunction(() => typeof DATA !== 'undefined' && DATA.allRows?.length === 6);
}

test('Card states use action-oriented language and Archive is the only finishing action', async ({ page }) => {
  await mount(page);

  await expect(page.locator('#hud')).toContainText('当前');
  await expect(page.locator('#hud')).toContainText('待你处理');
  await expect(page.locator('#hud')).toContainText('结果待查看');
  await expect(page.locator('#hud')).toContainText('处理中');
  await expect(page.locator('#hud')).toContainText('闲置');
  await expect(page.locator('.band[data-band="needs_you"] .htxt')).toHaveText('待你处理');
  await expect(page.locator('.band[data-band="done_unread"] .htxt')).toHaveText('结果待查看');
  await expect(page.locator('.band[data-band="running"] .htxt')).toHaveText('处理中');
  await expect(page.locator('.band[data-band="idle"] .htxt')).toHaveText('闲置');
  await expect(page.locator('.band[data-band="parked"] .htxt')).toHaveText('挂起');
  await expect(page.locator('.band[data-band="archived"] .htxt')).toHaveText('已归档');
  const needsMid=page.locator('.row[data-id="card-needs"] .mid');
  await expect(needsMid.locator('.rtext')).toHaveText('等待发包门禁恢复后复跑验证');
  await expect(needsMid.locator('.state-note')).toHaveText('· 待续');
  await expect(needsMid).not.toContainText('待你决定下一步');
  const reviewMid=page.locator('.row[data-id="card-review"] .mid');
  await expect(reviewMid.locator('.rtext')).toHaveText('已提交 MR，等待评审');
  await expect(reviewMid.locator('.state-note')).toHaveText('· 新结果');
  await expect(reviewMid).not.toContainText('有新结果，待你查看');
  const runningMid=page.locator('.row[data-id="card-running"] .mid');
  await expect(runningMid.locator('.rtext')).toHaveText('正在定位旧 Provider 残留的来源。');
  await expect(runningMid).not.toHaveText('处理中');
  const palette = await page.evaluate(() => {
    const needsRow = document.querySelector('.row[data-id="card-needs"]');
    const reviewRow = document.querySelector('.row[data-id="card-review"]');
    const doneProbe = document.createElement('i'); doneProbe.style.color = 'var(--done)';
    const needsProbe = document.createElement('i'); needsProbe.style.color = 'var(--needs)';
    document.body.append(doneProbe, needsProbe);
    const value = {
      needsBackground: getComputedStyle(needsRow).backgroundColor,
      needsShadow: getComputedStyle(needsRow).boxShadow,
      reviewBackground: getComputedStyle(reviewRow).backgroundColor,
      reviewShadow: getComputedStyle(reviewRow).boxShadow,
      needsIsGreen: getComputedStyle(needsRow.querySelector('.ndot .core')).backgroundColor === getComputedStyle(doneProbe).color,
      unreadIsAmber: getComputedStyle(reviewRow.querySelector('.rdot'), '::before').backgroundColor === getComputedStyle(needsProbe).color,
      needsAnimation: getComputedStyle(needsRow.querySelector('.ndot .ping')).animationName,
      unreadAnimation: getComputedStyle(reviewRow.querySelector('.rdot'), '::after').animationName,
    };
    doneProbe.remove(); needsProbe.remove(); return value;
  });
  expect(palette).toEqual({
    needsBackground: 'rgba(0, 0, 0, 0)', needsShadow: 'none',
    reviewBackground: 'rgba(0, 0, 0, 0)', reviewShadow: 'none',
    needsIsGreen: true, unreadIsAmber: true,
    needsAnimation: 'none', unreadAnimation: 'none',
  });
  expect(await page.evaluate(() => bandFor({
    id: 'reason-copy', work_state: 'active', agent_activity: 'needs_user',
    activity_reason: 'next_step', card_revision: 1,
  }).reason)).toBe('待你决定下一步');
  expect(await page.evaluate(() => displayActivityReason('running', 'executing'))).toBe('处理中');

  const reviewRow = page.locator('.row[data-id="card-review"]');
  const reviewCard = page.locator('.family-board-item', { has: reviewRow });
  await reviewRow.click();
  await expect(reviewCard.getByRole('button', { name: '查看结果 ▸', exact: true })).toBeVisible();
  await expect(reviewCard.getByRole('button', { name: '归档', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: '完成', exact: true })).toHaveCount(0);
  await expect(reviewRow.locator('.sic.rdot')).toHaveCount(1);
  await expect(reviewRow.locator('.sic svg path[d="M5 13l4 4L19 7"]')).toHaveCount(0);
});

test('viewing a modal does not clear the result until an Agent result is rendered', async ({ page }) => {
  await mount(page);

  await page.evaluate(() => window.viewHistory(null, 'sid-review', false));
  await expect(page.locator('#histModal .histbody')).toContainText('这是上一轮的旧结果');
  await expect(page.locator('#histModal .histbody')).toContainText('请处理这个新任务');
  await page.waitForTimeout(100);
  expect(await page.evaluate(() => window.__FETCHES.filter(
    call => call.url.includes('/api/cards/acknowledge-result'),
  ).length)).toBe(0);

  await page.evaluate(async () => {
    window.__TRANSCRIPT_TURNS = [
      { role: 'assistant', text: '这是上一轮的旧结果' },
      { role: 'user', text: '请处理这个新任务' },
      { role: 'assistant', text: '这是已经呈现给用户的结果' },
    ];
    await window.loadHist('sid-review');
  });
  await expect(page.locator('#histModal .histbody')).toContainText('这是已经呈现给用户的结果');
  await page.waitForFunction(() => window.__FETCHES.some(
    call => call.url.includes('/api/cards/acknowledge-result'),
  ));
  const call = await page.evaluate(() => window.__FETCHES.find(
    item => item.url.includes('/api/cards/acknowledge-result'),
  ));
  const body = JSON.parse(call.options.body);
  expect(body).toMatchObject({
    card_id: 'card-review', turn_id: 'turn::review', expected_revision: 7,
    event_id: 'card-command::ack-result::card-review::turn::review',
  });
});

for (const fork of [false,true]) {
  test(`foreground return acknowledges only the visible ${fork?'fork':'main'} result`,async({page})=>{
    await mount(page);
    await page.evaluate(async fork=>{
      window.__READY_TERMS=[{sid:'sid-review',url:'about:blank',agent:'codex'}];
      const card=MINDMAP.workspaces[0].initiatives.find(r=>r.id==='card-review');
      card.agent='codex';
      window.__ACKS=[];
      window.__FORK_ROW={id:'fork-test',name:'fork 1',phase:'done_unread',revision:8,connected:true};
      const original=window.fetch;
      window.fetch=(url,opts={})=>{
        if(String(url).includes('/api/fork-sessions')){
          const body=JSON.parse(opts.body);
          if(body.action==='acknowledge'){
            window.__ACKS.push(body);window.__FORK_ROW={...window.__FORK_ROW,phase:'needs_user',revision:9};
          }
          return Promise.resolve({ok:true,json:async()=>({card_id:'card-review',sessions:fork?[window.__FORK_ROW]:[],selected:fork?'fork-test':''})});
        }
        if(String(url).includes('/api/cards/acknowledge-result')){window.__ACKS.push(JSON.parse(opts.body));card.agent_activity='needs_user';card.card_revision=8;}
        return original(url,opts);
      };
      buildRows();const m=getTermModal();_revealTerm(m);
      addTerm('sid-review','about:blank',true);setActiveTerm('sid-review');
      if(fork){const f=document.createElement('iframe');f.className='termframe';f.dataset.fork='fork-test';f.dataset.sid='fork-test';m.querySelector('.termstack').append(f);}
      await StrayForkUI.refresh();
      m.querySelectorAll('iframe').forEach(f=>f.dataset.ready='1');
    },fork);
    await page.evaluate(()=>window.dispatchEvent(new Event('stray:foreground')));
    await expect.poll(()=>page.evaluate(()=>window.__ACKS.length)).toBe(1);
    const ack=await page.evaluate(()=>window.__ACKS[0]);
    expect(ack).toMatchObject(fork?{action:'acknowledge',fork_id:'fork-test',expected_revision:8}:{card_id:'card-review',turn_id:'turn::review',expected_revision:7});
    if(fork){await expect(page.locator('.fork-tab.selected')).toHaveAttribute('data-phase','needs_user');}
    await page.evaluate(()=>window.dispatchEvent(new Event('stray:foreground')));
    await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    expect(await page.evaluate(()=>window.__ACKS.length)).toBe(1);
  });
}

test('foreground return does not acknowledge a covered or unready terminal',async({page})=>{
  await mount(page);
  await page.evaluate(()=>{window.__READY_TERMS=[{sid:'sid-review',url:'about:blank'}];const m=getTermModal();_revealTerm(m);addTerm('sid-review','about:blank',true);setActiveTerm('sid-review');});
  for(const cover of ['unready','hidden','workspace']){
    await page.evaluate(async cover=>{
      const f=document.querySelector('#termModal iframe');
      if(cover!=='unready')f.dataset.ready='1';
      document.getElementById('termModal').style.display=cover==='hidden'?'none':'flex';
      if(cover==='workspace')StrayWorkspace.isActive=()=>true;
      await refreshForeground();
      await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
    },cover);
    expect(await page.evaluate(()=>window.__FETCHES.filter(c=>c.url.includes('/api/cards/acknowledge-result')).length)).toBe(0);
  }
});

async function mountUnreadConversations(page) {
  await mount(page);
  await page.evaluate(async () => {
    window.__READY_TERMS=[{sid:'sid-review',url:'about:blank',agent:'codex'}];
    const card=MINDMAP.workspaces[0].initiatives.find(r=>r.id==='card-review');
    card.agent='codex';
    window.__ACKS=[];
    window.__SELECTED_FORK='fork-test';
    window.__FORK_ROW={id:'fork-test',name:'fork 1',phase:'done_unread',revision:8,connected:true};
    const original=window.fetch;
    window.fetch=(url,opts={})=>{
      if(String(url).includes('/api/fork-sessions')){
        const body=JSON.parse(opts.body);
        if(['select','open'].includes(body.action))window.__SELECTED_FORK=body.fork_id;
        if(body.action==='acknowledge'){
          window.__ACKS.push(body);
          window.__FORK_ROW={...window.__FORK_ROW,phase:'needs_user',revision:9};
        }
        return Promise.resolve({ok:true,json:async()=>({card_id:'card-review',
          sessions:[window.__FORK_ROW],selected:window.__SELECTED_FORK,
          ...(body.action==='open'&&body.fork_id?{fork_id:body.fork_id,url:'about:blank'}:{})})});
      }
      if(String(url).includes('/api/cards/acknowledge-result')){
        window.__ACKS.push(JSON.parse(opts.body));card.agent_activity='needs_user';card.card_revision=8;
      }
      return original(url,opts);
    };
    buildRows();const m=getTermModal();_revealTerm(m);
    addTerm('sid-review','about:blank',true);setActiveTerm('sid-review');
    const f=document.createElement('iframe');f.className='termframe';
    f.dataset.fork='fork-test';f.dataset.sid='fork-test';m.querySelector('.termstack').append(f);
    await StrayForkUI.refresh();
    m.querySelectorAll('iframe').forEach(f=>f.dataset.ready='1');
  });
}

test('conversation tab switches acknowledge only the displayed result without a Card click',async({page})=>{
  await mountUnreadConversations(page);
  await page.getByRole('button',{name:'主会话',exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>__ACKS)).toEqual([
    expect.objectContaining({card_id:'card-review',turn_id:'turn::review',expected_revision:7}),
  ]);
  await expect(page.locator('.fork-tab.selected')).toHaveAttribute('data-phase','needs_user');
  await expect(page.locator('.fork-tab[data-phase="done_unread"] .fork-name')).toHaveText('fork 1');
  await page.getByRole('button',{name:'fork 1',exact:true}).click();
  await expect.poll(()=>page.evaluate(()=>__ACKS)).toEqual([
    expect.objectContaining({turn_id:'turn::review'}),
    expect.objectContaining({action:'acknowledge',fork_id:'fork-test',expected_revision:8}),
  ]);
  await expect(page.locator('.fork-tab[data-phase="done_unread"]')).toHaveCount(0);
});

test('switching to an unready or covered main conversation preserves its unread result',async({page})=>{
  await mountUnreadConversations(page);
  await page.evaluate(()=>delete document.querySelector('iframe[data-sid="sid-review"]').dataset.ready);
  await page.getByRole('button',{name:'主会话',exact:true}).click();
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  expect(await page.evaluate(()=>__ACKS)).toEqual([]);
  await page.evaluate(async()=>{
    document.querySelector('iframe[data-sid="sid-review"]').dataset.ready='1';
    document.querySelector('#termModal .marked-panel').hidden=false;
    await StrayForkUI.choose('');
    await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
  });
  expect(await page.evaluate(()=>__ACKS)).toEqual([]);
});

test('leaving a conversation before paint does not acknowledge its result',async({page})=>{
  await mountUnreadConversations(page);
  await page.evaluate(async()=>{
    await StrayForkUI.choose('');
    await StrayForkUI.choose('fork-test');
  });
  await expect.poll(()=>page.evaluate(()=>__ACKS)).toEqual([
    expect.objectContaining({action:'acknowledge',fork_id:'fork-test',expected_revision:8}),
  ]);
  await expect(page.locator('.fork-tab[data-phase="done_unread"] .fork-name')).toHaveText('主会话');
});

test('a selected fork acknowledges on first content readiness, never while still loading',async({page})=>{
  await mountUnreadConversations(page);
  await page.evaluate(()=>delete document.querySelector('iframe[data-fork]').dataset.ready);
  await page.getByRole('button',{name:'fork 1',exact:true}).click();
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  expect(await page.evaluate(()=>__ACKS)).toEqual([]);
  await page.evaluate(async()=>{
    const f=document.querySelector('iframe[data-fork]');f.dataset.ready='1';
    await StrayForkUI.ready(f);
  });
  await expect.poll(()=>page.evaluate(()=>__ACKS)).toEqual([
    expect.objectContaining({action:'acknowledge',fork_id:'fork-test',expected_revision:8}),
  ]);
  await expect(page.locator('.fork-tab[data-phase="done_unread"] .fork-name')).toHaveText('主会话');
});
