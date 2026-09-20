(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.StrayWorkset = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  const route = row => row && (row.current_session_id || row.session || (row.sessions || [])[0] || row.origin_session) || '';

  // One projection for the rail and island: durable tabs select whole families.
  // Chat stays a typed session; activity never determines navigation order.
  function project(rows, workbench, { chatSid = '', resolveRow } = {}) {
    const byId = new Map(), bySid = new Map();
    for (const row of rows || []) {
      if (row.id) byId.set(row.id, row);
      for (const sid of [route(row), row.origin_session, ...(row.sessions || [])]) if (sid) bySid.set(sid, row);
    }
    const tabs = new Map((workbench.tabs || []).map(tab => [tab.sid, tab]));
    for (const tab of tabs.values()) {
      const row = byId.get(tab.card_id) || bySid.get(tab.origin_sid);
      if (row) bySid.set(tab.sid, row);
    }
    const find = sid => bySid.get(sid) || (resolveRow && resolveRow(sid));
    const parent = row => row.parent_id ? byId.get(row.parent_id) : bySid.get(row.parent_session_id);
    const key = row => row.id || route(row);
    const eligible = row => row && !row.deleted_at && row.work_state !== 'archived' && row.band !== 'archived';
    const entries = [], seen = new Set(), focusKeys = new Set(), focusViewKeys = new Set(), ranks = new Map();
    const sids = [...new Set([...(workbench.sids || []), workbench.active].filter(Boolean))];
    for (const [index, sid] of sids.entries()) {
      if (sid === chatSid || (tabs.get(sid) || {}).kind === 'chat') {
        const identity = 'chat:' + sid;
        focusViewKeys.add(identity);
        if (!seen.has(identity)) { seen.add(identity); entries.push({ kind: 'chat', sid }); }
        continue;
      }
      const row = find(sid);
      if (!eligible(row)) continue;
      const id = key(row);
      focusKeys.add(id); focusViewKeys.add(id);
      if (!ranks.has(id)) ranks.set(id, index);
      let root = row;
      const visited = new Set();
      while (root && (root.parent_id || root.parent_session_id)) {
        if (visited.has(root)) { root = null; break; }
        visited.add(root); root = parent(root);
      }
      if (!eligible(root) || seen.has(key(root))) continue;
      seen.add(key(root));
      entries.push({ kind: 'family', family: { root, kids: [] } });
    }
    for (const entry of entries) {
      if (entry.kind !== 'family') continue;
      entry.family.kids = (rows || []).filter(row => {
        const owner = parent(row);
        return eligible(row) && owner && key(owner) === key(entry.family.root);
      })
        .sort((a, b) => (ranks.get(key(a)) ?? Infinity) - (ranks.get(key(b)) ?? Infinity)
          || String(key(a)).localeCompare(String(key(b))));
    }
    const activeRow = find(workbench.active);
    return { entries, focusKeys, focusViewKeys,
      activeKey: activeRow ? key(activeRow) : 'chat:' + (workbench.active || '') };
  }
  return { project, route };
});
