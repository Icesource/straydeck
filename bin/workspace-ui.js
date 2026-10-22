/* DD-062: one read model and command adapter in the real work surface and board. */
(function () {
  'use strict';
  let config = {}, panel, model, card, owner = '', active = false;
  let selected = '$context', filter = 'all', history = false;
  let addDraft = {url:'',base:'',adopt:''};
  let epoch = 0, diffEpoch = 0, lastRead = 0, reading = false, busy = false;
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const origin = () => config.origin ? config.origin() : '';
  async function request(route, body) {
    const response = await fetch(origin() + route, body ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)} : {});
    const value = await response.json();
    if (!response.ok) throw new Error(value.hint || value.error || '请求失败');
    return value;
  }
  const host = () => document.getElementById('termModal');
  const isOpen = () => active && !!host() && host().style.display !== 'none';
  function shell() {
    if (panel) return;
    const work = host()?.querySelector('.termwork'); if (!work) return;
    panel = document.createElement('section');
    panel.className = 'workspace-panel'; panel.id = 'card-workspace'; panel.hidden = true;
    panel.setAttribute('aria-label', '工作区');
    panel.innerHTML = '<header class="wp-head"><div class="wp-heading"><small>WORKSPACE</small><h2>工作区</h2></div><select class="wp-card" aria-label="查看卡片"></select><button class="wp-btn wp-refresh" title="刷新本地 Git 状态">↻ 刷新</button></header><div class="wp-body"></div><footer class="wp-foot"><span>目录按项目清单组织</span><span class="wp-observed"></span></footer>';
    work.appendChild(panel);
    panel.querySelector('.wp-refresh').onclick = () => read(true);
    panel.querySelector('.wp-card').onchange = e => { card = e.target.value; model = null; selected = '$context'; read(true); };
  }
  // This is a view of the current Card, independent of its terminal connection.
  // A workspace selection never selects or starts an Agent Conversation.
  function present() {
    window.StrayProjectIDE?.present();
    const m = host(), bar = m?.querySelector('.termidentity'); if (!bar) return;
    const row = config.current?.(), next = row?.id || '';
    if (next !== owner) {
      owner = next; card = next; model = null; selected = '$context'; addDraft = {url:'',base:'',adopt:''};
      epoch++; diffEpoch++; reading = false;
      if (!next) active = false;
      if (active) void read(true);
    }
    let tabs = bar.querySelector('.workspace-tabs');
    if (!next) {
      tabs?.remove(); bar.querySelector('.workspace-conversation')?.remove();
      if (panel) panel.hidden = true; m.classList.remove('workspace-open');
      m.querySelector('.termstack').inert = false; m.querySelector('.readerpane').inert = false;
      return;
    }
    if (!tabs) {
      tabs = document.createElement('div'); tabs.className = 'workspace-tabs';
      tabs.innerHTML = '<button class="workspace-tab" type="button" aria-controls="card-workspace"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2 3h5l2 2h5v8H2z"/></svg>工作区</button>';
      tabs.querySelector('.workspace-tab').onclick = () => open(owner);
    }
    const status = bar.querySelector('.term-agent');
    if (tabs.nextElementSibling !== status) bar.insertBefore(tabs, status);
    const forks = bar.querySelector('.fork-tabs');
    let conversation = bar.querySelector('.workspace-conversation');
    if (!conversation) {
      conversation = document.createElement('button'); conversation.className = 'workspace-conversation';
      conversation.type = 'button'; conversation.textContent = '主会话'; conversation.onclick = showConversation;
    }
    const create = bar.querySelector('.fork-create') || tabs;
    if (conversation.nextElementSibling !== create) bar.insertBefore(conversation, create);
    conversation.hidden = !!forks && !forks.hidden;
    conversation.classList.toggle('selected', !active);
    conversation.setAttribute('aria-pressed', String(!active));
    const button = tabs.querySelector('.workspace-tab');
    button.classList.toggle('selected', active); button.setAttribute('aria-pressed', String(active));
    if (active && forks) for (const item of forks.querySelectorAll('.fork-tab')) {
      item.classList.remove('selected'); item.querySelector('.fork-switch')?.setAttribute('aria-pressed', 'false');
    }
    m.classList.toggle('workspace-open', active);
    if (panel) panel.hidden = !active;
    // Prevent tabbing into the covered terminal/Reader without disposing them.
    m.querySelector('.termstack').inert = active;
    m.querySelector('.readerpane').inert = active;
  }
  function deactivate() {
    if (!active) return;
    active = false; epoch++; diffEpoch++; reading = false;
    present(); window.StrayForkUI?.present(); config.closed?.();
  }
  function showConversation() { deactivate(); config.conversation?.(); }
  function message(text) {
    let box = panel.querySelector('.wp-error');
    if (!box) { box=document.createElement('div'); box.className='wp-message error wp-error'; (panel.querySelector('.wp-detail') || panel.querySelector('.wp-body')).prepend(box); }
    box.textContent = text;
  }
  async function open(id) {
    present(); if (!owner || id !== owner || active) return;
    config.opening?.(); shell(); if (!panel) return;
    active = true; card = id; selected = '$context'; model = null;
    present(); await read(true);
  }
  async function read(force=false) {
    if(!isOpen() || (!force && (reading || busy || Date.now()-lastRead<15000))) return;
    const ticket=++epoch, requested=card; reading=true;
    if(!model) panel.querySelector('.wp-body').innerHTML='<div class="wp-empty">正在读取工作区…</div>';
    try {
      const value=await request('/api/workspace?'+new URLSearchParams({card:requested,...(force?{refresh:'1'}:{})}));
      if(ticket!==epoch || !isOpen() || value.card_id!==requested) return;
      model=value; lastRead=Date.now(); render();
    } catch(error) {
      if(ticket===epoch && isOpen()){
        if(!model)panel.querySelector('.wp-body').innerHTML='';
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
    panel.querySelector('h2').textContent=model.name || '接入工作区';
    panel.querySelector('.wp-card').innerHTML=(model.family||[]).map(c=>`<option value="${esc(c.id)}"${c.id===card?' selected':''}>${c.parent_id?'子卡 · ':'主卡 · '}${esc(c.name||'未命名')}</option>`).join('');
    panel.querySelector('.wp-observed').textContent='本地检查 '+new Date(lastRead).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'});
    const body=panel.querySelector('.wp-body');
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
    const add=document.createElement('button'); add.className='wp-btn wp-add'; add.textContent='＋ 补充仓库'; add.disabled=!model.active;
    add.onclick=()=>{selected='$add';addDraft={url:'',base:'',adopt:''};renderTree();renderDetails();};
    body.querySelector('.wp-nav').appendChild(add);
    const group=body.querySelector('.wp-group select');
    if(group) group.onchange=e=>{if(e.target.value){selected='$group:'+e.target.value;renderDetails();}};
    renderTree(); renderDetails();
  }
  function renderTree() {
    const tree=panel.querySelector('.wp-tree'); if(!tree)return;
    const folders=new Set();
    tree.innerHTML=allRows().filter(r=>(history||!r.archived) && (filter!=='active'||r.state==='ready') &&
      (filter!=='changes'||r.git?.dirty||r.git?.base_ahead>0||r.git?.state==='unknown'||r.state==='error')).map(r=>{
      const parts=r.path.split('/'), depth=parts.length-1; let prefix='';
      for(let i=1;i<parts.length;i++){const dir=parts.slice(0,i).join('/');if(!folders.has(dir)){folders.add(dir);prefix+=`<div class="wp-folder" style="padding-left:${10+(i-1)*14}px">⌄ ${esc(parts[i-1])}/</div>`;}}
      const g=r.git||{}, error=r.state==='error'||g.state==='unknown';
      const status=error?'需处理':r.state==='preparing'?'准备中':r.state==='inactive'?'未启用':g.dirty?`${g.changed_files} 改动`:'已启用';
      const subtitle=[r.supplemental?'补充仓库':'',g.branch||''].filter(Boolean).join(' · ');
      return prefix+`<button class="wp-repo ${esc(r.state)}${selected===r.id?' selected':''}" data-repo="${esc(r.id)}" style="padding-left:${10+depth*14}px"><span class="wp-repo-icon">${r.context?'▤':'◇'}</span><span class="wp-repo-copy"><b>${esc(r.context?'工作区文档':parts.at(-1))}</b>${subtitle?`<small>${esc(subtitle)}</small>`:''}</span><span class="wp-repo-state ${error?'error':g.dirty?'changed':''}">${status}</span></button>`;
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
    const detail=panel.querySelector('.wp-detail'); if(!detail)return;
    if(selected==='$add'){
      detail.innerHTML='<h3>补充仓库</h3><p>清单外的源码也可以按需使用。新副本放在本卡 external/ 下；同组其他卡片可以按需启用自己的副本。</p><form class="wp-prepare wp-add-form"><label for="wp-add-url">Git 仓库地址</label><input id="wp-add-url" data-add="url" placeholder="git@host:group/repo.git" required><label for="wp-add-base">起始分支</label><input id="wp-add-base" data-add="base" placeholder="有来源卡副本时可留空"><label for="wp-add-adopt">已有目录（可选，相对本卡根目录）</label><input id="wp-add-adopt" data-add="adopt" placeholder="例如 mstest；原地接入，保留分支和改动"><button class="wp-btn primary wp-add-submit" type="submit">添加仓库</button></form>';
      for(const input of detail.querySelectorAll('[data-add]')){input.value=addDraft[input.dataset.add];input.oninput=()=>{addDraft[input.dataset.add]=input.value;};}
      detail.querySelector('.wp-add-submit').disabled=busy||!model.active;
      detail.querySelector('form').onsubmit=async e=>{
        e.preventDefault(); if(busy||!model.active)return;
        const {url,base,adopt}=Object.fromEntries(Object.entries(addDraft).map(([k,v])=>[k,v.trim()]));
        await command('/api/workspace/add',{card,url,...(base?{base}:{}),...(adopt?{adopt}:{})});
      };
      return;
    }
    if(selected.startsWith('$group:')){
      const group=selected.slice(7), spec=model.groups[group];
      detail.innerHTML=`<h3>${esc(group)}</h3><p>${esc(spec.description)}</p>${preparation(spec.repositories.map(id=>model.repositories.find(r=>r.id===id)))}`;
      wireEnsure(detail,{group}); return;
    }
    const row=allRows().find(r=>r.id===selected) || allRows()[0]; selected=row.id;
    const g=row.git||{}, source=row.base_sha ? row.base_sha.slice(0,10) : '—';
    detail.innerHTML=`<h3>${esc(row.context?model.name:row.name||row.id)}</h3><p>${esc(row.supplemental?'补充仓库 · 由同组卡片按需添加':row.description||'')}</p><dl class="wp-facts"><dt>目录</dt><dd>${esc(row.context?model.root:row.absolute_path||model.root+'/'+row.path)}</dd>${row.url?`<dt>仓库</dt><dd>${esc(row.url)}</dd>`:''}${row.state==='ready'?`<dt>当前分支</dt><dd>${esc(g.branch||'detached HEAD')}</dd><dt>当前提交</dt><dd>${esc(g.sha?.slice(0,10)||'未知')}</dd>${!row.context?`<dt>${row.kind==='adopted'?'接入时提交':'来源提交'}</dt><dd>${esc(source)}${g.base_ahead!=null?' · 新增 '+g.base_ahead+' 个提交':''}</dd>`:''}<dt>上游</dt><dd>${esc(g.upstream||'尚未关联远端分支')}${g.upstream?` · 领先 ${g.ahead} / 落后 ${g.behind}（本地已知）`:''}</dd>`:''}</dl>`;
    if(row.context){
      if(model.unregistered?.length){
        detail.insertAdjacentHTML('beforeend','<h4>未登记的仓库</h4><p>发现已有 Git 目录。接入后可查看改动，并保留当前分支和文件。</p><div class="wp-unregistered">'+model.unregistered.map(r=>`<button class="wp-file" data-adopt="${esc(r.path)}"${model.active?'':' disabled'}><span>${esc(r.path)}</span><span>接入 →</span></button>`).join('')+'</div>');
        detail.querySelectorAll('[data-adopt]').forEach(b=>b.onclick=()=>{addDraft={url:'',base:'',adopt:b.dataset.adopt};selected='$add';renderTree();renderDetails();});
      }
      for(const error of model.discovery_errors||[])detail.insertAdjacentHTML('beforeend',`<div class="wp-message">${esc(error)}</div>`);
    }
    if(row.error||g.error) detail.insertAdjacentHTML('beforeend',`<div class="wp-message error">${esc(row.error||g.error)}</div>`);
    if(row.source_dirty||row.start?.dirty) detail.insertAdjacentHTML('beforeend','<div class="wp-message">来源卡的未提交改动没有带入；本卡从已提交版本起步。</div>');
    if(row.archived) detail.insertAdjacentHTML('beforeend',`<div class="wp-message">历史仓库，仅供查阅。${row.replaced_by?'当前代码：'+esc(row.replaced_by.repository)+' / '+esc(row.replaced_by.component):''}</div>`);
    if(row.state!=='ready'){
      detail.insertAdjacentHTML('beforeend',preparation([row])); wireEnsure(detail,{repo:row.id,allow_archived:!!row.archived}); return;
    }
    detail.insertAdjacentHTML('beforeend',`<button class="wp-btn wp-idea" data-idea="${esc(row.path)}">在 IDEA 打开…</button>`);
    if(row.components) detail.insertAdjacentHTML('beforeend','<h4>源码入口</h4><div class="wp-components">'+Object.values(row.components).map(c=>`<button class="wp-component" data-idea="${esc(row.path+'/'+c.path)}" title="${esc(c.description||'在 IDEA 打开')}">${esc(c.path)} ↗</button>`).join('')+'</div>');
    detail.querySelectorAll('[data-idea]').forEach(b=>b.onclick=()=>window.StrayProjectIDE?.choose(card,b.dataset.idea));
    if(g.state==='unknown')return;
    const files=g.files||[];
    detail.insertAdjacentHTML('beforeend',`<h4>工作区改动 <span>${files.length}</span></h4>${!files.length?'<div class="wp-empty">工作目录干净<br><small>这只表示没有未提交文件；交付情况需按仓库确认。</small></div>':''}`);
    for(const [label,accept,staged] of [['已暂存',f=>f.staged,true],['未暂存',f=>f.unstaged,false],['未跟踪',f=>f.untracked,false]]){
      const entries=files.filter(accept);if(!entries.length)continue;
      detail.insertAdjacentHTML('beforeend',`<h4>${label}</h4><div class="wp-file-list">${entries.map(f=>`<button class="wp-file" data-file="${esc(f.path)}" data-staged="${staged?'1':'0'}"><span class="code">${esc(f.conflict?'!':f.xy.trim())}</span><span>${esc(f.path)}</span></button>`).join('')}</div>`);
    }
    detail.querySelectorAll('[data-file]').forEach(b=>b.onclick=()=>showDiff(row.id,b.dataset.file,b.dataset.staged,b));
  }
  function wireEnsure(panel, target) {
    panel.querySelector('.wp-ensure').onclick=async()=>{
      const bases={};for(const input of panel.querySelectorAll('[data-base]')){if(!input.value.trim()){input.focus();return;}bases[input.dataset.base]=input.value.trim();}
      await command('/api/workspace/ensure',{card,...target,bases});
    };
  }
  async function command(route, body) {
    const requested=card, ticket=++epoch; busy=true;
    panel.querySelectorAll('.wp-ensure,.wp-attach-btn,.wp-add-submit').forEach(b=>{b.disabled=true;b.textContent='正在处理…';});
    try {
      const value=await request(route,body);
      busy=false;
      if(isOpen() && ticket===epoch && card===requested){model=value;if(value.added_repo)selected=value.added_repo;lastRead=Date.now();render();}
      config.changed?.();
    } catch(error) {
      if(isOpen() && ticket===epoch){
        message(error.message);
        panel.querySelectorAll('.wp-ensure,.wp-attach-btn,.wp-add-submit').forEach(b=>{b.disabled=!model?.active;b.textContent='重试';});
      }
    } finally {busy=false;if(isOpen()&&ticket!==epoch)read(true);}
  }
  async function showDiff(repo,path,staged,button) {
    const ticket=++diffEpoch, requested=card;
    panel.querySelectorAll('.wp-file').forEach(b=>b.classList.toggle('selected',b===button));
    let pre=panel.querySelector('.wp-diff');if(!pre){pre=document.createElement('pre');pre.className='wp-diff';panel.querySelector('.wp-detail').appendChild(pre);}
    pre.textContent='正在读取差异…';
    try{
      const value=await request('/api/workspace/diff?'+new URLSearchParams({card:requested,repo,path,staged}));
      if(ticket!==diffEpoch||requested!==card||!isOpen())return;
      pre.innerHTML=(value.diff||'此部分没有差异').split('\n').map(line=>`<span class="${line.startsWith('+')?'add':line.startsWith('-')?'del':line.startsWith('@@')?'hunk':''}">${esc(line)}</span>`).join('\n');
    }catch(error){if(ticket===diffEpoch)pre.textContent=error.message;}
  }
  document.addEventListener('keydown', e => {
    if (isOpen() && e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); showConversation(); }
  }, true);
  window.StrayWorkspace = {configure: value => {config = value; window.StrayProjectIDE?.configure(value);}, open, present, deactivate,
    refresh: () => read(false), isOpen, isActive: () => active};
})();
