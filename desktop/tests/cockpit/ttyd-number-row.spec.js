const { test, expect } = require('@playwright/test');
const path = require('path');
const fs = require('fs');

const GUARD = fs.readFileSync(
  path.resolve(__dirname, '../../../bin/ttyd-number-row-guard.js'),
  'utf8',
);

async function mountGuard(page) {
  await page.setContent('<textarea class="xterm-helper-textarea"></textarea>');
  await page.evaluate(() => {
    window.__TERM_INPUT = [];
    window.__DOWNSTREAM = [];
    window.term = {
      input(text, wasUserInput) {
        window.__TERM_INPUT.push([text, wasUserInput]);
      },
    };
    document.querySelector('textarea').addEventListener('keydown', event => {
      window.__DOWNSTREAM.push(event.key);
    });
  });
  await page.addScriptTag({ content: GUARD });
}

async function pressSynthetic(page, init) {
  return page.evaluate(options => {
    const textarea = document.querySelector('textarea');
    textarea.focus();
    const event = new KeyboardEvent('keydown', {
      bubbles: true,
      cancelable: true,
      ...options,
    });
    textarea.dispatchEvent(event);
    return {
      prevented: event.defaultPrevented,
      sent: window.__TERM_INPUT.slice(),
      downstream: window.__DOWNSTREAM.slice(),
    };
  }, init);
}

async function insertSynthetic(page, init) {
  return page.evaluate(options => {
    const textarea = document.querySelector('textarea');
    textarea.focus();
    const event = new InputEvent('input', {
      bubbles: true,
      cancelable: false,
      inputType: 'insertText',
      ...options,
    });
    textarea.dispatchEvent(event);
    return {
      sent: window.__TERM_INPUT.slice(),
      downstream: window.__DOWNSTREAM.slice(),
    };
  }, init);
}

test('physical number-row digits bypass xterm exactly once', async ({ page }) => {
  await mountGuard(page);
  expect(await pressSynthetic(page, { code: 'Digit5', key: '5' })).toEqual({
    prevented: true,
    sent: [['5', true]],
    downstream: [],
  });
});

test('Shift+number-row sends the produced symbol exactly once', async ({ page }) => {
  await mountGuard(page);
  expect(await pressSynthetic(page, {
    code: 'Digit5',
    key: '%',
    shiftKey: true,
  })).toEqual({
    prevented: true,
    sent: [['%', true]],
    downstream: [],
  });
});

test('IME-style ASCII insertText fallback sends a number-row symbol once', async ({ page }) => {
  await mountGuard(page);
  expect(await insertSynthetic(page, { data: '%' })).toEqual({
    sent: [['%', true]],
    downstream: [],
  });
});

test('same-turn keydown and insertText are de-duplicated', async ({ page }) => {
  await mountGuard(page);
  const result = await page.evaluate(() => {
    const textarea = document.querySelector('textarea');
    textarea.focus();
    textarea.dispatchEvent(new KeyboardEvent('keydown', {
      bubbles: true,
      cancelable: true,
      code: 'Digit5',
      key: '%',
      shiftKey: true,
    }));
    textarea.dispatchEvent(new InputEvent('input', {
      bubbles: true,
      inputType: 'insertText',
      data: '%',
    }));
    return {
      sent: window.__TERM_INPUT.slice(),
      downstream: window.__DOWNSTREAM.slice(),
    };
  });
  expect(result).toEqual({
    sent: [['%', true]],
    downstream: [],
  });
});

test('ASCII input fallback never takes Space or ordinary letters', async ({ page }) => {
  await mountGuard(page);
  await insertSynthetic(page, { data: ' ' });
  await insertSynthetic(page, { data: 'a' });
  expect(await page.evaluate(() => window.__TERM_INPUT)).toEqual([]);
});

test('IME, global shortcuts, control chords and non-number keys keep their owner', async ({ page }) => {
  await mountGuard(page);
  for (const input of [
    { code: 'Digit1', key: '1', isComposing: true },
    { code: 'Digit1', key: '¡', altKey: true },
    { code: 'Digit1', key: '1', ctrlKey: true },
    { code: 'Digit1', key: '1', metaKey: true },
    { code: 'Space', key: ' ' },
  ]) {
    const result = await pressSynthetic(page, input);
    expect(result.prevented).toBe(false);
  }
  expect(await page.evaluate(() => window.__TERM_INPUT)).toEqual([]);
  expect(await page.evaluate(() => window.__DOWNSTREAM)).toEqual([
    '1', '¡', '1', '1', ' ',
  ]);
});
