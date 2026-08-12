const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');
test.use({ viewport: { width: 1512, height: 945 } });

test('V3-light rails remain outside the terminal on a laptop viewport', async ({ page }) => {
  await page.addInitScript(() => {
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.fetch = url => String(url).includes('/api/data')
      ? ok({ mindmap: { workspaces: [] }, archived: [], config: { lang: 'zh' } })
      : ok({ live: {}, terminals: [] });
    window.EventSource = class { addEventListener() {} close() {} };
  });
  await page.goto(COCKPIT);
  await page.evaluate(() => {
    document.documentElement.classList.add('surface-host');
    document.body.classList.add('surface-mode');
    const modal = getTermModal();
    modal.style.display = 'flex';
    for (const el of modal.querySelectorAll('.termside,.termres')) el.hidden = false;
  });
  await page.waitForFunction(() => document.querySelector('.termbox').getAnimations()
    .every(animation => animation.playState === 'finished'));

  const geometry = await page.evaluate(() => {
    const rect = selector => document.querySelector(selector).getBoundingClientRect();
    const left = rect('.termside');
    const center = rect('.termbox');
    const right = rect('.termres');
    const style = selector => getComputedStyle(document.querySelector(selector));
    return {
      leftPosition: style('.termside').position,
      rightPosition: style('.termres').position,
      leftWidth: Math.round(left.width),
      rightWidth: Math.round(right.width),
      centerWidth: Math.round(center.width),
      leftGap: Math.round(center.left - left.right),
      rightGap: Math.round(right.left - center.right),
      leftHeight: Math.round(left.height),
      rightHeight: Math.round(right.height),
      centerHeight: Math.round(center.height),
      viewportHeight: innerHeight,
    };
  });

  expect(geometry.leftPosition).toBe('fixed');
  expect(geometry.rightPosition).toBe('fixed');
  expect(geometry.leftWidth).toBe(287);
  expect(geometry.rightWidth).toBe(302);
  expect(geometry.centerWidth).toBeGreaterThan(900);
  expect(geometry.leftGap).toBe(8);
  expect(geometry.rightGap).toBe(8);
  expect(Math.abs(geometry.leftHeight - geometry.centerHeight)).toBeLessThanOrEqual(1);
  expect(Math.abs(geometry.rightHeight - geometry.centerHeight)).toBeLessThanOrEqual(1);
});
