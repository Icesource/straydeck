const test = require('node:test');
const assert = require('node:assert/strict');
const { WorkbenchStateKernel } = require('../../bin/workbench-state.js');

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
