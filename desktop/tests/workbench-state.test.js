const test = require('node:test');
const assert = require('node:assert/strict');
const {
  WorkbenchStateKernel,
  buildResourceRailModel,
  matchesResourceQuery,
} = require('../../bin/workbench-state.js');

test('tabs have one authoritative ordered state', () => {
  const state = new WorkbenchStateKernel();
  state.dispatch({ type: 'TAB_OPEN', sid: 'a' });
  state.dispatch({ type: 'TAB_OPEN', sid: 'b' });
  state.dispatch({ type: 'TAB_CLOSE', sid: 'b' });
  assert.deepEqual(state.tabs(), { sids: ['a'], active: 'a' });
});

test('activating or reopening an existing tab never changes its position', () => {
  const state = new WorkbenchStateKernel();
  state.dispatch({ type: 'TABS_REPLACE', sids: ['a', 'b', 'c'], active: 'c' });
  state.dispatch({ type: 'TAB_ACTIVATE', sid: 'a' });
  state.dispatch({ type: 'TAB_OPEN', sid: 'b' });
  state.dispatch({ type: 'TAB_ACTIVATE', sid: 'c' });
  assert.deepEqual(state.tabs(), { sids: ['a', 'b', 'c'], active: 'c' });
});

test('more than twelve durable tabs retain the oldest active chat across synchronization', () => {
  const state = new WorkbenchStateKernel();
  const sids = ['chat-resident', ...Array.from({ length: 12 }, (_, i) => 'card-' + i)];
  state.dispatch({ type: 'TABS_REPLACE', sids, active: 'chat-resident' });
  assert.deepEqual(state.tabs(), { sids, active: 'chat-resident' });
  state.dispatch({ type: 'TAB_OPEN', sid: 'card-new' });
  state.dispatch({ type: 'TAB_ACTIVATE', sid: 'chat-resident' });
  state.dispatch({ type: 'TAB_OPEN', sid: 'chat-resident' });
  const all = [...sids, 'card-new'];
  assert.deepEqual(state.tabs(), { sids: all, active: 'chat-resident' });
  state.dispatch({ type: 'TABS_REPLACE', sids: all, active: 'chat-resident' });
  assert.deepEqual(state.tabs(), { sids: all, active: 'chat-resident' });
});

test('terminal shortcuts track stable Cards without changing durable tab order', () => {
  const state = new WorkbenchStateKernel();
  const views = ['card-a', 'card-b', 'card-c'].map(key => ({ key, route: key + '-session' }));
  state.dispatch({ type: 'TABS_REPLACE', sids: views.map(view => view.route), active: views[2].route });
  for (const view of views) state.rememberTerminal(view.key);
  assert.equal(state.terminalShortcutTarget('recent', views, 'card-c'), views[1]);
  state.rememberTerminal('card-b');
  state.rememberTerminal('card-b');
  views[2].route = 'resumed-session';
  assert.equal(state.terminalShortcutTarget('recent', views, 'card-b').route, 'resumed-session');
  assert.equal(state.terminalShortcutTarget('next', views, 'card-c'), views[0]);
  assert.equal(state.terminalShortcutTarget('previous', views, 'card-a'), views[2]);
  assert.equal(state.terminalShortcutTarget('recent', views.slice(0, 2), 'card-b'), views[0]);
  assert.equal(state.terminalShortcutTarget('recent', [], 'card-b'), null);
  assert.equal(state.terminalShortcutTarget('next', views.slice(0, 1), 'card-a'), null);
  assert.equal(state.terminalShortcutTarget('previous', views, 'closed-card'), views[2]);
  assert.deepEqual(state.tabs().sids, ['card-a-session', 'card-b-session', 'card-c-session']);
});

test('late asynchronous commits are rejected by scope and owner', () => {
  const state = new WorkbenchStateKernel();
  const old = state.begin('terminal-sync');
  const current = state.begin('terminal-sync');
  assert.equal(state.commit(old, { type: 'TABS_REPLACE', sids: ['ghost'], active: 'ghost' }), false);
  assert.equal(state.commit(current, { type: 'TABS_REPLACE', sids: ['real'], active: 'real' }), true);
  assert.deepEqual(state.tabs(), { sids: ['real'], active: 'real' });
});

