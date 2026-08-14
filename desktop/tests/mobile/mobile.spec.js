const { test, expect } = require('@playwright/test');
const fs = require('fs');
const path = require('path');

const HTML = fs.readFileSync(path.resolve(__dirname, '../../../bin/mobile.html'), 'utf8');
const LOCAL = 'http://mobile.test:9876/m?k=local-token';

test.use({ viewport: { width: 390, height: 844 } });

function initiative(id, name, session, extra = {}) {
  return {
    id,
    name,
    sessions: [session],
    last_activity_at: '2026-08-02T08:00:00Z',
    artifacts: [],
    ...extra,
  };
}

function fixture(label = '') {
  return {
    data: {
      mindmap: {
        workspaces: [{
          name: 'stray',
          cwd: '/tmp/stray',
          initiatives: [
            initiative('parent', `${label}迁移 Stray 到 Mac mini`, 'parent-sid', {
              work_state: 'active', agent_activity: 'needs_user',
              activity_reason: '确认手机端信息层级', activity_since: '2026-08-02T08:05:00Z',
              subtitle: '一次搬过去，然后从手机继续',
              progress: '导出与远程数据源已完成，正在收紧手机体验。',
              artifacts: [{ kind: 'doc', title: '多端使用说明', url: 'https://example.test/multi-device' }],
              tasks: [{ text: '确认移动布局', status: 'pending' }],
            }),
            initiative('child', '验证手机断点续聊', 'child-sid', {
              work_state: 'active', agent_activity: 'needs_user',
              activity_reason: '选择是否保留这个入口', activity_since: '2026-08-02T08:06:00Z',
              parent_session_id: 'parent-sid',
              awaiting_user: '选择是否保留这个入口',
            }),
            initiative('runner', `${label}移动端视觉实现`, 'runner-sid', {
              work_state: 'active', agent_activity: 'running', activity_since: '2026-08-02T08:07:00Z',
            }),
            initiative('result', `${label}导出包验证`, 'result-sid', {
              work_state: 'active', agent_activity: 'done_unread', activity_since: '2026-08-02T08:08:00Z',
            }),
            initiative('idle', `${label}整理使用文档`, 'idle-sid', {
              work_state: 'active', agent_activity: 'idle', activity_reason: 'user_deferred',
              activity_since: '2026-08-02T08:09:00Z',
            }),
          ],
        }],
      },
      merge_jobs: [],
    },
    live: {
      'parent-sid': { status: 'needs_you', reason: '确认手机端信息层级', status_since: '2026-08-02T08:05:00Z' },
      'child-sid': { status: 'needs_you', reason: '选择是否保留这个入口', status_since: '2026-08-02T08:06:00Z' },
      'runner-sid': { status: 'running', status_since: '2026-08-02T08:07:00Z' },
      'result-sid': { status: 'done_unread', status_since: '2026-08-02T08:08:00Z' },
      'idle-sid': { status: 'idle', status_since: new Date().toISOString() },
    },
  };
}

test('移动端只采用不旧于整板快照的实时 Card revision', async ({ page }) => {
  await serveMobile(page);
  await page.goto(LOCAL);
  await page.waitForFunction(() => typeof bandFor === 'function');
  const bands = await page.evaluate(() => {
    const init = {
      id: 'card::mobile-live', work_state: 'active', agent_activity: 'needs_user',
      activity_reason: 'next_step', card_revision: 7,
      current_session_id: 'mobile-live-sid', sessions: ['mobile-live-sid'],
    };
    LIVE = { 'mobile-live-sid': {
      card_id: 'card::mobile-live', card_revision: 8, status: 'running',
      status_since: '2026-08-12T06:14:43.495Z',
    } };
    const fresh = bandFor(init).band;
    LIVE = { 'mobile-live-sid': {
      card_id: 'card::mobile-live', card_revision: 6, status: 'done_unread',
      status_since: '2026-08-12T06:10:00.000Z',
    } };
    const stale = bandFor({...init, agent_activity: 'running'}).band;
    return {fresh, stale};
  });
  expect(bands).toEqual({fresh: 'running', stale: 'running'});
});

