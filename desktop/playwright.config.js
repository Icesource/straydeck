// Playwright config for the desktop UI tests. These test the popover (and could
// test cockpit) as PURE WEB in a headless Chromium sandbox — no real screen, no
// mouse stealing — by mocking the `window.__TAURI__` bridge. This recreates the
// browser dev/test loop for the parts of the desktop shell that are actually web.
const { defineConfig } = require('@playwright/test');

module.exports = defineConfig({
  testDir: './tests/popover',
  fullyParallel: true,
  reporter: 'list',
  use: {
    headless: true,
    // match the real Tauri popover window so screenshots are representative.
    viewport: { width: 320, height: 420 },
    screenshot: 'off',
  },
  projects: [{ name: 'chromium', use: { browserName: 'chromium' } }],
});
