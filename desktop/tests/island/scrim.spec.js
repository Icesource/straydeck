const { test, expect } = require('@playwright/test');
const path = require('path');

const SCRIM = 'file://' + path.resolve(__dirname, '../../island/scrim.html');

test('scrim pointer down asks the shell to dismiss the work surface', async ({ page }) => {
  await page.addInitScript(() => {
    window.__INVOKES = [];
    window.__TAURI__ = { core: { invoke: command => window.__INVOKES.push(command) } };
  });
  await page.goto(SCRIM);
  await page.locator('body').dispatchEvent('pointerdown');
  await expect.poll(() => page.evaluate(() => window.__INVOKES)).toEqual(['peek_work_surface']);
});