test('移动端子卡只有进入记录目标后才隐藏合并按钮', async ({ page }) => {
  await serveMobile(page);
  await page.goto(LOCAL);
  await page.waitForFunction(() => typeof mergeControl === 'function');
  const result = await page.evaluate(() => {
    const row = mergeStatus => ({
      name: '子卡', init: { sessions: ['child'], merge_status: mergeStatus },
    });
    return {
      pushed: mergeControl(row({
        pushed: true, merged: false, ahead: 0, local_ahead: 1,
        target_ahead: 1, target_branch: 'feature/parent', delivered: true,
      }), 'child'),
      otherLocal: mergeControl(row({
        pushed: false, merged: false, ahead: 0, local_ahead: 0,
        target_ahead: 1, target_branch: 'feature/parent', delivered: true,
      }), 'child'),
      merged: mergeControl(row({
        pushed: false, merged: true, ahead: 0, local_ahead: 0,
        target_ahead: 0, target_branch: 'feature/parent', delivered: true,
      }), 'child'),
    };
  });
  expect(result.pushed).toContain('合并');
  expect(result.otherLocal).toContain('合并');
  expect(result.merged).toBe('');
});

async function serveMobile(page, options = {}) {
  const local = options.local || fixture();
  const remote = options.remote || fixture('Mac mini · ');
  await page.route('http://mobile.test:9876/**', route => {
    if (route.request().resourceType() === 'document') {
      return route.fulfill({ status: 200, contentType: 'text/html', body: HTML });
    }
    return route.fulfill({ status: 204, body: '' });
  });
  await page.addInitScript(({ localValue, remoteValue }) => {
    const reply = (value, status = 200) => Promise.resolve({
      ok: status >= 200 && status < 300,
      status,
      json: () => Promise.resolve(value),
    });
    window.__FETCHES = [];
    window.__POSTS = [];
    window.fetch = (raw, request = {}) => {
      const url = new URL(String(raw), location.href);
      window.__FETCHES.push(url.href);
      if (url.pathname === '/ping') {
        return reply({ service: 'claude-stray', runtime: { source_digest: 'mobile-test-build' } });
      }
      const value = url.hostname === 'mac-mini.test' ? remoteValue : localValue;
      if (request.method === 'POST') {
        window.__POSTS.push({ path: url.pathname, body: JSON.parse(request.body || '{}') });
        return reply({ ok: true });
      }
      if (url.pathname === '/api/data') return reply(value.data);
      if (url.pathname === '/api/live') return reply({ live: value.live });
      if (url.pathname === '/api/transcript') return reply({ turns: [
        { role: 'user', text: '手机上能继续吗？', at: new Date(Date.now() - 120000).toISOString() },
        { role: 'assistant', text: '可以，当前上下文仍在。', at: new Date(Date.now() - 60000).toISOString() },
      ] });
      return reply({});
    };
  }, { localValue: local, remoteValue: remote });
}

async function expectNoHorizontalOverflow(page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
}

test('把注意力、展开动作和对话收进一个可单手操作的移动流程', async ({ page }) => {
  await serveMobile(page);
  await page.goto(LOCAL);

  await expect(page.locator('#focusSummary')).toContainText('1 件事等你');
  await expect(page.locator('.stat')).toHaveCount(4);
  await expect(page.locator('.card')).toHaveCount(4);
  await expect(page.locator('.kid')).toHaveCount(1);
  await expect(page.locator('.stat[data-b="all"]')).toHaveAttribute('aria-pressed', 'true');

  await page.locator('.stat[data-b="needs_you"]').click();
  await expect(page.locator('.card')).toHaveCount(1);
  await expect(page.locator('.stat[data-b="needs_you"]')).toHaveAttribute('aria-pressed', 'true');
  await page.locator('.stat[data-b="all"]').click();

  const card = page.locator('.card[data-id="parent"]');
  await card.locator('.crow').click();
  await expect(card.locator('.crow')).toHaveAttribute('aria-expanded', 'true');
  await expect(card.locator('.detail')).toBeVisible();
  await expect(card.locator('.openchat')).toHaveText('打开对话');

  const targets = await page.evaluate(() => ['.machinebtn', '.reload', '.stat', '.crow', '.kid', '.btn', '.art a']
    .flatMap(selector => [...document.querySelectorAll(selector)])
    .filter(element => element.getClientRects().length > 0)
    .map(element => ({ selector: element.className, width: element.getBoundingClientRect().width, height: element.getBoundingClientRect().height })));
  for (const target of targets) {
    expect(target.width, `${target.selector} width`).toBeGreaterThanOrEqual(44);
    expect(target.height, `${target.selector} height`).toBeGreaterThanOrEqual(44);
  }
  await expectNoHorizontalOverflow(page);

  await card.locator('.openchat').click();
  await expect(page.locator('#chat')).toHaveClass(/on/);
  await expect(page.locator('.bub')).toHaveCount(2);
  await expect(page.locator('#c-status')).toHaveText('2 条消息');
  await page.locator('#c-back').click();
  await expect(page.locator('#chat')).not.toHaveClass(/on/);

  await card.locator('.archive').click();
  await expect(page.locator('#confirmDlg')).toBeVisible();
  await expect(page.locator('#confirmText')).toContainText('仍可在桌面归档区恢复');
  expect(await page.evaluate(() => window.__POSTS.length)).toBe(0);
  await page.locator('#confirmCancel').click();
  await card.locator('.archive').click();
  await page.locator('#confirmYes').click();
  await expect.poll(() => page.evaluate(() => window.__POSTS.filter(item => item.path === '/api/archive').length)).toBe(1);

  await page.setViewportSize({ width: 320, height: 700 });
  await expectNoHorizontalOverflow(page);
});

