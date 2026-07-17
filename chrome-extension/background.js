const VIEWER_KEY = 'viewerWindowId';
const BOUNDS_KEY = 'viewerBounds';
const DEFAULT_BOUNDS = { width: 1180, height: 820 };

async function syncAlibabaCookies() {
  const cookies = await chrome.cookies.getAll({ domain: 'alibaba-inc.com' });
  await fetch('http://127.0.0.1:9876/api/browser-cookies', {
    method: 'POST', headers: { 'Content-Type': 'text/plain' },
    body: JSON.stringify({ action: 'store', cookies }),
  });
  return cookies.length;
}

function isTrustedStraySender(sender) {
  try {
    const url = new URL(sender && sender.url || '');
    return url.protocol === 'http:' && url.port === '9876';
  } catch (_) {
    return false;
  }
}

function resourceUrl(raw) {
  try {
    const url = new URL(String(raw || ''));
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.href : '';
  } catch (_) {
    return '';
  }
}

async function storedViewer() {
  const state = await chrome.storage.local.get([VIEWER_KEY, BOUNDS_KEY]);
  return {
    id: Number.isInteger(state[VIEWER_KEY]) ? state[VIEWER_KEY] : null,
    bounds: state[BOUNDS_KEY] || DEFAULT_BOUNDS,
  };
}

async function existingWindow(id) {
  if (!Number.isInteger(id)) return null;
  try {
    return await chrome.windows.get(id);
  } catch (_) {
    return null;
  }
}

async function openResource(url) {
  const state = await storedViewer();
  const win = await existingWindow(state.id);
  if (win) {
    const tabs = await chrome.tabs.query({ windowId: win.id });
    const tab = tabs[0];
    if (tab) await chrome.tabs.update(tab.id, { url, active: true });
    await chrome.windows.update(win.id, { focused: true });
    return { windowId: win.id, reused: true };
  }

  const bounds = state.bounds || DEFAULT_BOUNDS;
  const options = {
    url,
    type: 'popup',
    focused: true,
    width: Math.max(720, Number(bounds.width) || DEFAULT_BOUNDS.width),
    height: Math.max(560, Number(bounds.height) || DEFAULT_BOUNDS.height),
  };
  if (Number.isFinite(bounds.left)) options.left = bounds.left;
  if (Number.isFinite(bounds.top)) options.top = bounds.top;
  const created = await chrome.windows.create(options);
  await chrome.storage.local.set({ [VIEWER_KEY]: created.id });
  return { windowId: created.id, reused: false };
}

chrome.runtime.onMessageExternal.addListener((message, sender, sendResponse) => {
  if (!isTrustedStraySender(sender)) {
    sendResponse({ ok: false, error: 'untrusted Stray origin' });
    return false;
  }
  if (message && message.type === 'stray-companion-ping') {
    sendResponse({ ok: true, version: chrome.runtime.getManifest().version });
    return false;
  }
  if (!message || message.type !== 'stray-companion-open') return false;
  const url = resourceUrl(message.url);
  if (!url) {
    sendResponse({ ok: false, error: 'invalid resource URL' });
    return false;
  }
  openResource(url).then(
    result => sendResponse({ ok: true, ...result }),
    error => sendResponse({ ok: false, error: String(error && error.message || error) }),
  );
  return true;
});

chrome.windows.onBoundsChanged.addListener(async win => {
  const state = await storedViewer();
  if (win.id !== state.id) return;
  const bounds = { width: win.width, height: win.height, left: win.left, top: win.top };
  await chrome.storage.local.set({ [BOUNDS_KEY]: bounds });
});

chrome.windows.onRemoved.addListener(async windowId => {
  const state = await storedViewer();
  if (windowId === state.id) await chrome.storage.local.remove(VIEWER_KEY);
});

chrome.action.onClicked.addListener(async () => {
  try { await syncAlibabaCookies(); } catch (_) {}
  const state = await storedViewer();
  const win = await existingWindow(state.id);
  if (win) await chrome.windows.update(win.id, { focused: true });
});

chrome.runtime.onInstalled.addListener(() => { syncAlibabaCookies().catch(() => {}); chrome.alarms.create('stray-cookie-sync', { periodInMinutes: 1 }); });
chrome.runtime.onStartup.addListener(() => { syncAlibabaCookies().catch(() => {}); chrome.alarms.create('stray-cookie-sync', { periodInMinutes: 1 }); });
chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === 'stray-cookie-sync') syncAlibabaCookies().catch(() => {}); });
chrome.cookies.onChanged.addListener(info => { if ((info.cookie.domain || '').endsWith('alibaba-inc.com')) syncAlibabaCookies().catch(() => {}); });
