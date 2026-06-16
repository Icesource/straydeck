// Hero screencast capture for docs/assets/hero.gif.
//
// Drives the (English mock) cockpit and writes PNG frames; ImageMagick
// assembles them into the gif afterwards (no ffmpeg — see README.md "Hero GIF").
//
//   TARGET   dashboard URL   (default http://127.0.0.1:9890/)
//   OUT_DIR  frame output    (default /tmp/stray-hero/frames)
//
// Narrative: triage board (HUD "Waiting on you N") → open one waiting card to
// its full detail (summary, blocker, tasks, MR/issue resources, in-card
// actions) → scroll the running/idle bands → "by project" view → settle.
const { chromium } = require('playwright');
const fs = require('fs');

const TARGET = process.env.TARGET || 'http://127.0.0.1:9890/';
const DIR = process.env.OUT_DIR || '/tmp/stray-hero/frames';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  fs.rmSync(DIR, { recursive: true, force: true });
  fs.mkdirSync(DIR, { recursive: true });
  let n = 0;
  const browser = await chromium.launch({ headless: true });
  const page = await (await browser.newContext({
    viewport: { width: 1280, height: 860 }, deviceScaleFactor: 1,
  })).newPage();

  const shoot = async () => { await page.screenshot({ path: `${DIR}/f${String(n).padStart(4, '0')}.png` }); n++; };
  const hold = async (frames, gap = 80) => { for (let i = 0; i < frames; i++) { await shoot(); await sleep(gap); } };
  const scroll = async (px, steps = 14) => { for (let i = 0; i < steps; i++) { await page.evaluate((d) => window.scrollBy(0, d), px / steps); await shoot(); await sleep(26); } };

  await page.goto(TARGET, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.band', { timeout: 15000 });
  await page.addStyleTag({ content: `#lifecycle-banner{display:none !important;}` });
  await page.waitForTimeout(500);
  await page.evaluate(() => window.scrollTo(0, 0));

  // Beat 1 — the triage board (HUD "Waiting on you 2", bands).
  await hold(18);

  // Beat 2 — open the Apple Pay card → rich detail (summary, blockers, tasks).
  const rows = page.locator('.band[data-band="needs_you"] .row');
  const cnt = await rows.count();
  let target = rows.first();
  for (let i = 0; i < cnt; i++) {
    if (/Apple Pay integration/.test(await rows.nth(i).innerText())) { target = rows.nth(i); break; }
  }
  await target.scrollIntoViewIfNeeded();
  await shoot();
  await target.click();
  await sleep(150);
  await hold(14);

  // Beat 3 — scroll down to dwell on EXTERNAL RESOURCES (MR/issue chips).
  await scroll(300, 16);
  await hold(16);

  // Beat 4 — scroll to the nested sub-cards; expand one (its Merge button).
  await scroll(230, 12);
  await hold(8);
  const exp = page.locator('.subcards .sr-exp').first();
  if (await exp.count()) { await exp.click(); await sleep(150); }
  await hold(20);

  // Beat 5 — "By project" view (breadth across workspaces).
  await page.evaluate(() => window.scrollTo(0, 0));
  await shoot();
  await page.locator('#viewtog button[data-v="project"]').click();
  await sleep(150);
  await hold(22);

  // Beat 6 — back to attention; settle.
  await page.locator('#viewtog button[data-v="attention"]').click();
  await sleep(150);
  await hold(14);

  await browser.close();
  console.log('FRAMES=' + n + ' -> ' + DIR);
})().catch((e) => { console.error(e); process.exit(1); });
