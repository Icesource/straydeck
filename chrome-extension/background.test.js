const assert = require('assert');

const state = {};
const windows = new Map();
const updates = [];
let nextWindow = 7;
let externalListener;

function event(capture) {
  return { addListener(fn) { capture(fn); } };
}

global.chrome = {
  runtime: {
    getManifest: () => ({ version: '0.2.0' }),
    onMessageExternal: event(fn => { externalListener = fn; }),
    onInstalled: event(() => {}), onStartup: event(() => {}),
  },
  storage: { local: {
    async get(keys) { return Object.fromEntries(keys.filter(k => k in state).map(k => [k, state[k]])); },
    async set(value) { Object.assign(state, value); },
    async remove(key) { delete state[key]; },
  } },
  windows: {
    async get(id) { if (!windows.has(id)) throw new Error('missing'); return windows.get(id); },
    async create(options) { const win = { id: nextWindow++, ...options }; windows.set(win.id, win); return win; },
    async update(id, options) { Object.assign(windows.get(id), options); return windows.get(id); },
    onBoundsChanged: event(() => {}),
    onRemoved: event(() => {}),
  },
  tabs: {
    async query({ windowId }) { return [{ id: windowId * 10 }]; },
    async update(id, options) { updates.push({ id, options }); return { id, ...options }; },
  },
  action: { onClicked: event(() => {}) },
  alarms: { create() {}, onAlarm: event(() => {}) },
  cookies: { async getAll() { return []; }, onChanged: event(() => {}) },
};
global.fetch = async () => ({ ok: true });

require('./background.js');

function message(body, sender = { url: 'http://mac.local:9876/' }) {
  return new Promise(resolve => externalListener(body, sender, resolve));
}

(async () => {
  assert.deepStrictEqual(await message({ type: 'stray-companion-ping' }), { ok: true, version: '0.2.0' });
  assert.strictEqual((await message({ type: 'stray-companion-ping' }, { url: 'http://mac.local:9999/' })).ok, false);
  const first = await message({ type: 'stray-companion-open', url: 'https://code.example/mr/1' });
  assert.deepStrictEqual(first, { ok: true, windowId: 7, reused: false });
  const second = await message({ type: 'stray-companion-open', url: 'https://code.example/mr/2' });
  assert.deepStrictEqual(second, { ok: true, windowId: 7, reused: true });
  assert.deepStrictEqual(updates.at(-1), { id: 70, options: { url: 'https://code.example/mr/2', active: true } });
  assert.strictEqual((await message({ type: 'stray-companion-open', url: 'javascript:alert(1)' })).ok, false);
  console.log('Stray Companion background tests passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
