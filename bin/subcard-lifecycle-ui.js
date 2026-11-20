/* Sub-card actions and on-demand family archives; lifecycle remains serve-owned. */
(function () {
  'use strict';
  let config = {}, currentDialog;
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const text = (zh, en) => config.english?.() ? en : zh;

  async function request(route, body) {
    const controller = new AbortController(), timer = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch((config.origin?.() || '') + route, {
        signal: controller.signal,
        ...(body ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)} : {}),
      });
      const result = await response.json();
      if (!response.ok) {
        if (result.committed) await config.changed?.();
        throw new Error(result.hint || result.detail || result.error || text('操作失败，请重试', 'Action failed. Please retry.'));
      }
      return result;
    } catch (error) {
      if (error.name === 'AbortError') throw new Error(text('请求超时，请重试', 'Request timed out. Please retry.'));
      throw error;
    } finally { clearTimeout(timer); }
  }

  function shell(event, title, subtitle) {
    event?.preventDefault(); event?.stopPropagation();
    currentDialog?.close();
    const trigger = event?.currentTarget, dialog = document.createElement('dialog');
    currentDialog = dialog;
    dialog.className = 'context-source-picker subcard-dialog';
    dialog.setAttribute('aria-labelledby', 'subcard-dialog-title');
    dialog.innerHTML = `<h3 id="subcard-dialog-title">${esc(title)}</h3><p>${esc(subtitle)}</p><div class="subcard-dialog-body"></div><p class="subcard-dialog-error" role="status"></p><button class="btn subcard-dialog-dismiss">${text('关闭', 'Close')}</button>`;
    dialog.querySelector('.subcard-dialog-dismiss').onclick = () => dialog.close();
    dialog.addEventListener('click', e => {
      if (e.target !== dialog) return;
      const r = dialog.getBoundingClientRect();
      if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) dialog.close();
    });
    dialog.addEventListener('close', () => {
      dialog.remove();
      if (currentDialog === dialog) {
        currentDialog = null;
        if (trigger?.isConnected) trigger.focus();
      }
    }, {once:true});
    document.body.appendChild(dialog);
    dialog.showModal();
    return dialog;
  }

  function choose(event, sid, id, name) {
    const dialog = shell(event, text('收起子卡', 'Put away sub-card'), name);
    dialog.querySelector('.subcard-dialog-dismiss').textContent = text('取消', 'Cancel');
    const body = dialog.querySelector('.subcard-dialog-body');
    body.innerHTML = `<div class="subcard-action-options"><button class="subcard-archive"><strong>${text('归档', 'Archive')}</strong><span>${text('停止 Agent，保留对话和工作目录。可从父卡查找并恢复。', 'Stop the Agent and keep history and files. Find and restore it from its parent.')}</span></button><button class="subcard-delete"><strong>${text('删除', 'Delete')}</strong><span>${text('删除子卡及工作目录，无法恢复。', 'Delete the sub-card and its working directory permanently.')}</span></button></div>`;
    const archive = body.querySelector('.subcard-archive'), remove = body.querySelector('.subcard-delete');
    archive.disabled = !id;
    archive.onclick = async () => {
      archive.disabled = remove.disabled = true;
      dialog.querySelector('.subcard-dialog-error').textContent = text('正在归档…', 'Archiving…');
      try {
        await request('/api/archive', {id, event_id:config.eventId('archive', id)});
        await config.changed?.();
        config.notify?.(text('已归档，可从父卡的「已归档子卡」恢复', 'Archived. Restore it from the parent’s archived sub-cards.'));
        dialog.close();
      } catch (error) {
        if (!dialog.open) return;
        dialog.querySelector('.subcard-dialog-error').textContent = error.message;
        archive.disabled = remove.disabled = false;
      }
    };
    remove.onclick = () => { dialog.close(); config.remove?.(sid, id, name); };
  }

  async function history(event, parent, name) {
    const dialog = shell(event, text('已归档子卡', 'Archived sub-cards'), name);
    const body = dialog.querySelector('.subcard-dialog-body');
    const error = dialog.querySelector('.subcard-dialog-error');
    const load = async () => {
      body.textContent = text('正在读取…', 'Loading…'); error.textContent = '';
      try {
        const result = await request('/api/subtasks?' + new URLSearchParams({parent, work_state:'archived'}));
        if (!dialog.open) return;
        // An older server may ignore the new filter. Never show live children
        // as archived or offer a restore command for an unrelated family.
        if (result.parent !== parent || !Array.isArray(result.subcards) || result.subcards.some(c => c.parent_id !== parent || c.work_state !== 'archived')) {
          throw new Error(text('服务尚未支持子卡归档查询，请重启 Stray 后重试', 'Restart Stray to enable archived sub-card history.'));
        }
        let rows = result.subcards;
        const restoring = new Set();
        body.innerHTML = `<input type="search" class="subcard-archive-search" aria-label="${text('搜索已归档子卡', 'Search archived sub-cards')}" placeholder="${text('搜索子卡名称', 'Search by name')}"><div class="subcard-archive-list"></div>`;
        const input = body.querySelector('input'), list = body.querySelector('.subcard-archive-list');
        const render = () => {
          const query = input.value.trim().toLowerCase();
          const matches = rows.filter(c => (c.name || '').toLowerCase().includes(query));
          list.replaceChildren();
          if (!matches.length) {
            list.textContent = rows.length ? text('没有匹配的子卡', 'No matching sub-cards') : text('暂无已归档子卡', 'No archived sub-cards');
          }
          for (const card of matches) {
            const row = document.createElement('div'); row.className = 'subcard-archive-row';
            row.dataset.cardId = card.id;
            const date = Date.parse(card.archived_at);
            const label = Number.isFinite(date) ? text('归档于 ', 'Archived ') + new Date(date).toLocaleDateString(config.english?.() ? 'en' : 'zh-CN') : text('已归档', 'Archived');
            row.innerHTML = `<span class="subcard-archive-copy"><strong>${esc(card.name || card.id)}</strong><small>${esc(label)}</small></span><button class="btn subcard-restore">${text('恢复', 'Restore')}</button>`;
            const restore = row.querySelector('.subcard-restore');
            restore.disabled = restoring.has(card.id);
            restore.onclick = async () => {
              if (restoring.has(card.id)) return;
              restoring.add(card.id);
              restore.disabled = true; error.textContent = '';
              try {
                await request('/api/unarchive', {id:card.id, event_id:config.eventId('restore', card.id)});
                await config.changed?.();
                config.notify?.(text('已恢复到原父卡下：', 'Restored under its parent: ') + (card.name || card.id));
                if (!dialog.open) return;
                rows = rows.filter(c => c.id !== card.id);
              } catch (failure) {
                if (!dialog.open) return;
                error.textContent = failure.message;
              } finally {
                restoring.delete(card.id);
                if (dialog.open) render();
              }
            };
            list.appendChild(row);
          }
        };
        input.oninput = render; render();
      } catch (failure) {
        if (!dialog.open) return;
        error.textContent = failure.message;
        body.innerHTML = `<button class="btn subcard-archive-retry">${text('重试', 'Retry')}</button>`;
        body.querySelector('button').onclick = load;
      }
    };
    await load();
  }

  window.StraySubcardLifecycle = {configure: value => { config = value; }, choose, history};
})();
