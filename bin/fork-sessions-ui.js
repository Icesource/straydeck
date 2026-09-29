/* Auxiliary sessions are views inside one Card, never Workbench/Card tabs. */
(() => {
  let owner = '', mainSid = '', selected = '', rows = [], sequence = 0, busy = false;
  let menu = null, menuTrigger = null;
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
      // The identity bar owns the spare horizontal space. Keep Card status and
      // fork creation fixed on the right while the conversation list scrolls.
      bar.insertBefore(tabs, bar.querySelector('.term-agent'));
    }
    if (!m.querySelector('.fork-message')) {
      const panel = document.createElement('div'); panel.className = 'fork-message'; panel.hidden = true;
      m.querySelector('.termstack').appendChild(panel);
    }
    return tabs;
  }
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
    tabs.hidden = !owner || !rows.length || current()?.id !== owner || !!window.StrayDeliveryMap?.isActive();
    tabs.replaceChildren();
    if (menu && (tabs.hidden || !rows.some(r => r.id === menu.dataset.fork))) dismissMenu();
    if (!owner || !rows.length) return;
    const label = document.createElement('span'); label.className = 'fork-caption'; label.textContent = '共享工作区'; tabs.appendChild(label);
    const list = document.createElement('div'); list.className = 'fork-list'; tabs.appendChild(list);
    const all = [{id: '', name: '主会话', phase: ''}, ...rows];
    for (const item of all) {
      const line = document.createElement('div'); line.className = 'fork-tab';
      line.classList.toggle('selected', item.id === selected);
      const b = document.createElement('button'); b.className = 'fork-switch'; b.type = 'button';
      b.setAttribute('aria-pressed', String(item.id === selected));
      const state = {starting:'启动中', running:'运行中', done_unread:'有新回复', needs_user:'待输入', ended:'已结束', failed:'启动失败'}[item.phase] || '';
      b.textContent = item.name; b.title = [item.name, state].filter(Boolean).join(' · ');
      line.dataset.phase = item.phase; b.onclick = () => choose(item.id); line.appendChild(b);
      if (item.id) {
        const more = document.createElement('button'); more.className = 'fork-more'; more.textContent = '⋯';
        more.type = 'button'; more.title = `${item.name} 操作`; more.setAttribute('aria-label', more.title);
        more.onclick = () => showMenu(item, more); line.appendChild(more);
      }
      list.appendChild(line);
    }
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
    if (fid === '' && selected) {
      selected = ''; present(true);
      return command({action: 'select', fork_id: ''});
    }
    return command({action: 'open', fork_id: fid});
  }
  function create() {
    const row = current(); if (!row) return;
    return command({action: 'create', fork_id: selected, request_id: crypto.randomUUID(),
      conversation_id: row.current_conversation_id, generation: row.generation});
  }
  function dismissMenu() { menu?.remove(); menu = null; menuTrigger = null; }
  document.addEventListener('pointerdown', event => {
    if (menu && !menu.contains(event.target) && event.target !== menuTrigger) dismissMenu();
  }, true);
  document.addEventListener('keydown', event => { if (event.key === 'Escape') dismissMenu(); });
  function showMenu(item, trigger) {
    if (menu?.dataset.fork === item.id) { dismissMenu(); return; }
    dismissMenu();
    menu = document.createElement('div'); menu.className = 'fork-menu'; menu.dataset.fork = item.id;
    menuTrigger = trigger;
    if (item.reason !== 'user_ending') {
      const rename = document.createElement('button'); rename.type = 'button'; rename.textContent = '重命名';
      rename.onclick = async () => {
        dismissMenu(); const value = await promptBox({title:'fork 名称', value:item.name, placeholder:item.name});
        if (value?.trim()) await command({action:'rename',fork_id:item.id,name:value.trim()});
      };
      menu.appendChild(rename);
    }
    const end = document.createElement('button'); end.type = 'button';
    end.textContent = item.reason === 'user_ending' ? '重试结束' : '结束会话';
    end.onclick = async () => {
      dismissMenu(); const value = await command({action:'end',fork_id:item.id});
      if (value) modal()?.querySelector(`iframe[data-fork="${cssEsc(item.id)}"]`)?.remove();
    };
    menu.appendChild(end); document.body.appendChild(menu);
    const anchor = trigger.getBoundingClientRect(), box = menu.getBoundingClientRect();
    menu.style.left = `${Math.max(8, Math.min(anchor.right - box.width, innerWidth - box.width - 8))}px`;
    menu.style.top = `${Math.max(8, Math.min(anchor.bottom + 5, innerHeight - box.height - 8))}px`;
  }
  function activate(sid) {
    const row = current();
    if (!row || row.id !== owner) { ++sequence; selected = ''; owner = row?.id || ''; rows = []; }
    mainSid = sid; present(true); void refresh();
  }
  function error(f, message) { f.remove(); present(); toast(message); }
  window.StrayForkUI = {refresh, activate, create, choose, frame, present, error,
    ready: f => { present(true); if (f.dataset.fork === selected) void command({action:'refresh',fork_id:selected}); },
    selected: () => selected,
    interrupt: fid => command({action:'interrupt',fork_id:fid})};
})();
