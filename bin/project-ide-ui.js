/* Open a project in the current Card's checkout; the server owns the last choice. */
(function () {
  'use strict';
  let config = {}, owner = '', epoch = 0, detailEpoch = 0, dialog;
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const isOpen = () => !!dialog?.open;
  async function request(route, body) {
    const controller = new AbortController(), timer = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch((config.origin?.() || '') + route, {signal:controller.signal,
        ...(body ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)} : {})});
      const value = await response.json();
      if (!response.ok) throw new Error(value.hint || value.error || '请求失败');
      return value;
    } catch (error) {
      if (error.name === 'AbortError') throw new Error('请求超时，请重试');
      throw error;
    } finally { clearTimeout(timer); }
  }
  function close() { epoch++; detailEpoch++; dialog?.close(); }
  function present() {
    const next = config.current?.()?.id || '';
    if (next !== owner) { close(); owner = next; }
    const head = document.querySelector('#termModal .termhead'); if (!head) return;
    let entry = head.querySelector('.project-ide-entry');
    if (!owner) { entry?.remove(); return; }
    if (!entry) {
      entry = document.createElement('span'); entry.className = 'project-ide-entry';
      entry.innerHTML = '<button class="btn project-ide-open" title="在 IDEA 打开这张卡的项目">IDEA</button><button class="btn project-ide-choose" aria-label="选择 IDEA 项目" title="选择仓库或模块">⌄</button>';
      head.insertBefore(entry, head.querySelector('.tsp')?.nextSibling || null);
      entry.querySelector('.project-ide-open').onclick = () => choose(owner, undefined, true);
      entry.querySelector('.project-ide-choose').onclick = () => choose(owner);
    }
  }
  function shell() {
    if (dialog?.open) dialog.close();
    const element = document.createElement('dialog'); dialog = element;
    element.className = 'project-ide-dialog';
    element.setAttribute('aria-label', '在 IDEA 打开项目');
    element.innerHTML = '<header><div><small>INTELLIJ IDEA</small><h3>打开这张卡的项目</h3></div><button class="btn ide-close" aria-label="关闭项目选择">×</button></header><p class="ide-root"></p><div class="ide-content">正在读取项目…</div><p class="ide-error" role="alert"></p><footer><button class="btn ide-workspace">查看工作区</button><button class="btn ide-launch" disabled>在 IDEA 打开</button></footer>';
    element.querySelector('.ide-close').onclick = close;
    element.querySelector('.ide-workspace').onclick = () => { close(); window.StrayWorkspace?.open(owner); };
    element.addEventListener('click', e => {
      if (e.target !== element) return;
      const r = element.getBoundingClientRect();
      if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) close();
    });
    element.addEventListener('close', () => { element.remove(); if (dialog === element) dialog = null; });
    document.body.appendChild(element); element.showModal();
    return element;
  }
  async function choose(card, initial, quick = false) {
    const element = shell(), ticket = ++epoch;
    const error = text => { element.querySelector('.ide-error').textContent = text; };
    try {
      const model = await request('/api/workspace/projects?' + new URLSearchParams({card}));
      if (ticket !== epoch || !element.open) return;
      if (model.card_id !== card) throw new Error('卡片已改变，请重新选择');
      const projects = model.projects || [];
      const remembered = projects.find(p => p.path === model.selected);
      if (quick && (remembered || !model.selected && projects.length === 1)) {
        await launch(card, (remembered || projects[0]).path, element, ticket);
        return;
      }
      element.querySelector('.ide-root').textContent = model.root;
      element.querySelector('.ide-content').innerHTML = '<label for="ide-project">项目目录</label><input type="search" class="ide-search" aria-label="搜索仓库或模块" placeholder="搜索仓库或模块，如 duct-client"><select id="ide-project"></select><input class="ide-custom" aria-label="本卡内的相对目录" placeholder="例如 pandora-sar/duct-client" hidden><section class="ide-facts" aria-live="polite"></section>';
      const select = element.querySelector('select'), custom = element.querySelector('.ide-custom');
      const options = rows => '<option value="">选择仓库或模块…</option>' + rows.map(p => `<option value="${esc(p.path)}">${esc(p.path === '.' ? p.name + ' · 卡片根目录' : p.path)}</option>`).join('') + '<option value="$custom">其他已有目录…</option>';
      select.innerHTML = options(projects);
      const selected = initial || model.selected;
      if (selected) {
        select.value = projects.some(p => p.path === selected) ? selected : '$custom';
        custom.value = selected;
      } else if (projects.length === 1) select.value = projects[0].path;
      const currentPath = () => select.value === '$custom' ? custom.value.trim() : select.value;
      const update = () => {
        custom.hidden = select.value !== '$custom';
        void details(card, currentPath(), element, ticket);
      };
      select.onchange = update;
      element.querySelector('.ide-search').oninput = e => {
        const value = select.value, query = e.target.value.trim().toLowerCase();
        const rows = projects.filter(p => (p.path + ' ' + p.name).toLowerCase().includes(query));
        select.innerHTML = options(rows);
        if (rows.some(p => p.path === value)) select.value = value;
        else if (query && rows.length === 1) select.value = rows[0].path;
        update();
      };
      custom.oninput = () => { detailEpoch++; element.querySelector('.ide-launch').disabled = true; };
      custom.onchange = update;
      custom.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); update(); } };
      element.querySelector('.ide-launch').onclick = () => launch(card, currentPath(), element, ticket);
      if (model.selected && !remembered) error('上次打开的目录已不存在，请重新选择。');
      if (model.warnings?.length) error(model.warnings.join('\n'));
      update(); select.focus();
    } catch (failure) {
      if (ticket === epoch && element.open) {
        element.querySelector('.ide-content').textContent = '';
        error(failure.message);
      }
    }
  }
  async function details(card, path, element, ticket) {
    const version = ++detailEpoch, facts = element.querySelector('.ide-facts');
    const button = element.querySelector('.ide-launch'); button.disabled = true;
    facts.textContent = path ? '正在读取分支和最近提交…' : '选择要打开的项目。';
    if (!path) return;
    try {
      const value = await request('/api/workspace/project?' + new URLSearchParams({card, path}));
      if (ticket !== epoch || version !== detailEpoch || !element.open) return;
      if (value.card_id !== card || value.path !== path) throw new Error('项目已改变，请重新选择');
      facts.innerHTML = `<dl><dt>打开目录</dt><dd>${esc(value.absolute_path)}</dd><dt>Git 仓库</dt><dd>${esc(value.repository || '此目录不属于 Git 仓库')}</dd>${value.repository ? `<dt>当前分支</dt><dd>${esc(value.branch || 'detached HEAD')}</dd>` : ''}</dl>`;
      if (value.commit) {
        facts.insertAdjacentHTML('beforeend', `<div class="ide-commit"><span>最近修改此目录</span><button class="btn ide-copy" title="复制完整提交号，在 IDEA Git Log 中按哈希定位">${esc(value.commit.sha.slice(0,10))} ⧉</button><p>${esc(value.commit.subject)}</p></div>`);
        facts.querySelector('.ide-copy').onclick = async e => {
          try { await navigator.clipboard.writeText(value.commit.sha); e.target.textContent = '已复制'; }
          catch (_) {
            const input = document.createElement('input'); input.value = value.commit.sha; input.readOnly = true;
            facts.appendChild(input); input.select();
          }
        };
      } else if (value.repository) facts.insertAdjacentHTML('beforeend', '<p>这个目录还没有提交记录。</p>');
      button.disabled = false;
    } catch (error) {
      if (ticket === epoch && version === detailEpoch && element.open) facts.textContent = error.message;
    }
  }
  async function launch(card, path, element, ticket) {
    const button = element.querySelector('.ide-launch'); button.disabled = true; button.textContent = '正在打开…';
    try {
      await request('/api/workspace/open-idea', {card, path});
      if (ticket !== epoch || !element.open) return;
      close(); config.notify?.('已请求 IDEA 打开项目');
    } catch (error) {
      if (ticket !== epoch || !element.open) return;
      element.querySelector('.ide-error').textContent = error.message;
      button.disabled = false; button.textContent = '重试打开';
      button.onclick = () => launch(card, path, element, ticket);
    }
  }
  // A chooser's Esc dismisses only the chooser, including from the workspace tab.
  window.addEventListener('keydown', e => {
    if (isOpen() && e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); close(); }
  }, true);
  window.StrayProjectIDE = {configure:value => {config=value;}, present, choose, isOpen};
})();
