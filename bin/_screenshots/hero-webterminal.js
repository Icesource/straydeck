// Final webterminal clip: cockpit board → open a card's embedded terminal →
// the REAL resumed claude session (long enough that claude's welcome banner —
// which would print the maintainer's email — scrolls off on its own; no cover).
const { chromium } = require('playwright');
const fs = require('fs');

const TARGET = process.env.TARGET || 'http://127.0.0.1:9890/';
const SID = process.env.DEMO_SID || '';  // a REAL resumable session id (multi-turn)
const DIR = process.env.OUT_DIR || '/tmp/stray-hero/wframes';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  fs.rmSync(DIR, { recursive: true, force: true });
  fs.mkdirSync(DIR, { recursive: true });
  let n = 0;
  const browser = await chromium.launch({ headless: true });
  const page = await (await browser.newContext({
    viewport: { width: 1360, height: 840 }, deviceScaleFactor: 1,
  })).newPage();
  const shoot = async () => { await page.screenshot({ path: `${DIR}/f${String(n).padStart(4, '0')}.png` }); n++; };
  const hold = async (frames, gap = 80) => { for (let i = 0; i < frames; i++) { await shoot(); await sleep(gap); } };

  await page.goto(TARGET, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('.band', { timeout: 15000 });
  await page.addStyleTag({ content: `#lifecycle-banner{display:none !important;}` });
  await page.waitForTimeout(800);
  await page.evaluate(() => window.scrollTo(0, 0));

  // Beat 1 — the board.
  await hold(12);

  // Beat 2 — open the demo card's embedded terminal (modal + "Resuming…").
  await page.evaluate((s) => openTerminal({ stopPropagation() {} }, s), SID);
  await hold(12);

  // accept claude's folder-trust prompt (focus the iframe, then 1 + Enter)
  const g = await page.evaluate(() => {
    const f = document.querySelector('#termModal .termframe');
    if (!f) return null; const r = f.getBoundingClientRect();
    return { x: r.x, y: r.y, w: r.width, h: r.height };
  });
  if (g) {
    await page.mouse.click(g.x + g.w / 2, g.y + g.h / 2);
    await sleep(300); await page.keyboard.press('1');
    await sleep(200); await page.keyboard.press('Enter');
  }
  await sleep(8500);   // claude paints the 3-turn conversation (banner scrolls off)

  // Beat 3 — settle on the resumed session + resources panel + sub-card dock.
  await hold(34);

  await browser.close();
  console.log('FRAMES=' + n);
})().catch((e) => { console.error(e); process.exit(1); });
