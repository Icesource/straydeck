/* DD-062: one read model and command adapter in the real work surface and board. */
(function () {
  'use strict';
  let config = {}, dialog, model, card, selected = '$context', filter = 'all', history = false;
  let epoch = 0, diffEpoch = 0, lastRead = 0, reading = false, busy = false, trigger;
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const origin = () => config.origin ? config.origin() : '';
  async function request(route, body) {
    const response = await fetch(origin() + route, body ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)} : {});
    const value = await response.json();
    if (!response.ok) throw new Error(value.hint || value.error || '请求失败');
    return value;
  }
  function shell() {
    if (dialog) return;
    dialog = document.createElement('dialog');
    dialog.className = 'workspace-panel';
    dialog.setAttribute('aria-label', '工作区');
    dialog.innerHTML = '<header class="wp-head"><div class="wp-heading"><small>WORKSPACE</small><h2>工作区</h2></div><select class="wp-card" aria-label="查看卡片"></select><button class="wp-btn wp-refresh" title="刷新本地 Git 状态">↻ 刷新</button><button class="wp-btn wp-close" aria-label="关闭工作区">关闭</button></header><div class="wp-body"></div><footer class="wp-foot"><span>目录按项目清单组织</span><span class="wp-observed"></span></footer>';
    document.body.appendChild(dialog);
    dialog.querySelector('.wp-close').onclick = () => dialog.close();
    dialog.querySelector('.wp-refresh').onclick = () => read(true);
    dialog.querySelector('.wp-card').onchange = e => { card = e.target.value; model = null; selected = '$context'; read(true); };
    dialog.addEventListener('cancel', e => { e.preventDefault(); e.stopPropagation(); dialog.close(); });
    dialog.addEventListener('close', () => { epoch++; diffEpoch++; reading = false; trigger?.focus(); });
    // A backdrop click closes this panel only. Native outside-click capture also
    // recognizes .workspace-panel, including this dialog's backdrop target.
    dialog.addEventListener('click', e => { if(e.target===dialog){const r=dialog.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)dialog.close();} });
  }
  function message(text) {
    let box = dialog.querySelector('.wp-error');
    if (!box) { box=document.createElement('div'); box.className='wp-message error wp-error'; (dialog.querySelector('.wp-detail') || dialog.querySelector('.wp-body')).prepend(box); }
    box.textContent = text;
  }
  async function open(id, from) {
    shell(); trigger=from || document.activeElement; card=id; model=null; selected='$context';
    if(!dialog.open) dialog.showModal();
    await read(true);
  }
  async function read(force=false) {
    if(!dialog?.open || (!force && (reading || busy || Date.now()-lastRead<15000))) return;
    const ticket=++epoch, requested=card; reading=true;
    if(!model) dialog.querySelector('.wp-body').innerHTML='<div class="wp-empty">正在读取工作区…</div>';
    try {
      const value=await request('/api/workspace?'+new URLSearchParams({card:requested,...(force?{refresh:'1'}:{})}));
      if(ticket!==epoch || !dialog.open || value.card_id!==requested) return;
      model=value; lastRead=Date.now(); render();
    } catch(error) {
      if(ticket===epoch && dialog.open){
        if(!model)dialog.querySelector('.wp-body').innerHTML='';
        message(error.message);
      }
    }
    finally { if(ticket===epoch) reading=false; }
  }
  function allRows() {
    return [{id:'$context',path:'.',description:'工作区文档与跨仓库上下文',state:'ready',git:model.context_git,context:true},...(model.repositories||[])];
  }
  function render() {
    diffEpoch++;
    dialog.querySelector('h2').textContent=model.name || '接入工作区';
    dialog.querySelector('.wp-card').innerHTML=(model.family||[]).map(c=>`<option value="${esc(c.id)}"${c.id===card?' selected':''}>${c.parent_id?'子卡 · ':'主卡 · '}${esc(c.name||'未命名')}</option>`).join('');
    dialog.querySelector('.wp-observed').textContent='本地检查 '+new Date(lastRead).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'});
    const body=dialog.querySelector('.wp-body');
    if(!model.enabled) {
      body.style.display='block';
      body.innerHTML=`<section class="wp-attach"><h3>接入项目清单</h3><p>选择 .workspace.yaml，登记这组卡片各自目录中已有的仓库。分支和未提交改动会保留。</p><label for="wp-manifest">清单完整路径</label><input id="wp-manifest" placeholder="/项目目录/.workspace.yaml" value="${esc(model.manifest_candidate||'')}"><button class="wp-btn primary wp-attach-btn"${model.active?'':' disabled'}>接入工作区</button></section>`;
      body.querySelector('.wp-attach-btn').onclick=async()=>{
        const manifest=body.querySelector('input').value.trim();
        await command('/api/workspace/attach',{card,...(manifest?{manifest}:{})});
      };
      return;
    }
    body.style.display='';
    body.innerHTML=`<nav class="wp-nav" aria-label="仓库目录"><div class="wp-filters">${[['all','全部'],['active','已启用'],['changes','有改动']].map(([id,name])=>`<button data-filter="${id}" class="${filter===id?'selected':''}">${name}</button>`).join('')}</div><div class="wp-tree"></div><label class="wp-history"><input type="checkbox"${history?' checked':''}> 显示历史仓库</label>${Object.keys(model.groups||{}).length?'<div class="wp-group"><select aria-label="显式仓库组"><option value="">按组启用…</option>'+Object.entries(model.groups).map(([key,g])=>`<option value="${esc(key)}">${esc(g.description||key)}</option>`).join('')+'</select></div>':''}</nav><section class="wp-detail" aria-label="仓库详情"></section>`;
    body.querySelectorAll('[data-filter]').forEach(b=>b.onclick=()=>{filter=b.dataset.filter;render();});
    body.querySelector('.wp-history input').onchange=e=>{history=e.target.checked;render();};
    const group=body.querySelector('.wp-group select');
    if(group) group.onchange=e=>{if(e.target.value){selected='$group:'+e.target.value;renderDetails();}};
    renderTree(); renderDetails();
  }
  function renderTree() {
    const tree=dialog.querySelector('.wp-tree'); if(!tree)return;
    const folders=new Set();
    tree.innerHTML=allRows().filter(r=>(history||!r.archived) && (filter!=='active'||r.state==='ready') &&
      (filter!=='changes'||r.git?.dirty||r.git?.base_ahead>0||r.git?.state==='unknown'||r.state==='error')).map(r=>{
      const parts=r.path.split('/'), depth=parts.length-1; let prefix='';
      for(let i=1;i<parts.length;i++){const dir=parts.slice(0,i).join('/');if(!folders.has(dir)){folders.add(dir);prefix+=`<div class="wp-folder" style="padding-left:${10+(i-1)*14}px">⌄ ${esc(parts[i-1])}/</div>`;}}
      const g=r.git||{}, error=r.state==='error'||g.state==='unknown';
      const status=error?'需处理':r.state==='preparing'?'准备中':r.state==='inactive'?'未启用':g.dirty?`${g.changed_files} 改动`:'已启用';
      return prefix+`<button class="wp-repo ${esc(r.state)}${selected===r.id?' selected':''}" data-repo="${esc(r.id)}" style="padding-left:${10+depth*14}px"><span class="wp-repo-icon">${r.context?'▤':'◇'}</span><span class="wp-repo-copy"><b>${esc(r.context?'工作区文档':parts.at(-1))}</b>${g.branch?`<small>${esc(g.branch)}</small>`:''}</span><span class="wp-repo-state ${error?'error':g.dirty?'changed':''}">${status}</span></button>`;
    }).join('') || '<div class="wp-empty">这个筛选下没有仓库</div>';
    tree.querySelectorAll('[data-repo]').forEach(b=>b.onclick=()=>{selected=b.dataset.repo;renderTree();renderDetails();});
  }
  function preparation(repositories) {
    const ordered=[], seen=new Set();
    function include(r){if(r.parent)include(model.repositories.find(p=>p.id===r.parent));if(!seen.has(r.id)){seen.add(r.id);ordered.push(r);}}
    repositories.forEach(include);
    return `<div class="wp-prepare">${ordered.filter(r=>r.state!=='ready').map(r=>`<label>${esc(r.id)}</label>${r.start?.requires_base?`<input data-base="${esc(r.id)}" aria-label="${esc(r.id)} 起始分支" placeholder="明确的远端分支，例如 feature/warmup">`:`<p>${r.start?.source_card_name?'来源：'+esc(r.start.source_card_name)+(r.start.sha?' · '+esc(r.start.sha.slice(0,8)):' · 启用时读取已提交版本'):'核验已有目录并接入'}</p>`}`).join('')}<button class="wp-btn primary wp-ensure"${busy||!model.active?' disabled':''}>${busy?'正在准备…':'启用'+(repositories.length>1?'这组仓库':'仓库')}</button></div>`;
  }
  function renderDetails() {
    diffEpoch++;
    const panel=dialog.querySelector('.wp-detail'); if(!panel)return;
    if(selected.startsWith('$group:')){
      const group=selected.slice(7), spec=model.groups[group];
      panel.innerHTML=`<h3>${esc(group)}</h3><p>${esc(spec.description)}</p>${preparation(spec.repositories.map(id=>model.repositories.find(r=>r.id===id)))}`;
      wireEnsure(panel,{group}); return;
    }
    const row=allRows().find(r=>r.id===selected) || allRows()[0]; selected=row.id;
    const g=row.git||{}, source=row.base_sha ? row.base_sha.slice(0,10) : '—';
    panel.innerHTML=`<h3>${esc(row.context?model.name:row.id)}</h3><p>${esc(row.description||'')}</p><dl class="wp-facts"><dt>目录</dt><dd>${esc(row.context?model.root:row.absolute_path||model.root+'/'+row.path)}</dd>${row.url?`<dt>仓库</dt><dd>${esc(row.url)}</dd>`:''}${row.state==='ready'?`<dt>当前分支</dt><dd>${esc(g.branch||'detached HEAD')}</dd><dt>当前提交</dt><dd>${esc(g.sha?.slice(0,10)||'未知')}</dd>${!row.context?`<dt>${row.kind==='adopted'?'接入时提交':'来源提交'}</dt><dd>${esc(source)}${g.base_ahead!=null?' · 新增 '+g.base_ahead+' 个提交':''}</dd>`:''}<dt>上游</dt><dd>${esc(g.upstream||'尚未关联远端分支')}${g.upstream?` · 领先 ${g.ahead} / 落后 ${g.behind}（本地已知）`:''}</dd>`:''}</dl>`;
    if(row.error||g.error) panel.insertAdjacentHTML('beforeend',`<div class="wp-message error">${esc(row.error||g.error)}</div>`);
    if(row.source_dirty||row.start?.dirty) panel.insertAdjacentHTML('beforeend','<div class="wp-message">来源卡的未提交改动没有带入；本卡从已提交版本起步。</div>');
    if(row.archived) panel.insertAdjacentHTML('beforeend',`<div class="wp-message">历史仓库，仅供查阅。${row.replaced_by?'当前代码：'+esc(row.replaced_by.repository)+' / '+esc(row.replaced_by.component):''}</div>`);
    if(row.state!=='ready'){
      panel.insertAdjacentHTML('beforeend',preparation([row])); wireEnsure(panel,{repo:row.id,allow_archived:!!row.archived}); return;
    }
    if(row.components) panel.insertAdjacentHTML('beforeend','<h4>源码入口</h4><div class="wp-components">'+Object.values(row.components).map(c=>`<span class="wp-component" title="${esc(c.description||'')}">${esc(c.path)}</span>`).join('')+'</div>');
    if(g.state==='unknown')return;
    const files=g.files||[];
    panel.insertAdjacentHTML('beforeend',`<h4>工作区改动 <span>${files.length}</span></h4>${!files.length?'<div class="wp-empty">工作目录干净<br><small>这只表示没有未提交文件；交付情况需按仓库确认。</small></div>':''}`);
    for(const [label,accept,staged] of [['已暂存',f=>f.staged,true],['未暂存',f=>f.unstaged,false],['未跟踪',f=>f.untracked,false]]){
      const entries=files.filter(accept);if(!entries.length)continue;
      panel.insertAdjacentHTML('beforeend',`<h4>${label}</h4><div class="wp-file-list">${entries.map(f=>`<button class="wp-file" data-file="${esc(f.path)}" data-staged="${staged?'1':'0'}"><span class="code">${esc(f.conflict?'!':f.xy.trim())}</span><span>${esc(f.path)}</span></button>`).join('')}</div>`);
    }
    panel.querySelectorAll('[data-file]').forEach(b=>b.onclick=()=>showDiff(row.id,b.dataset.file,b.dataset.staged,b));
  }
  function wireEnsure(panel, target) {
    panel.querySelector('.wp-ensure').onclick=async()=>{
      const bases={};for(const input of panel.querySelectorAll('[data-base]')){if(!input.value.trim()){input.focus();return;}bases[input.dataset.base]=input.value.trim();}
      await command('/api/workspace/ensure',{card,...target,bases});
    };
  }
  async function command(route, body) {
    const requested=card, ticket=++epoch; busy=true;
    dialog.querySelectorAll('.wp-ensure,.wp-attach-btn').forEach(b=>{b.disabled=true;b.textContent='正在处理…';});
    try {
      const value=await request(route,body);
      busy=false;
      if(dialog.open && ticket===epoch && card===requested){model=value;lastRead=Date.now();render();}
      config.changed?.();
    } catch(error) {
      if(dialog.open && ticket===epoch){
        message(error.message);
        dialog.querySelectorAll('.wp-ensure,.wp-attach-btn').forEach(b=>{b.disabled=!model?.active;b.textContent='重试';});
      }
    } finally {busy=false;if(dialog.open&&ticket!==epoch)read(true);}
  }
  async function showDiff(repo,path,staged,button) {
    const ticket=++diffEpoch, requested=card;
    dialog.querySelectorAll('.wp-file').forEach(b=>b.classList.toggle('selected',b===button));
    let pre=dialog.querySelector('.wp-diff');if(!pre){pre=document.createElement('pre');pre.className='wp-diff';dialog.querySelector('.wp-detail').appendChild(pre);}
    pre.textContent='正在读取差异…';
    try{
      const value=await request('/api/workspace/diff?'+new URLSearchParams({card:requested,repo,path,staged}));
      if(ticket!==diffEpoch||requested!==card||!dialog.open)return;
      pre.innerHTML=(value.diff||'此部分没有差异').split('\n').map(line=>`<span class="${line.startsWith('+')?'add':line.startsWith('-')?'del':line.startsWith('@@')?'hunk':''}">${esc(line)}</span>`).join('\n');
    }catch(error){if(ticket===diffEpoch)pre.textContent=error.message;}
  }
  document.addEventListener('click',e=>{const entry=e.target.closest('[data-workspace-card]');if(entry){e.preventDefault();e.stopPropagation();open(entry.dataset.workspaceCard,entry);}},true);
  document.addEventListener('keydown',e=>{if(dialog?.open&&e.key==='Escape'){e.preventDefault();e.stopImmediatePropagation();dialog.close();}},true);
  window.StrayWorkspace={configure:value=>{config=value;},open,refresh:()=>read(false),isOpen:()=>!!dialog?.open};
})();
