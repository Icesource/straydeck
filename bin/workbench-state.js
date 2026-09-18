(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.StrayWorkbenchState = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const unique = values => [...new Set((values || []).filter(Boolean).map(String))];
  const clone = value => JSON.parse(JSON.stringify(value));
  const defaultReader = () => ({ open: [], active: null, mode: 'hidden', ratio: 0.52 });
  const RESOURCE_TYPE_ORDER = Object.freeze(['mr', 'pr', 'issue', 'cr', 'ci', 'deployment', 'doc', 'other']);
  const SETTLED_RESOURCE_STATUSES = Object.freeze([
    'merged', 'closed', 'wontfix', 'released', 'stale', 'live',
  ]);

  function resourceObjectType(resource) {
    if (!resource || resource.type !== 'url') return '';
    const type = String(resource.resource_type || 'other').toLowerCase();
    return RESOURCE_TYPE_ORDER.includes(type) ? type : 'other';
  }

  function activeResourcesFirst(resources) {
    const active = [], settled = [];
    for (const resource of resources || []) {
      const status = String(resource && resource.status || '').toLowerCase();
      (SETTLED_RESOURCE_STATUSES.includes(status) ? settled : active).push(resource);
    }
    return [...active, ...settled];
  }

  function buildResourceRailModel(resources) {
    const items = Array.isArray(resources) ? resources.filter(Boolean) : [];
    const remote = items.filter(item => item.type === 'url');
    const localMaterials = items.filter(item => item.type === 'file');
    return {
      externalGroups: RESOURCE_TYPE_ORDER.map(type => ({
        type,
        items: activeResourcesFirst(remote.filter(item => resourceObjectType(item) === type)),
      })).filter(group => group.items.length),
      localMaterials,
      localSearchEnabled: localMaterials.length > 20,
      codeChanges: items.filter(item => item.type === 'diff' || item.type === 'commits'),
    };
  }

  function matchesResourceQuery(resource, query) {
    const needle = String(query || '').trim().toLowerCase();
    if (!needle) return true;
    return [
      resource && resource.title,
      resource && resource.raw_title,
      resource && resource.locator,
      resource && resource.subtitle,
      resource && resource.summary,
    ].filter(Boolean).join(' ').toLowerCase().includes(needle);
  }

  function normalizeReader(input) {
    const state = input || {};
    const open = unique(state.open);
    const active = open.includes(state.active) ? state.active : (open[0] || null);
    const mode = ['hidden', 'split', 'focus'].includes(state.mode) ? state.mode : 'split';
    const ratio = Number.isFinite(Number(state.ratio))
      ? Math.max(0.2, Math.min(0.8, Number(state.ratio))) : 0.52;
    return { open, active, mode, ratio };
  }

  class WorkbenchStateKernel {
    constructor(options) {
      this.options = options || {};
      this.state = {
        revision: 0,
        tabs: { sids: [], active: '' },
        terminals: {},
        readers: {},
      };
      this._epochs = new Map();
      this._queues = new Map();
      this._listeners = new Set();
      this._recentTerminalKeys = [];
      // Survives a page reload from the perspective of the native shell: a new
      // document starts above request ids issued by the previous document.
      this._requestId = Date.now() * 1000;
    }

    subscribe(listener) {
      this._listeners.add(listener);
      return () => this._listeners.delete(listener);
    }

    _emit(event) {
      this.state.revision += 1;
      for (const listener of this._listeners) listener(event, this.state);
      return true;
    }

    dispatch(event) {
      if (!event || !event.type) return false;
      const tabs = this.state.tabs;
      switch (event.type) {
        case 'TABS_REPLACE': {
          // Durable tabs are user layout; transport limits must not evict them.
          tabs.sids = unique(event.sids);
          tabs.active = tabs.sids.includes(event.active)
            ? String(event.active) : (tabs.sids.at(-1) || '');
          break;
        }
        case 'TAB_OPEN': {
          const sid = String(event.sid || '');
          if (!sid) return false;
          tabs.sids = unique([...tabs.sids, sid]);
          if (event.activate !== false) tabs.active = sid;
          break;
        }
        case 'TAB_ACTIVATE': {
          const sid = String(event.sid || '');
          if (!sid) return false;
          if (event.remember !== false) tabs.sids = unique([...tabs.sids, sid]);
          tabs.active = sid;
          break;
        }
        case 'TAB_CLOSE': {
          const sid = String(event.sid || '');
          const at = tabs.sids.indexOf(sid);
          tabs.sids = tabs.sids.filter(value => value !== sid);
          if (tabs.active === sid) tabs.active = tabs.sids[Math.max(0, at - 1)] || tabs.sids[0] || '';
          delete this.state.terminals[sid];
          break;
        }
        case 'TERMINAL_PHASE': {
          const sid = String(event.sid || '');
          if (!sid) return false;
          this.state.terminals[sid] = {
            ...(this.state.terminals[sid] || {}),
            phase: event.phase || 'idle',
            url: event.url || '',
            error: event.error || '',
          };
          break;
        }
        case 'READER_RESTORE': {
          const card = String(event.card || '');
          if (!card) return false;
          this.state.readers[card] = normalizeReader(event.state);
          break;
        }
        case 'READER_OPEN': {
          const card = String(event.card || ''), rid = String(event.rid || '');
          if (!card || !rid) return false;
          const state = this.reader(card);
          state.open = unique([...state.open, rid]);
          state.active = rid;
          state.mode = event.mode || (state.mode === 'hidden' ? 'split' : state.mode);
          break;
        }
        case 'READER_CLOSE': {
          const card = String(event.card || ''), rid = String(event.rid || '');
          if (!card || !rid) return false;
          const state = this.reader(card), at = state.open.indexOf(rid);
          state.open = state.open.filter(value => value !== rid);
          if (state.active === rid) state.active = state.open[Math.max(0, at - 1)] || state.open[0] || null;
          if (!state.active) state.mode = 'hidden';
          break;
        }
        case 'READER_MODE': {
          const card = String(event.card || '');
          if (!card) return false;
          this.reader(card).mode = ['hidden', 'split', 'focus'].includes(event.mode) ? event.mode : 'split';
          break;
        }
        case 'READER_RATIO': {
          const card = String(event.card || '');
          if (!card) return false;
          this.reader(card).ratio = normalizeReader({ ...this.reader(card), ratio: event.ratio }).ratio;
          break;
        }
        default:
          return false;
      }
      return this._emit(event);
    }

    tabs() {
      return this.state.tabs;
    }

    rememberTerminal(key) {
      this._recentTerminalKeys = unique([key, ...this._recentTerminalKeys]).slice(0, 2);
    }

    terminalShortcutTarget(action, views, current) {
      if (views.length < 2) return null;
      if (action === 'recent') {
        const previous = this._recentTerminalKeys.find(key => key !== current && views.some(view => view.key === key));
        if (previous) return views.find(view => view.key === previous);
      }
      const index = views.findIndex(view => view.key === current);
      if (index < 0) return views[action === 'next' ? 0 : views.length - 1];
      const step = action === 'next' ? 1 : -1;
      return views[(index + step + views.length) % views.length];
    }

    reader(card) {
      if (!card) return defaultReader();
      return this.state.readers[card] || (this.state.readers[card] = defaultReader());
    }

    readerSnapshot(card) {
      return clone(this.reader(card));
    }

    begin(scope, owner) {
      const key = String(scope) + ':' + String(owner || 'global');
      const sequence = (this._epochs.get(key) || 0) + 1;
      this._epochs.set(key, sequence);
      return { key, sequence, requestId: ++this._requestId };
    }

    invalidate(scope, owner) {
      return this.begin(scope, owner);
    }

    isCurrent(token) {
      return !!token && this._epochs.get(token.key) === token.sequence;
    }

    commit(token, event) {
      return this.isCurrent(token) ? this.dispatch(event) : false;
    }

    enqueue(key, operation) {
      const queueKey = String(key || 'default');
      const previous = this._queues.get(queueKey) || Promise.resolve();
      const next = previous.catch(() => null).then(operation);
      const settled = next.catch(() => null);
      this._queues.set(queueKey, settled);
      return settled;
    }

    queued(key) {
      return this._queues.get(String(key || 'default')) || Promise.resolve();
    }
  }

  return {
    WorkbenchStateKernel,
    normalizeReader,
    RESOURCE_TYPE_ORDER,
    buildResourceRailModel,
    matchesResourceQuery,
  };
});