test('terminal opens for different cards do not cancel each other', () => {
  const state = new WorkbenchStateKernel();
  const cardA = state.begin('terminal-open', 'card-a');
  const cardB = state.begin('terminal-open', 'card-b');
  assert.equal(state.isCurrent(cardA), true);
  assert.equal(state.isCurrent(cardB), true);
  state.begin('terminal-open', 'card-b');
  assert.equal(state.isCurrent(cardA), true);
  assert.equal(state.isCurrent(cardB), false);
});

test('reader state is isolated per card', () => {
  const state = new WorkbenchStateKernel();
  state.dispatch({ type: 'READER_OPEN', card: 'card-a', rid: 'mr-a' });
  state.dispatch({ type: 'READER_OPEN', card: 'card-b', rid: 'doc-b' });
  state.dispatch({ type: 'READER_MODE', card: 'card-b', mode: 'focus' });
  assert.deepEqual(state.readerSnapshot('card-a'), { open: ['mr-a'], active: 'mr-a', mode: 'split', ratio: 0.52 });
  assert.deepEqual(state.readerSnapshot('card-b'), { open: ['doc-b'], active: 'doc-b', mode: 'focus', ratio: 0.52 });
});

test('persistence operations for one state stream stay ordered', async () => {
  const state = new WorkbenchStateKernel();
  const seen = [];
  let release;
  state.enqueue('tabs', () => new Promise(resolve => { seen.push('open'); release = resolve; }));
  const close = state.enqueue('tabs', async () => { seen.push('close'); });
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(seen, ['open']);
  release();
  await close;
  assert.deepEqual(seen, ['open', 'close']);
});

test('resource rail groups by stable object type and sinks settled rows within each group', () => {
  const resources = [
    { id: 'mr-review-a', type: 'url', resource_type: 'mr', status: 'pending', importance: 'reference' },
    { id: 'mr-done', type: 'url', resource_type: 'mr', status: 'merged', importance: 'primary' },
    { id: 'issue-open', type: 'url', resource_type: 'issue', status: 'open', importance: 'primary' },
    { id: 'mr-approved', type: 'url', resource_type: 'mr', status: 'approved', importance: 'reference' },
    { id: 'mr-review-b', type: 'url', resource_type: 'mr', status: 'pending', importance: 'primary' },
    { id: 'mr-closed', type: 'url', resource_type: 'mr', status: 'closed' },
    { id: 'cr-done', type: 'url', resource_type: 'cr', status: 'closed' },
    { id: 'ci-result', type: 'url', resource_type: 'ci', status: 'unknown', category: 'result' },
    { id: 'unknown-link', type: 'url', resource_type: 'wiki' },
    { id: 'guide', type: 'file', kind: 'markdown', importance: 'primary' },
    { id: 'diff', type: 'diff', kind: 'diff' },
    { id: 'commits', type: 'commits', kind: 'commits' },
  ];

  const model = buildResourceRailModel(resources);
  assert.deepEqual(model.externalGroups.map(group => [
    group.type,
    group.items.map(item => item.id),
  ]), [
    ['mr', ['mr-review-a', 'mr-approved', 'mr-review-b', 'mr-done', 'mr-closed']],
    ['issue', ['issue-open']],
    ['cr', ['cr-done']],
    ['ci', ['ci-result']],
    ['other', ['unknown-link']],
  ]);
  assert.deepEqual(model.localMaterials.map(item => item.id), ['guide']);
  assert.equal(model.localSearchEnabled, false);
  assert.deepEqual(model.codeChanges.map(item => item.id), ['diff', 'commits']);
  assert.equal(buildResourceRailModel(Array.from(
    { length: 21 },
    (_, index) => ({ id: `file-${index}`, type: 'file' }),
  )).localSearchEnabled, true);
});

test('local material search matches friendly titles and mechanical locators', () => {
  const resource = {
    title: '卡片资源智能层',
    raw_title: 'DD-049-card-resource-intelligence.md',
    locator: 'docs/design/DD-049-card-resource-intelligence.md',
    summary: '资源事实与展示分离。',
  };
  assert.equal(matchesResourceQuery(resource, '智能层'), true);
  assert.equal(matchesResourceQuery(resource, 'docs/design'), true);
  assert.equal(matchesResourceQuery(resource, '事实与展示'), true);
  assert.equal(matchesResourceQuery(resource, 'terminal supervisor'), false);
});
