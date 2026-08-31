(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.StrayWorklineUI = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const asArray = value => Array.isArray(value) ? value : [];
  const text = value => String(value == null ? '' : value);

  function relationsWithin(workMap, members) {
    const ids = new Set(members.map(row => row.id));
    return asArray(workMap && workMap.relations).filter(
      relation => ids.has(relation.from_family_id) && ids.has(relation.to_family_id),
    );
  }

  /**
   * Project Work Map + authoritative WorklineLayout -> one deterministic view.
   *
   * This is deliberately DOM-free. SQLite owns the edited structure, while the
   * Work Map supplies AI context for names, relations and the untouched baseline.
   */
  function groupProject(project, layout, workMap) {
    const rows = asArray(project && project.rows);
    const durable = ((layout && layout.projects) || {})[project && project.ws];
    if (durable && Array.isArray(durable.groups)) {
      const claimed = new Set();
      const threads = [];
      const byId = new Map(rows.map(row => [row.id, row]));
      for (const saved of durable.groups) {
        const ids = asArray(saved.family_ids).filter(id => !claimed.has(id));
        const members = ids.map(id => byId.get(id)).filter(Boolean);
        // Empty remembered work lines stay in SQLite but do not create empty UI.
        if (!members.length) continue;
        members.forEach(row => claimed.add(row.id));
        const prior = asArray(project && project.map && project.map.goals)
          .find(goal => goal.goal_id === saved.id) || {};
        const goal = {
          ...prior,
          goal_id: saved.id,
          title: saved.title || prior.title || '新工作线',
          outcome: saved.outcome || prior.outcome || '',
          naming_state: saved.naming_state || '',
        };
        threads.push({
          goal,
          rows: members,
          relations: relationsWithin(workMap, members),
          hiddenCount: Math.max(0, ids.length - members.length),
          durable: true,
        });
      }
      const independentIds = asArray(durable.independent_family_ids);
      const rank = new Map(independentIds.map((id, index) => [id, index]));
      const independent = rows.filter(row => !claimed.has(row.id)).sort((a, b) => {
        const aRanked = rank.has(a.id), bRanked = rank.has(b.id);
        if (aRanked !== bRanked) return aRanked ? -1 : 1;
        return aRanked ? rank.get(a.id) - rank.get(b.id) : 0;
      });
      return { threads, independent, durable: true };
    }

    const claimed = new Set();
    const threads = [];
    for (const goal of asArray(project && project.map && project.map.goals)) {
      const memberIds = new Set(asArray(goal.members).map(member => member.family_id));
      const members = rows.filter(row => memberIds.has(row.id) && !claimed.has(row.id));
      // One-member goals are continuity evidence, not a visible wrapper. A
      // previously real line remains visible when only one active member is left.
      if (memberIds.size < 2 || members.length < 1) continue;
      members.forEach(row => claimed.add(row.id));
      threads.push({
        goal,
        rows: members,
        relations: relationsWithin(workMap, members),
        hiddenCount: Math.max(0, memberIds.size - members.length),
      });
    }
    return { threads, independent: rows.filter(row => !claimed.has(row.id)) };
  }

  function renderProjectRows(project, options) {
    const escapeHtml = options.escapeHtml;
    const language = options.language === 'en' ? 'en' : 'zh';
    const renderRow = options.renderRow;
    const grouped = groupProject(project, options.layout, options.workMap);
    const esc = value => escapeHtml(text(value));

    const familyGap = (groupId, index, destination) =>
      `<div class="family-drop-line" data-project-key="${esc(project.ws)}" data-group-id="${esc(groupId || '')}" data-index="${index}" data-destination="${esc(destination || 'group')}" data-drop-label="${language === 'en' ? 'Reorder' : '调整顺序'}"></div>`;
    const cards = (rows, groupId, destination) => {
      let html = familyGap(groupId, 0, destination);
      rows.forEach((row, index) => {
        html += renderRow(row, {
          projectKey: project.ws,
          groupId,
          groupSize: rows.length,
        }) + familyGap(groupId, index + 1, destination);
      });
      return html;
    };
    const thread = group => {
      const goal = group.goal;
      const context = [
        goal.outcome,
        goal.assessment,
        ...group.relations.slice(0, 2).map(relation => relation.text),
      ].filter(Boolean).join(' · ');
      const count = language === 'en'
        ? `${group.rows.length} conversation${group.rows.length === 1 ? '' : 's'}${group.hiddenCount ? ` · ${group.hiddenCount} delivered` : ''}`
        : `${group.rows.length} 会话${group.hiddenCount ? ` · ${group.hiddenCount} 交付结果` : ''}`;
      const naming = goal.naming_state === 'pending'
        ? '<span class="work-thread-name-state">AI 命名中</span>'
        : goal.naming_state === 'error'
          ? '<span class="work-thread-name-state error">AI 命名失败</span>' : '';
      return `<section class="work-thread" data-project-key="${esc(project.ws)}" data-goal-id="${esc(goal.goal_id || '')}" title="${esc(context)}"><div class="work-thread-head" draggable="true" title="拖动到工作线之间调整顺序"><button class="work-thread-dragh" type="button" title="拖动工作线调整顺序">⠿</button><span class="work-thread-label">工作线</span><span class="work-thread-titlebox"><span class="work-thread-title">${esc(goal.title || goal.outcome || '共同目标')}</span>${naming}</span><button class="work-thread-rename" type="button" title="重命名工作线">✎</button><span class="work-thread-count">${count}</span></div>`
        + `<div class="work-thread-cards">${cards(group.rows, goal.goal_id, 'group')}</div></section>`;
    };
    const other = rows =>
      `<section class="work-thread work-other" data-project-key="${esc(project.ws)}" title="这些 Card 暂无可靠的共同目标或依赖关系"><div class="work-thread-head"><span></span><span class="work-thread-label">其他</span><span class="work-thread-title">独立工作</span><span></span><span class="work-thread-count">${rows.length} 项</span></div>`
      + `<div class="work-thread-cards">${cards(rows, '', 'independent')}</div></section>`;

    if (!grouped.threads.length) {
      return `<div class="work-direct-cards" data-project-key="${esc(project.ws)}">${cards(grouped.independent, '', 'independent')}</div>`;
    }
    const groupGap = (index, beforeId, afterId) =>
      `<div class="workline-drop-line" data-project-key="${esc(project.ws)}" data-index="${index}" data-before-group-id="${esc(beforeId || '')}" data-after-group-id="${esc(afterId || '')}" data-drop-label="${language === 'en' ? 'Reorder work lines' : '调整工作线顺序'}"></div>`;
    let html = groupGap(0, grouped.threads[0].goal.goal_id, '');
    grouped.threads.forEach((group, index) => {
      const next = grouped.threads[index + 1];
      html += thread(group) + groupGap(
        index + 1,
        next ? next.goal.goal_id : '',
        next ? '' : group.goal.goal_id,
      );
    });
    return html + (grouped.independent.length
      ? other(grouped.independent)
      : `<div class="work-other-empty" data-project-key="${esc(project.ws)}">拖到这里变为独立工作</div>`);
  }

  function createController(options) {
    const board = options.board;
    const documentRef = options.document || (board && board.ownerDocument);
    let dragElement = null;
    let dragKind = '';
    let dragInfo = null;
    let suppressCardClickUntil = 0;

    function state() {
      return options.getState();
    }

    function groups(project) {
      const current = state();
      return groupProject(project, current.layout, current.workMap);
    }

    function render(project) {
      const current = state();
      return renderProjectRows(project, {
        layout: current.layout,
        workMap: current.workMap,
        language: options.getLanguage(),
        escapeHtml: options.escapeHtml,
        renderRow: options.renderRow,
      });
    }

    async function persistIntent(intent) {
      const eventId = `workline-layout::${Date.now()}::${Math.random()}`;
      let current = state();
      let expected = Number(current.revision || 0);
      try {
        for (let attempt = 0; attempt < 3; attempt += 1) {
          const response = await options.fetch(`${options.origin}/api/workline-layout`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ...intent, expected_revision: expected, event_id: eventId }),
          });
          const data = await response.json();
          if (response.status === 409 && data.error === 'stale_revision' && attempt < 2) {
            current = state();
            expected = Number(data.revision || 0);
            options.applyState(data.workline_layout || current.layout, expected);
            continue;
          }
          if (!response.ok) throw new Error(data.detail || data.error || '工作线保存失败');
          options.applyState(data.workline_layout || {}, Number(data.revision || 0));
          options.refresh();
          return true;
        }
        throw new Error('工作线版本持续变化，请重试');
      } catch (error) {
        options.toast(`工作线保存失败：${(error && error.message) || error}`);
        await options.reload();
        return false;
      }
    }

    function clearDrag() {
      documentRef.body.classList.remove('workline-family-drag', 'workline-group-drag');
      board.querySelectorAll(
        '.dragging,.card-drop-target,.family-gap-target,.workline-gap-target,.workline-drop-target',
      ).forEach(node => node.classList.remove(
        'dragging', 'card-drop-target', 'family-gap-target',
        'workline-gap-target', 'workline-drop-target',
      ));
      dragElement = null;
      dragKind = '';
      dragInfo = null;
      suppressCardClickUntil = Date.now() + 180;
    }

    const alreadyExactPair = item => Boolean(
      dragInfo && dragInfo.groupId && dragInfo.groupId === item.dataset.groupId
      && Number(item.dataset.groupSize || 0) === 2,
    );

    async function rename(group) {
      const title = group.querySelector('.work-thread-title')?.textContent || '';
      const value = await options.prompt({
        title: '重命名工作线',
        sub: '名称表达稳定能力域，不写评审、开发、测试等当前阶段。',
        placeholder: '工作线名称',
        value: title,
        ok: '保存',
      });
      if (value && value.trim() && value.trim() !== title) {
        void persistIntent({
          action: 'rename_group',
          project_key: group.dataset.projectKey,
          group_id: group.dataset.goalId,
          title: value.trim(),
        });
      }
    }

    function bind() {
      board.querySelectorAll('.family-board-item[data-family-id]').forEach(item => {
        item.addEventListener('pointerdown', event => {
          const control = event.target.closest(
            'button,a,input,textarea,select,.go,.subrow,[contenteditable="true"]',
          );
          item.dataset.dragBlocked = control && !control.classList.contains('family-dragh') ? '1' : '0';
        });
        item.addEventListener('dragstart', event => {
          if (event.target !== item) return;
          if (item.dataset.dragBlocked === '1' || dragKind) {
            event.preventDefault();
            return;
          }
          dragKind = 'family';
          dragElement = item;
          dragInfo = {
            familyId: item.dataset.familyId,
            projectKey: item.dataset.projectKey,
            groupId: item.dataset.groupId || '',
          };
          item.classList.add('dragging');
          documentRef.body.classList.add('workline-family-drag');
          event.dataTransfer.effectAllowed = 'move';
          event.dataTransfer.setData('text/plain', dragInfo.familyId);
          event.stopPropagation();
        });
        item.addEventListener('dragover', event => {
          if (dragKind !== 'family' || dragInfo.projectKey !== item.dataset.projectKey
              || dragInfo.familyId === item.dataset.familyId || !event.target.closest('.row')
              || alreadyExactPair(item)) return;
          event.preventDefault();
          event.stopPropagation();
          board.querySelectorAll('.card-drop-target').forEach(node => {
            if (node !== item) node.classList.remove('card-drop-target');
          });
          board.querySelectorAll('.workline-drop-target,.family-gap-target')
            .forEach(node => node.classList.remove('workline-drop-target', 'family-gap-target'));
          item.classList.add('card-drop-target');
          event.dataTransfer.dropEffect = 'move';
        });
        item.addEventListener('dragleave', event => {
          if (!item.contains(event.relatedTarget)) item.classList.remove('card-drop-target');
        });
        item.addEventListener('drop', event => {
          if (dragKind !== 'family' || dragInfo.projectKey !== item.dataset.projectKey
              || dragInfo.familyId === item.dataset.familyId || !event.target.closest('.row')) return;
          if (alreadyExactPair(item)) {
            event.preventDefault();
            event.stopPropagation();
            clearDrag();
            return;
          }
          event.preventDefault();
          event.stopPropagation();
          void persistIntent({
            action: 'move_family',
            project_key: dragInfo.projectKey,
            family_id: dragInfo.familyId,
            target_family_id: item.dataset.familyId,
          });
          clearDrag();
        });
        item.addEventListener('dragend', event => {
          if (event.target === item && dragKind === 'family') clearDrag();
          delete item.dataset.dragBlocked;
        });
      });

      board.querySelectorAll('.family-drop-line').forEach(line => {
        line.addEventListener('dragover', event => {
          if (dragKind !== 'family' || dragInfo.projectKey !== line.dataset.projectKey) return;
          event.preventDefault();
          event.stopPropagation();
          board.querySelectorAll('.card-drop-target,.workline-drop-target')
            .forEach(node => node.classList.remove('card-drop-target', 'workline-drop-target'));
          if (!line.classList.contains('family-gap-target')) {
            void line.offsetHeight;
            line.classList.add('family-gap-target');
          }
          event.dataTransfer.dropEffect = 'move';
        });
        line.addEventListener('dragleave', event => {
          if (!line.contains(event.relatedTarget)) line.classList.remove('family-gap-target');
        });
        line.addEventListener('drop', event => {
          if (dragKind !== 'family' || dragInfo.projectKey !== line.dataset.projectKey) return;
          event.preventDefault();
          event.stopPropagation();
          const intent = {
            action: 'move_family',
            project_key: dragInfo.projectKey,
            family_id: dragInfo.familyId,
            index: Number(line.dataset.index || 0),
          };
          if (line.dataset.destination === 'independent') intent.destination = 'independent';
          else intent.target_group_id = line.dataset.groupId;
          void persistIntent(intent);
          clearDrag();
        });
      });

      board.querySelectorAll('.work-thread[data-goal-id]').forEach(group => {
        const head = group.querySelector(':scope>.work-thread-head');
        head?.addEventListener('pointerdown', event => {
          head.dataset.dragBlocked = event.target.closest('.work-thread-rename') ? '1' : '0';
        });
        head?.querySelector('.work-thread-rename')?.addEventListener('click', event => {
          event.preventDefault();
          event.stopPropagation();
          void rename(group);
        });
        head?.addEventListener('dragstart', event => {
          if (event.target !== head || head.dataset.dragBlocked === '1' || dragKind) {
            event.preventDefault();
            return;
          }
          dragKind = 'group';
          dragElement = group;
          dragInfo = { projectKey: group.dataset.projectKey, groupId: group.dataset.goalId };
          group.classList.add('dragging');
          documentRef.body.classList.add('workline-group-drag');
          event.dataTransfer.effectAllowed = 'move';
          event.dataTransfer.setData('text/plain', dragInfo.groupId);
          try { event.dataTransfer.setDragImage(group, 24, 18); } catch (_error) {}
          event.stopPropagation();
        });
        group.addEventListener('dragover', event => {
          if (dragKind !== 'family' || dragInfo.projectKey !== group.dataset.projectKey
              || event.target.closest('.family-board-item,.family-drop-line')) return;
          event.preventDefault();
          board.querySelectorAll('.card-drop-target,.family-gap-target')
            .forEach(node => node.classList.remove('card-drop-target', 'family-gap-target'));
          group.classList.add('workline-drop-target');
        });
        group.addEventListener('dragleave', event => {
          if (!group.contains(event.relatedTarget)) group.classList.remove('workline-drop-target');
        });
        group.addEventListener('drop', event => {
          if (dragKind !== 'family' || dragInfo.projectKey !== group.dataset.projectKey
              || event.target.closest('.family-board-item,.family-drop-line')) return;
          event.preventDefault();
          event.stopPropagation();
          const count = group.querySelectorAll(
            ':scope>.work-thread-cards>.family-board-item',
          ).length;
          void persistIntent({
            action: 'move_family',
            project_key: dragInfo.projectKey,
            family_id: dragInfo.familyId,
            target_group_id: group.dataset.goalId,
            index: count,
          });
          clearDrag();
        });
        head?.addEventListener('dragend', event => {
          if (event.target === head && dragKind === 'group') clearDrag();
          delete head.dataset.dragBlocked;
        });
      });

      board.querySelectorAll('.work-other,.work-other-empty').forEach(group => {
        group.addEventListener('dragover', event => {
          if (dragKind !== 'family' || dragInfo.projectKey !== group.dataset.projectKey
              || event.target.closest('.family-board-item,.family-drop-line')) return;
          event.preventDefault();
          group.classList.add('workline-drop-target');
        });
        group.addEventListener('drop', event => {
          if (dragKind !== 'family' || dragInfo.projectKey !== group.dataset.projectKey
              || event.target.closest('.family-board-item,.family-drop-line')) return;
          event.preventDefault();
          event.stopPropagation();
          void persistIntent({
            action: 'move_family',
            project_key: dragInfo.projectKey,
            family_id: dragInfo.familyId,
            destination: 'independent',
            index: 9999,
          });
          clearDrag();
        });
      });

      board.querySelectorAll('.workline-drop-line').forEach(line => {
        line.addEventListener('dragover', event => {
          if (dragKind !== 'group' || dragInfo.projectKey !== line.dataset.projectKey) return;
          event.preventDefault();
          event.stopPropagation();
          if (!line.classList.contains('workline-gap-target')) {
            void line.offsetHeight;
            line.classList.add('workline-gap-target');
          }
          event.dataTransfer.dropEffect = 'move';
        });
        line.addEventListener('dragleave', event => {
          if (!line.contains(event.relatedTarget)) line.classList.remove('workline-gap-target');
        });
        line.addEventListener('drop', event => {
          if (dragKind !== 'group' || dragInfo.projectKey !== line.dataset.projectKey) return;
          event.preventDefault();
          event.stopPropagation();
          const intent = {
            action: 'reorder_group',
            project_key: dragInfo.projectKey,
            group_id: dragInfo.groupId,
            index: Number(line.dataset.index || 0),
          };
          if (line.dataset.beforeGroupId) intent.before_group_id = line.dataset.beforeGroupId;
          else if (line.dataset.afterGroupId) intent.after_group_id = line.dataset.afterGroupId;
          void persistIntent(intent);
          clearDrag();
        });
      });
    }

    return {
      bind,
      groups,
      isDragging: () => Boolean(dragElement),
      persistIntent,
      renderProjectRows: render,
      suppressCardClick: () => Date.now() < suppressCardClickUntil,
    };
  }

  return { createController, groupProject, renderProjectRows };
});
