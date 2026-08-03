'use strict';

/**
 * Read the complete xterm buffer regardless of renderer.
 *
 * Canvas terminals intentionally do not mirror rows into DOM text, so
 * `body.innerText()` is not evidence that terminal output is absent.  Keep the
 * fallback for the short interval before ttyd publishes `window.term`.
 */
async function terminalText(page) {
  return page.evaluate(() => {
    const term = window.term;
    const buffer = term?.buffer?.active;
    if (!buffer) return document.body?.innerText || '';
    const lines = [];
    for (let index = 0; index < buffer.length; index += 1) {
      lines.push(buffer.getLine(index)?.translateToString(true) || '');
    }
    return lines.join('\n');
  }).catch(() => '');
}

module.exports = { terminalText };
