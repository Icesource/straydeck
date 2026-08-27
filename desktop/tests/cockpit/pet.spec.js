const { test, expect } = require('@playwright/test');
const fs = require('fs');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');
const PET = 'file://' + path.resolve(__dirname, '../../island/pet.html');

test('global pet owns the native commands used by every interaction', () => {
  const capability = JSON.parse(fs.readFileSync(
    path.resolve(__dirname, '../../src-tauri/capabilities/default.json'),
    'utf8',
  ));
  expect(capability.windows).toContain('pet');
  for (const permission of [
    'allow-get-base-url',
    'allow-open-work-surface',
    'allow-open-dashboard',
    'allow-drag-begin',
    'allow-drag-to',
  ]) {
    expect(capability.permissions).toContain(permission);
  }
});

test('browser fallback keeps the pet speech visible without hover', async ({ page }) => {
  await page.addInitScript(() => {
    try { localStorage.setItem('cockpit-tips', 'm'); } catch (_) {}
    window.fetch = url => String(url).includes('/api/derived')
      ? Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ tips: { tips: [{ kind: 'wisdom', text: '不需要把鼠标移过来。' }] } }) })
      : Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ mindmap: { workspaces: [] }, live: {}, terminals: [] }) });
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  await expect(page.locator('#tips-ticker')).toBeVisible();
  await expect(page.locator('#tt-text')).toHaveText('不需要把鼠标移过来。');
  await expect(page.locator('#tips-ticker .tt-balloon')).toBeVisible();
});

test('native cockpit retires its board-bound pet copy', async ({ page }) => {
  await page.addInitScript(() => {
    window.__DERIVED_LOADS = 0;
    window.__TAURI__ = { core: { invoke: () => Promise.resolve() } };
    window.fetch = url => {
      if (String(url).includes('/api/derived')) window.__DERIVED_LOADS += 1;
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ mindmap: { workspaces: [] }, live: {}, terminals: [] }) });
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  await expect(page.locator('#tips-ticker')).toBeHidden();
  expect(await page.evaluate(() => window.__DERIVED_LOADS)).toBe(0);
});

test('global pet loads only derived tips and opens chat in the shared work surface', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(String(error)));
  await page.addInitScript(() => {
    window.__PET_FETCHES = [];
    window.__PET_INVOKES = [];
    Math.random = () => 0.999;
    window.__TAURI__ = { core: { invoke(command, args) {
      window.__PET_INVOKES.push({ command, args });
      return Promise.resolve(command === 'get_base_url' ? 'http://pet.test' : undefined);
    } } };
    window.fetch = (url, options = {}) => {
      window.__PET_FETCHES.push({ url: String(url), method: options.method || 'GET' });
      if (String(url).includes('/api/chat')) return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ sid: 'chat-sid', url: 'http://pet.test/term/chat-sid', status: 'running' }) });
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ tips: { tips: [
        { kind: 'curiosity', text: '我会一直显示这句话。' },
        { kind: 'wisdom', text: '点击后已经换了一句。' },
      ] } }) });
    };
  });

  await page.goto(PET);
  await expect(page.locator('#text')).toHaveText('我会一直显示这句话。');
  await expect(page.locator('#balloon')).toBeVisible();
  expect(await page.evaluate(() => window.__PET_FETCHES.map(item => item.url))).toEqual(['http://pet.test/api/derived']);

  await page.locator('#cat').click();
  await expect(page.locator('#text')).toHaveText('点击后已经换了一句。');
  await page.locator('#cat').dblclick();
  await expect.poll(() => page.evaluate(() => window.__PET_INVOKES.some(item => item.command === 'open_dashboard'))).toBe(true);

  const petBox = await page.locator('#pet').boundingBox();
  await page.mouse.move(petBox.x + 200, petBox.y + 40);
  await page.mouse.down();
  await page.mouse.move(petBox.x + 235, petBox.y + 62, { steps: 3 });
  await page.mouse.up();
  await expect.poll(() => page.evaluate(() => window.__PET_INVOKES.some(item => item.command === 'drag_begin' && item.args.label === 'pet'))).toBe(true);
  await expect.poll(() => page.evaluate(() => window.__PET_INVOKES.some(item => item.command === 'drag_to' && item.args.label === 'pet' && Math.abs(item.args.dx) > 4))).toBe(true);

  await page.locator('#chat').click();
  await expect.poll(() => page.evaluate(() => window.__PET_INVOKES.find(item => item.command === 'open_work_surface'))).toEqual({
    command: 'open_work_surface',
    args: { sid: 'chat-sid', view: 'existing', name: '闲聊', band: 'running' },
  });
  expect(pageErrors).toEqual([]);
});
