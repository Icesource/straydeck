// Combined hero: triage board → card detail (resources) → sub-cards (merge) →
// by-project view → resume a real session in the embedded terminal.
// Captured at 1800x1080 @2x so the terminal's side/resources panels float
// centered-right (the >1640px layout), then downscaled by ImageMagick.
const { chromium } = require('playwright');
const fs = require('fs');

const TARGET = process.env.TARGET || 'http://127.0.0.1:9890/';
const SID = process.env.DEMO_SID || '';  // a REAL multi-turn resumable session id
const DIR = process.env.OUT_DIR || '/tmp/stray-hero/cframes';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  fs.rmSync(DIR, { recursive: true, force: true });
  fs.mkdirSync(DIR, { recursive: true });
  let n = 0;
  const browser = await chromium.launch({ headless: true });
  const page = await (await browser.newContext({
    viewport: { width: 1800, height: 1080 }, deviceScaleFactor: 2,
  })).newPage();
  const shoot = async () => { await page.screenshot({ path: `${DIR}/f${String(n).padStart(4, '0')}.png` }); n++; };
  const hold = async (frames, gap = 85) => { for (let i = 0; i < frames; i++) { await shoot(); await sleep(gap); } };
  const scroll = async (px, steps = 14) => { for (let i = 0; i < steps; i++) { await page.evaluate((d) => window.scrollBy(0, d), px / steps); await shoot(); await sleep(26); } };

  await page.goto(TARGET, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.band', { timeout: 15000 });
  await page.addStyleTag({ content: `#lifecycle-banner{display:none !important;}` });
  await page.waitForTimeout(800);
  await page.evaluate(() => window.scrollTo(0, 0));

  // Beat 1 — triage board.
  await hold(16);

  // Beat 2 — open the Apple Pay card → rich detail.
  const rows = page.locator('.band[data-band="needs_you"] .row');
  let target = rows.first();
  for (let i = 0; i < await rows.count(); i++) {
    if (/Apple Pay integration/.test(await rows.nth(i).innerText())) { target = rows.nth(i); break; }
  }
  await target.scrollIntoViewIfNeeded(); await shoot();
  await target.click(); await sleep(150); await hold(12);

  // Beat 3 — scroll to External Resources (MR / issue chips).
  await scroll(320, 16); await hold(14);

  // Beat 4 — sub-cards; expand one to reveal its Merge-back button.
  await scroll(240, 12); await hold(6);
  const exp = page.locator('.subcards .sr-exp').first();
  if (await exp.count()) { await exp.click(); await sleep(150); }
  await hold(16);

  // Beat 5 — by-project view (breadth across workspaces).
  await page.evaluate(() => window.scrollTo(0, 0)); await shoot();
  await page.locator('#viewtog button[data-v="project"]').click(); await sleep(150); await hold(16);

  // Beat 6 — back to attention.
  await page.locator('#viewtog button[data-v="attention"]').click(); await sleep(150); await hold(8);

  // Beat 7 — resume a real session in the embedded terminal.
  await page.evaluate((s) => openTerminal({ stopPropagation() {} }, s), SID);
  await hold(10);                     // modal + "Resuming…"
  await sleep(4500);                  // wait for claude's folder-trust prompt to appear
  const g = await page.evaluate(() => {
    const f = document.querySelector('#termModal .termframe');
    if (!f) return null; const r = f.getBoundingClientRect();
    return { x: r.x, y: r.y, w: r.width, h: r.height };
  });
  if (g) { await page.mouse.click(g.x + g.w / 2, g.y + g.h / 2); await sleep(300); await page.keyboard.press('1'); await sleep(200); await page.keyboard.press('Enter'); }
  await sleep(8500);                  // claude paints the multi-turn conversation (banner scrolls off)
  await hold(32);

  await browser.close();
  console.log('FRAMES=' + n);
})().catch((e) => { console.error(e); process.exit(1); });