test('粘贴完整 /m 地址后先验证目标，再保存并切换机器', async ({ page }) => {
  await serveMobile(page);
  await page.goto(LOCAL);
  await page.locator('#machineBtn').click();
  await page.locator('#m-add').click();
  await page.locator('#m-name').fill('Mac mini');
  await page.locator('#m-base').fill('http://mac-mini.test:9876/m?k=mini-token');
  await page.locator('#m-save').click();

  await expect(page.locator('#machineName')).toHaveText('Mac mini');
  await expect(page.locator('.card[data-id="parent"] .nm')).toContainText('Mac mini');
  const state = await page.evaluate(() => ({
    machines: JSON.parse(localStorage.getItem('stray_machines')),
    current: localStorage.getItem('stray_machine_cur'),
    fetches: window.__FETCHES,
  }));
  const machine = state.machines.find(item => item.name === 'Mac mini');
  expect(machine).toMatchObject({ base: 'http://mac-mini.test:9876', token: 'mini-token' });
  expect(state.current).toBe(machine.id);
  expect(state.fetches).toContain('http://mac-mini.test:9876/ping?k=mini-token');
  expect(state.fetches.some(url => url.startsWith('http://mac-mini.test:9876/api/data?'))).toBe(true);
});

test('快速切换机器时，晚到的旧响应不能覆盖新机器', async ({ page }) => {
  const slow = fixture('旧机器 · ');
  const fast = fixture('新机器 · ');
  await page.route('http://mobile.test:9876/**', route => {
    if (route.request().resourceType() === 'document') {
      return route.fulfill({ status: 200, contentType: 'text/html', body: HTML });
    }
    return route.fulfill({ status: 204, body: '' });
  });
  await page.addInitScript(({ slowValue, fastValue }) => {
    localStorage.setItem('stray_machines', JSON.stringify([
      { id: 'slow', name: '旧机器', base: 'http://slow.test:9876', token: 'slow-token' },
      { id: 'fast', name: 'Mac mini', base: 'http://fast.test:9876', token: 'fast-token' },
    ]));
    localStorage.setItem('stray_machine_cur', 'slow');
    const reply = value => ({ ok: true, status: 200, json: () => Promise.resolve(value) });
    window.fetch = raw => {
      const url = new URL(String(raw));
      const value = url.hostname === 'fast.test' ? fastValue : slowValue;
      const body = url.pathname === '/api/live' ? { live: value.live } : value.data;
      if (url.hostname === 'slow.test') return new Promise(resolve => setTimeout(() => resolve(reply(body)), 280));
      return Promise.resolve(reply(body));
    };
  }, { slowValue: slow, fastValue: fast });

  await page.goto('http://mobile.test:9876/m');
  await expect(page.locator('#machineName')).toHaveText('旧机器');
  await page.locator('#machineBtn').click();
  await page.locator('.machine-row', { hasText: 'Mac mini' }).locator('.machine-pick').click();
  await expect(page.locator('#machineName')).toHaveText('Mac mini');
  await expect(page.locator('.card[data-id="parent"] .nm')).toContainText('新机器');
  await page.waitForTimeout(350);
  await expect(page.locator('.card[data-id="parent"] .nm')).toContainText('新机器');
  await expect(page.locator('.card[data-id="parent"] .nm')).not.toContainText('旧机器');
});
