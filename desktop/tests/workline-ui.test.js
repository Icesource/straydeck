const test = require('node:test');
const assert = require('node:assert/strict');
const {
  createController,
  groupProject,
  renderProjectRows,
} = require('../../bin/workline-ui.js');

function project(rows, goals = []) {
  return { ws: 'hsf', rows, map: { goals } };
}

test('durable workline layout owns visible membership and stable order', () => {
  const rows = [{ id: 'a' }, { id: 'b' }, { id: 'c' }];
  const layout = { projects: { hsf: {
    groups: [
      { id: 'remembered-empty', title: 'Hidden memory', family_ids: ['sealed'] },
      { id: 'capability', title: 'Stable capability', family_ids: ['b', 'a'] },
    ],
    independent_family_ids: ['c'],
  } } };
  const workMap = { relations: [
    { from_family_id: 'a', to_family_id: 'b', text: 'same capability' },
    { from_family_id: 'a', to_family_id: 'c', text: 'outside line' },
  ] };

  const grouped = groupProject(project(rows, [{
    goal_id: 'capability', title: 'AI title', members: [],
  }]), layout, workMap);

  assert.equal(grouped.durable, true);
  assert.equal(grouped.threads.length, 1);
  assert.equal(grouped.threads[0].goal.title, 'Stable capability');
  assert.deepEqual(grouped.threads[0].rows.map(row => row.id), ['b', 'a']);
  assert.deepEqual(grouped.threads[0].relations.map(relation => relation.text), ['same capability']);
  assert.deepEqual(grouped.independent.map(row => row.id), ['c']);
});

test('AI baseline keeps a real line visible when one active member remains', () => {
  const grouped = groupProject(project([{ id: 'a' }, { id: 'solo' }], [
    {
      goal_id: 'remembered',
      title: 'Remembered capability',
      members: [{ family_id: 'a' }, { family_id: 'delivered' }],
    },
    {
      goal_id: 'one-card-guess',
      title: 'Too little evidence',
      members: [{ family_id: 'solo' }],
    },
  ]), {}, { relations: [] });

  assert.deepEqual(grouped.threads.map(group => group.goal.goal_id), ['remembered']);
  assert.equal(grouped.threads[0].hiddenCount, 1);
  assert.deepEqual(grouped.independent.map(row => row.id), ['solo']);
});

test('renderer preserves workline, card-gap and independent drop contracts', () => {
  const html = renderProjectRows(project([{ id: 'a' }, { id: 'b' }, { id: 'c' }]), {
    layout: { projects: { hsf: {
      groups: [{
        id: 'new-line', title: 'New line', naming_state: 'pending', family_ids: ['a', 'b'],
      }],
      independent_family_ids: ['c'],
    } } },
    workMap: { relations: [] },
    language: 'zh',
    escapeHtml: value => String(value),
    renderRow: (row, context) => (
      `<article class="family-board-item" data-family-id="${row.id}" data-group-id="${context.groupId}"></article>`
    ),
  });

  assert.match(html, /class="work-thread-head" draggable="true"/);
  assert.match(html, /class="work-thread-dragh"[^>]*>⠿<\/button>/);
  assert.match(html, /AI 命名中/);
  assert.match(html, /data-group-id="new-line" data-index="1" data-destination="group"/);
  assert.match(html, /class="workline-drop-line"[^>]*data-before-group-id="new-line"/);
  assert.match(html, /独立工作/);
  assert.match(html, /data-family-id="c" data-group-id=""/);
});

test('stale workline revision replays one causal event against the new revision', async () => {
  let current = { layout: { projects: {} }, revision: 1, workMap: {} };
  const requests = [];
  const refreshes = [];
  const reloads = [];
  const toasts = [];
  const responses = [
    {
      status: 409,
      ok: false,
      json: async () => ({
        error: 'stale_revision', revision: 2, workline_layout: { projects: { hsf: {} } },
      }),
    },
    {
      status: 200,
      ok: true,
      json: async () => ({
        revision: 3,
        workline_layout: { projects: { hsf: { groups: [{ id: 'g' }] } } },
      }),
    },
  ];
  const board = {
    ownerDocument: { body: { classList: { add() {}, remove() {} } } },
    querySelectorAll: () => [],
  };
  const controller = createController({
    board,
    origin: 'http://stray.test',
    document: board.ownerDocument,
    fetch: async (_url, options) => {
      requests.push(JSON.parse(options.body));
      return responses.shift();
    },
    getLanguage: () => 'zh',
    escapeHtml: value => String(value),
    renderRow: () => '',
    getState: () => current,
    applyState: (layout, revision) => { current = { ...current, layout, revision }; },
    refresh: () => refreshes.push(true),
    reload: async () => reloads.push(true),
    toast: message => toasts.push(message),
    prompt: async () => null,
  });

  const ok = await controller.persistIntent({
    action: 'move_family', project_key: 'hsf', family_id: 'a', destination: 'independent',
  });

  assert.equal(ok, true);
  assert.equal(requests.length, 2);
  assert.equal(requests[0].expected_revision, 1);
  assert.equal(requests[1].expected_revision, 2);
  assert.equal(requests[0].event_id, requests[1].event_id);
  assert.equal(current.revision, 3);
  assert.equal(current.layout.projects.hsf.groups[0].id, 'g');
  assert.equal(refreshes.length, 1);
  assert.deepEqual(reloads, []);
  assert.deepEqual(toasts, []);
});
