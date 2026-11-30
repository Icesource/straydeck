/* Auxiliary sessions are views inside one Card, never Workbench/Card tabs. */
(() => {
  let owner = '', mainSid = '', selected = '', rows = [], sequence = 0, busy = false;
  let flight = null, followup = false;
  const modal = () => document.getElementById('termModal');
  const current = () => {
    const m = modal(), row = m && findRowForSid(m.dataset.sid);
    return row && row.agent === 'codex' && !row.deleted_at ? row : null;
  };
  async function request(body) {
    const r = await fetch(ORIGIN + '/api/fork-sessions', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
    });
    const value = await r.json();
    if (!r.ok) throw new Error(value.hint || value.error || '会话操作失败');
    return value;
  }
  function frame() {
    if (!selected || !modal()) return null;
    return modal().querySelector(`iframe[data-fork="${cssEsc(selected)}"]`);
  }
  function ensure() {
    const m = modal();
    if (!m) return;
    const bar = m.querySelector('.termidentity');
    if (!bar) return;
    let tabs = bar.querySelector('.fork-tabs');
    if (!tabs) {
      tabs = document.createElement('div'); tabs.className = 'fork-tabs';
      tabs.setAttribute('aria-label', '卡内会话');
      // Keep fork creation next to the session tabs; the Agent status remains
      // at the right edge while the conversation list scrolls independently.
      bar.insertBefore(tabs, bar.querySelector('.fork-create') || bar.querySelector('.term-agent'));
    }
    if (!m.querySelector('.fork-message')) {
      const panel = document.createElement('div'); panel.className = 'fork-message'; panel.hidden = true;
      m.querySelector('.termstack').appendChild(panel);
    }
    return tabs;
  }
  function revealSelected(list) {
    if (!list) return;
    const active = list.querySelector('.fork-tab.selected');
    if (!active) return;
    const view = list.getBoundingClientRect(), item = active.getBoundingClientRect();
    if (item.left < view.left) list.scrollLeft -= view.left - item.left;
    else if (item.right > view.right) list.scrollLeft += item.right - view.right;
  }
  window.addEventListener('resize', () => {
    const tabs = modal()?.querySelector('.fork-tabs');
    if (tabs && !tabs.hidden) revealSelected(tabs.querySelector('.fork-list'));
  });
  function present(focus = false) {
    const m = modal(), tabs = ensure(); if (!m || !tabs) return;
    m.querySelectorAll('iframe[data-fork]').forEach(f => f.classList.toggle('off', f.dataset.fork !== selected));
    const primary = m.querySelector(`iframe[data-sid="${cssEsc(mainSid)}"]:not([data-fork])`);
    if (primary) primary.classList.toggle('off', !!selected);
    m.dataset.fork = selected;
    const message = m.querySelector('.fork-message'); message.hidden = true;
    const row = rows.find(r => r.id === selected);
    if (selected && !frame()) {
      message.hidden = false; message.replaceChildren();
      const text = document.createElement('p'); text.textContent = row?.reason === 'user_ending' ? 'fork 正在结束，请重试' : (row?.reason || 'fork 尚未连接');
      const button = document.createElement('button'); button.className = 'btn';
      button.textContent = row?.reason === 'user_ending' ? '重试结束' : '继续会话';
      button.onclick = () => row?.reason === 'user_ending'
        ? command({action:'end',fork_id:selected}) : choose(selected);
      message.append(text, button);
    }
    const active = frame() || (!selected && primary);
    if (active && focus && rows.length) { refitTermFrame(active); focusTerm(active); }
    const link = m.querySelector('.ttnew'); if (link && active) link.href = active.src;
    // Marking replies currently belongs to the main Conversation. Never pair a
    // fork's rendered selection with the main transcript's source indices.
    const mark = m.querySelector('.term-mark-btn'); if (mark) mark.disabled = !!selected;
    const refresh = m.querySelector('.term-adapter-refresh'); if (refresh) refresh.disabled = !!selected;
    const priorScroll = tabs.querySelector('.fork-list')?.scrollLeft || 0;
    const priorSelection = tabs.dataset.renderedSelection;
    tabs.hidden = !owner || !rows.length || current()?.id !== owner || !!window.StrayDeliveryMap?.isActive();
    tabs.replaceChildren();
    if (!owner || !rows.length) { tabs.dataset.renderedSelection = ''; window.StrayWorkspace?.present(); return; }
    const list = document.createElement('div'); list.className = 'fork-list'; tabs.appendChild(list);
    const card = current();
    const mainPhase = (card && currentCardActivity(card)?.main_activity) || card?.agent_activity || '';
    const all = [{id: '', name: '主会话', phase: mainPhase}, ...rows];
    for (const item of all) {
      const line = document.createElement('div'); line.className = 'fork-tab';
      line.classList.toggle('selected', item.id === selected);
      const b = document.createElement('button'); b.className = 'fork-switch'; b.type = 'button';
      b.setAttribute('aria-pressed', String(item.id === selected));
      const state = {starting:'启动中', running:'运行中', done_unread:'有新回复', needs_user:'待输入', ended:'已结束', failed:'启动失败'}[item.phase] || '';
      const phase = item.phase === 'starting' ? 'running' : item.phase === 'needs_user' ? 'needs_you' : item.phase;
      b.innerHTML = `<span aria-hidden="true">${statusIcon(phase, 10)}</span><span class="fork-name">${esc(item.name)}</span>`;
      b.title = [item.name, state].filter(Boolean).join(' · ');
      line.dataset.phase = item.phase; b.onclick = () => choose(item.id); line.appendChild(b);
      if (item.id) {
        if (item.reason !== 'user_ending') {
          const rename = document.createElement('button'); rename.className = 'fork-action fork-rename';
          rename.type = 'button';
          rename.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 11.5 2.5 14l2.5-.5L12.8 5.7 10.3 3.2 3 11.5ZM9.8 3.7l1.5-1.5a1.3 1.3 0 0 1 1.8 0l.7.7a1.3 1.3 0 0 1 0 1.8l-1.5 1.5"/></svg>';
          rename.title = `重命名 ${item.name}`;
          rename.setAttribute('aria-label', rename.title); rename.onclick = () => renameFork(item);
          line.appendChild(rename);
        }
        const end = document.createElement('button'); end.className = 'fork-action fork-end';
        end.type = 'button';
        end.innerHTML = item.reason === 'user_ending'
          ? '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M13 8a5 5 0 1 1-1.4-3.5M13 2.5v3.2H9.8"/></svg>'
          : '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="m4 4 8 8M12 4l-8 8"/></svg>';
        end.title = item.reason === 'user_ending' ? `重试结束 ${item.name}` : `结束 ${item.name}`;
        end.setAttribute('aria-label', end.title); end.onclick = () => endFork(item);
        line.appendChild(end);
      }
      list.appendChild(line);
    }
    list.scrollLeft = priorScroll;
    const key = `${owner}:${selected}`;
    if (!tabs.hidden && priorSelection !== key) revealSelected(list);
    tabs.dataset.renderedSelection = tabs.hidden ? '' : key;
    window.StrayWorkspace?.present();
  }
  function mount(fid, url) {
    const m = modal(); if (!m) return;
    let f = m.querySelector(`iframe[data-fork="${cssEsc(fid)}"]`);
    if (!f) {
      f = document.createElement('iframe'); f.className = 'termframe'; f.dataset.sid = fid; f.dataset.fork = fid;
      m.querySelector('.termstack').appendChild(f);
      bindTermFrame(f, url, true);
    }
    present(true);
  }
  function adopt(value) {
    if (value.card_id !== owner) return;
    // Existing default labels predate the UI copy change. Custom names remain exact.
    rows = (value.sessions || []).map(r => ({...r, name:r.name.replace(/^分叉 (\d+)$/, 'fork $1')}));
    selected = rows.some(r => r.id === value.selected) ? value.selected : '';
    for (const row of rows) if (row.ended || row.connected === false) modal()?.querySelector(`iframe[data-fork="${cssEsc(row.id)}"]`)?.remove();
    present();
  }
  async function refresh() {
    if (flight) { followup = true; return flight; }
    const row = current();
    if (!row) { owner = ''; selected = ''; rows = []; present(); return; }
    const sid = modal().dataset.sid;
    if (owner !== row.id) { ++sequence; owner = row.id; mainSid = sid; selected = ''; rows = []; present(); }
    else mainSid = sid;
    const version = sequence, card = row.id;
    flight = (async () => {
      try {
        const value = await request({card_id: card});
        if (version !== sequence || current()?.id !== card || busy) return;
        adopt(value);
        if (selected && !frame() && !rows.find(r => r.id === selected)?.ended) {
          try {
            const attached = await request({card_id: card, fork_id: selected, action: 'attach'});
            if (version === sequence && current()?.id === card && attached.fork_id === selected) mount(selected, attached.url);
          } catch (_) { /* History stays visible; Continue is an explicit command. */ }
        }
      } catch (_) { /* Keep the last successful view on a failed refresh. */ }
    })();
    try { await flight; } finally { flight = null; if (followup) { followup = false; void refresh(); } }
  }
  async function command(body) {
    if (busy) return;
    const row = current(); if (!row) return;
    const card = row.id, version = ++sequence; busy = true;
    try {
      const value = await request({card_id: card, ...body});
      if (version !== sequence || current()?.id !== card) return;
      adopt(value);
      if (value.url && value.fork_id) mount(value.fork_id, value.url);
      else if (body.action === 'select') present(true);
      return value;
    } catch (error) { toast(error.message, 6000); }
    finally { busy = false; void refresh(); }
  }
  async function choose(fid) {
    const workspace = window.StrayWorkspace?.isActive(), card = current()?.id;
    window.StrayWorkspace?.deactivate();
    let value;
    if (workspace && fid === selected && (!selected || frame())) { present(true); }
    else if (fid === '' && selected) {
      selected = ''; present(true);
      value = await command({action: 'select', fork_id: ''});
    } else {
      value = await command({action: 'open', fork_id: fid});
    }
    // Switching a warm iframe does not fire its first-frame callback again.
    // Use the same paint/visibility guard as opening a Card from the rail.
    if (current()?.id === card && selected === fid) acknowledgeForegroundTerminalResult(activeTerminalFrame());
    return value;
  }
  const acknowledging = new Set();
  function acknowledge(f, visible) {
    const row = rows.find(r => r.id === selected), card = owner, version = sequence;
    if (!row || row.phase !== 'done_unread' || f !== frame()) return;
    const key = `${row.id}:${row.revision}`;
    requestAnimationFrame(() => requestAnimationFrame(async () => {
      if (document.hidden || !visible() || version !== sequence || current()?.id !== card
          || selected !== row.id || f !== frame() || acknowledging.has(key)) return;
      acknowledging.add(key);
      try {
        const value = await request({action:'acknowledge',card_id:card,fork_id:row.id,expected_revision:row.revision});
        if (version === sequence && current()?.id === card && selected === row.id) adopt(value);
      } catch (_) { /* Keep unread on failure; another foreground visit can retry. */ }
      finally { acknowledging.delete(key); }
    }));
  }
  function create() {
    const row = current(); if (!row) return;
    window.StrayWorkspace?.deactivate();
    return command({action: 'create', fork_id: selected, request_id: crypto.randomUUID(),
      conversation_id: row.current_conversation_id, generation: row.generation});
  }
  async function renameFork(item) {
    const value = await promptBox({title:'fork 名称', value:item.name, placeholder:item.name});
    if (value?.trim()) await command({action:'rename',fork_id:item.id,name:value.trim()});
  }
  async function endFork(item) {
    const value = await command({action:'end',fork_id:item.id});
    if (value) modal()?.querySelector(`iframe[data-fork="${cssEsc(item.id)}"]`)?.remove();
  }
  function activate(sid) {
    const row = current();
    if (!row || row.id !== owner) { ++sequence; selected = ''; owner = row?.id || ''; rows = []; }
    mainSid = sid; present(true); void refresh();
  }
  function error(f, message) { f.remove(); present(); toast(message); }
  window.StrayForkUI = {refresh, activate, create, choose, frame, present, error, acknowledge,
    ready: async f => {
      present(true);
      if (f.dataset.fork === selected) {
        await command({action:'refresh',fork_id:selected});
        acknowledgeForegroundTerminalResult(f);
      }
    },
    selected: () => selected,
    interrupt: fid => command({action:'interrupt',fork_id:fid})};
})();
