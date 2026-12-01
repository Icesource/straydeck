/* DD-064: both surfaces edit the same serve-owned library, never localStorage. */
(() => {
  'use strict';
  let config={}, panel=null, rows=[], selected=null, session='', tag='', query='', onlyApplicable=true;
  let detailEpoch=0, listEpoch=0, editing=false, dirty=false, busy=false, trigger=null, pendingSave=null;
  const modes={always:'始终提供',on_demand:'按需读取',manual:'手动使用'};
  const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const el=s=>panel?.querySelector(s);
  async function request(body){
    const controller=new AbortController(), timer=setTimeout(()=>controller.abort(),30000);
    try{const r=await fetch((config.origin?.()||'')+'/api/context',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:controller.signal});
      const data=await r.json();if(!r.ok)throw Error(data.error||'请求失败');return data;
    }catch(error){throw Error(error.name==='AbortError'?'请求超时，请重试':error.message);}finally{clearTimeout(timer);}
  }
  function notice(message){const n=el('.cx-notice');if(n){n.textContent=message;n.hidden=!message;}}
  function discard(){return !dirty||window.confirm('有尚未保存的修改，确定放弃吗？');}
  function close(){if(busy||!discard())return;detailEpoch++;listEpoch++;panel?.close();panel?.remove();panel=null;trigger?.focus();}
  function chips(tags){return (tags||[]).map(t=>`<span class="cx-chip">${esc(t)}</span>`).join('');}
  function drawList(){
    const filtered=rows.filter(r=>(!tag||r.tags.includes(tag))&&(!session||!onlyApplicable||r.applicable));
    el('.cx-count').textContent=`${filtered.length} 条`;
    el('.cx-list').innerHTML=filtered.length?filtered.map(r=>`<button class="cx-item ${selected?.id===r.id?'selected':''}" data-id="${esc(r.id)}"><strong>${esc(r.title)}</strong><p>${esc(r.summary)}</p><div>${chips(r.tags)}</div><small>${r.enabled?modes[r.mode]:'已停用'}${r.error?' · 来源异常':''}${session?' · '+esc(r.reason):''}</small></button>`).join(''):'<div class="cx-empty">暂无匹配规则<br><small>新建一条，或从已有 Skill 收录。</small></div>';
    el('.cx-list').querySelectorAll('[data-id]').forEach(b=>b.onclick=()=>loadDetail(b.dataset.id));
    const tags=[...new Set(rows.flatMap(r=>r.tags))].sort();
    el('.cx-tags').innerHTML=`<button data-tag="" class="${tag?'':'selected'}">全部规则 <span>${rows.length}</span></button>`+tags.map(t=>`<button data-tag="${esc(t)}" class="${tag===t?'selected':''}">${esc(t)} <span>${rows.filter(r=>r.tags.includes(t)).length}</span></button>`).join('');
    el('.cx-tags').querySelectorAll('button').forEach(b=>b.onclick=()=>{tag=b.dataset.tag;drawList();});
  }
  async function refresh(){
    const node=panel, epoch=++listEpoch;
    try{const value=await request({action:'list',query,session});if(panel!==node||epoch!==listEpoch)return;
      if(session&&value.binding)session=value.binding.key;
      rows=value.items;drawList();
      if(session&&!value.binding)notice('会话尚未绑定或已结束：可浏览全局规则，暂不能保存会话选择。');
      else if(value.publication?.some(p=>p.error||p.stale))notice('内容已保存，指令尚未同步。查看规则设置后点击“重新分发”。');
    }catch(error){if(panel===node&&epoch===listEpoch)notice(error.message);}
  }
  async function loadDetail(id){
    if(busy||!discard())return;
    const epoch=++detailEpoch,node=panel;
    editing=false;dirty=false;el('.cx-detail').textContent='正在读取…';
    try{const value=await request({action:'read',id});if(node!==panel||epoch!==detailEpoch)return;selected=value;drawDetail();drawList();}
    catch(error){if(node===panel&&epoch===detailEpoch){el('.cx-detail').textContent=error.message;notice(error.message);}}
  }
  function renderBody(value){
    const lines=value.body.split('\n'), headings=value.outline||[], md=text=>config.markdown?.(text)||esc(text);
    if(!headings.length)return md(value.body);
    return md(lines.slice(0,headings[0].line).join('\n'))+headings.map((h,i)=>`<section data-section="${esc(h.id)}">${md(lines.slice(h.line,headings[i+1]?.line).join('\n'))}</section>`).join('');
  }
  function drawDetail(){
    if(!selected)return;
    const row=rows.find(r=>r.id===selected.id)||selected;
    el('.cx-detail').innerHTML=`<div class="cx-detail-head"><small>${selected.source_path?'外部 Skill · 原文件为准':'个人规则'} · v${selected.revision||1}</small><h2>${esc(selected.title)}</h2><p>${esc(selected.summary)}</p><div>${chips(selected.tags)}</div></div>${selected.sources?.length?`<details class="cx-source"><summary>来源依据 · ${selected.sources.length}</summary>${selected.sources.map(s=>`<div>${esc(s)}</div>`).join('')}</details>`:''}<div class="cx-facts"><span>${modes[selected.mode]}</span><span>${esc(selected.condition||'通用约定')}</span><span>${esc(selected.projects?.join('、')||'全部项目')}</span></div>${session?`<div class="cx-session"><label>当前会话 <select class="cx-choice"><option value="auto">自动适用</option><option value="include">补充使用</option><option value="exclude">排除推荐</option></select></label><small>${row.reads?.length?'已通过 Stray 读取：'+esc(row.reads.map(r=>r.section==='full'?'全文':r.section).join('、')):'尚无当前版本的读取记录'}。排除不会撤回已进入上下文的内容。</small></div>`:''}<div class="cx-actions"><button class="btn cx-edit">编辑设置${selected.source_path?'':'与正文'}</button><button class="btn cx-history">修改历史</button><button class="btn cx-enabled">${selected.enabled?'停用':'启用'}</button></div>${selected.source_path?`<p class="cx-source">来源：${esc(selected.source_path)}<br>正文请在源文件修改；库中的设置不覆盖 Skill 自身限制。<br><button class="btn cx-source-open">打开源文件</button></p>`:''}${selected.characters>2000?'<p class="cx-hint">完整文档 · Agent 可按章节读取，不会自动注入全文。</p>':''}<details class="cx-outline" ${selected.outline.length?'':'hidden'}><summary>章节目录 · ${selected.outline.length}</summary>${selected.outline.map(h=>`<button data-line="${h.line}" style="padding-left:${(h.level-1)*12}px">${esc(h.title)}</button>`).join('')}</details><article class="cx-body">${renderBody(selected)}</article>`;
    el('.cx-edit').onclick=()=>edit(selected);
    if(session){el('.cx-edit').hidden=true;el('.cx-enabled').hidden=true;}
    el('.cx-enabled').onclick=async()=>{if(busy)return;await save({...selected,enabled:!selected.enabled});};
    el('.cx-history').onclick=history;
    const sourceOpen=el('.cx-source-open');if(sourceOpen)sourceOpen.onclick=async()=>{try{await request({action:'open-source',id:selected.id});}catch(e){notice(e.message);}};
    const choice=el('.cx-choice');if(choice){choice.value=row.choice||'auto';choice.onchange=async()=>{try{await request({action:'choose',session,id:selected.id,choice:choice.value});await refresh();}catch(e){notice(e.message);}};}
    el('.cx-outline').querySelectorAll('button').forEach(b=>b.onclick=()=>{
      const index=selected.outline.findIndex(h=>h.line===Number(b.dataset.line));
      const heading=el('.cx-body').querySelectorAll('[data-section]')[index];
      if(heading)heading.scrollIntoView({block:'start'});
    });
  }
  function edit(value={}){
    if(busy)return;selected=value;editing=true;dirty=false;++detailEpoch;
    const field=(name,label,content,extra='')=>`<label>${label}<input name="${name}" value="${esc(content)}" ${extra}></label>`;
    el('.cx-detail').innerHTML=`<form class="cx-form"><h2>${value.id?'编辑规则':'新建规则'}</h2>${field('title','名称',value.title||'','required')}
      <label>摘要 <small>最多 300 字 · 说明何时使用</small><textarea name="summary" rows="3" required>${esc(value.summary||'')}</textarea></label>
      ${field('tags','标签 · 逗号分隔',value.tags?.join('，')||'')}${field('condition','适用条件',value.condition||'')}${field('projects','项目根目录 · 逗号分隔，留空为全局',value.projects?.join(', ')||'')}
      <label>加载方式<select name="mode">${Object.entries(modes).map(([v,t])=>`<option value="${v}" ${v===(value.mode||'on_demand')?'selected':''}>${t}</option>`).join('')}</select></label>
      <p class="cx-hint">常驻正文限单条 1,000 字、合计 4,000 字；超限仍保存内容，但需调整后分发。</p><label class="cx-inline"><input type="checkbox" name="enabled" ${value.enabled!==false?'checked':''}>启用规则</label>
      ${value.source_path?`<p class="cx-source">引用 ${esc(value.source_path)}<br>正文保留在原文件中。</p>`:`<label>完整正文 <small>建议 2,000 字以内；长文可按章节读取</small><textarea name="body" class="cx-editor" required>${esc(value.body||'')}</textarea></label>`}
      <div class="cx-actions"><button class="btn cx-primary" type="submit">保存规则</button><button class="btn cx-cancel" type="button">取消</button></div></form>`;
    el('.cx-form').oninput=()=>{dirty=true;};
    el('.cx-cancel').onclick=()=>{if(!discard())return;dirty=false;editing=false;if(selected.id)drawDetail();else el('.cx-detail').innerHTML='<div class="cx-empty">选择一条规则查看内容</div>';};
    el('.cx-form').onsubmit=async ev=>{
      ev.preventDefault();const f=new FormData(ev.target);const split=x=>String(x||'').split(/[,，\n]/).map(s=>s.trim()).filter(Boolean);
      await save({...value,title:f.get('title'),summary:f.get('summary'),body:f.get('body')||'',tags:split(f.get('tags')),projects:split(f.get('projects')),condition:f.get('condition'),mode:f.get('mode'),enabled:f.has('enabled')});
    };
    el('[name=title]').focus();
  }
  async function save(rule){
    if(busy)return;busy=true;const node=panel;
    panel.querySelectorAll('button').forEach(b=>b.disabled=true);
    const serialized=JSON.stringify(rule);
    if(!pendingSave||pendingSave.serialized!==serialized)pendingSave={serialized,id:crypto.randomUUID()};
    try{const value=await request({action:'put',rule,operation_id:pendingSave.id});if(panel!==node)return;pendingSave=null;
      dirty=false;editing=false;busy=false;await refresh();await loadDetail(value.id);
      notice(value.publication?.ok?'已保存。常驻指令已分发，新会话加载；按需查询可立即获得更新。':'已保存，分发未完成：'+(value.publication?.targets||[]).filter(t=>t.error).map(t=>t.error).join('；'));
    }catch(error){if(panel===node)notice(error.message);}finally{busy=false;panel?.querySelectorAll('button').forEach(b=>b.disabled=false);}
  }
  async function history(){
    const epoch=++detailEpoch,id=selected.id,node=panel;
    try{const value=await request({action:'history',id});if(panel!==node||epoch!==detailEpoch)return;
      el('.cx-detail').innerHTML='<h2>修改历史</h2><button class="btn cx-back">返回规则</button>'+value.items.map(r=>`<details class="cx-version"><summary>v${r.revision} · ${esc(new Date(r.updated_at*1000).toLocaleString())} · ${esc(r.title)}</summary><p>${esc(r.summary)}</p><div>${chips(r.tags)}</div><pre class="cx-body">${esc(r.source_path?'外部引用：'+r.source_path+'（仅保留设置历史）':r.body)}</pre></details>`).join('');
      el('.cx-back').onclick=()=>loadDetail(id);
    }catch(error){if(panel===node)notice(error.message);}
  }
  async function sources(){
    if(!discard())return;const epoch=++detailEpoch,node=panel;editing=false;dirty=false;
    try{const data=await request({action:'sources'});if(panel!==node||epoch!==detailEpoch)return;
      el('.cx-detail').innerHTML='<h2>收录已有 Skill</h2><p class="cx-hint">引用原文件，不复制正文。手动调用限制会保留。</p>'+data.items.map((s,i)=>`<button class="cx-source-item" data-source="${i}"><strong>${esc(s.title)}</strong><small>${esc(s.path)}</small><span>${s.manual?'仅手动使用':'可按需读取'}</span></button>`).join('');
      el('.cx-detail').querySelectorAll('[data-source]').forEach(b=>b.onclick=()=>{const s=data.items[Number(b.dataset.source)];edit({title:s.title,source_path:s.path,mode:s.manual?'manual':'on_demand',enabled:true});});
    }catch(error){if(panel===node)notice(error.message);}
  }
  async function open(current=false,event){
    if(panel){panel.focus();return;}trigger=event?.currentTarget||document.activeElement;
    session=current?(config.session?.()||''):'';tag='';query='';selected=null;dirty=false;editing=false;onlyApplicable=true;
    const node=document.createElement('dialog');node.className='cx-panel';node.setAttribute('aria-label',current?'当前会话上下文':'上下文库');panel=node;
    node.innerHTML=`<header><div><small>PERSONAL CONTEXT</small><h1>${current?'当前会话上下文':'上下文库'}</h1><p>${current?'按任务查找约定 · 当前主会话与 fork 分别管理':'让每次积累，成为下次任务可用的约定'}</p></div><button class="btn cx-close">关闭</button></header><div class="cx-toolbar"><form class="cx-search"><input aria-label="搜索规则" placeholder="搜索标题、标签或正文"><button class="btn">搜索</button></form><span class="cx-count"></span>${current?'<label class="cx-inline"><input type="checkbox" class="cx-filter" checked>只看候选适用</label><button class="btn cx-global">管理全部</button>':'<button class="btn cx-sources">收录 Skill</button><button class="btn cx-publish">重新分发</button><button class="btn cx-new cx-primary">＋ 新建规则</button>'}</div><div class="cx-notice" role="status" hidden></div><div class="cx-columns"><nav class="cx-tags" aria-label="规则标签"></nav><section class="cx-list"></section><section class="cx-detail"><div class="cx-empty">选择一条规则查看内容<br><small>短约定常驻，长文按需读取。</small></div></section></div>`;
    document.body.appendChild(node);node.showModal();
    node.oncancel=ev=>{ev.preventDefault();close();};el('.cx-close').onclick=close;
    node.addEventListener('keydown',ev=>ev.stopPropagation());
    el('.cx-search').onsubmit=ev=>{ev.preventDefault();query=el('.cx-search input').value;refresh();};
    if(current){el('.cx-filter').onchange=ev=>{onlyApplicable=ev.target.checked;drawList();};el('.cx-global').onclick=()=>{if(!discard())return;dirty=false;close();open(false);};}
    else{el('.cx-new').onclick=()=>{if(discard())edit();};el('.cx-sources').onclick=sources;el('.cx-publish').onclick=async()=>{try{const p=await request({action:'publish'});notice(p.ok?'分发完成，新会话加载。':p.targets.filter(t=>t.error).map(t=>t.error).join('；'));}catch(e){notice(e.message);}};}
    if(current&&!session)notice('当前会话尚未绑定；暂时展示全局规则。');await refresh();
  }
  window.StrayContext={configure:c=>config=c,open,isOpen:()=>!!panel};
})();
