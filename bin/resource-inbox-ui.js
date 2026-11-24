/* One resource feed, projected into the work surface without taking terminal focus. */
(() => {
  'use strict';
  let config={}, feed={items:[],unread_count:0,tracking_count:0,pending_count:0}, panel=null;
  let flight=null, queued=false, observer=null, observed=null, feedError='';
  const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const safeUrl=value=>{try{const u=new URL(value);return /^https?:$/.test(u.protocol)?u.href:'';}catch{return '';}};
  const date=value=>value?new Date(value*1000).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}):'等待首次检查';
  const terminal=w=>['merged','closed'].includes(w.facts?.status);
  async function request(path,body){
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),15000);
    try{
      const r=await fetch((config.origin?.()||'')+path,{signal:controller.signal,...(body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})});
      const data=await r.json();if(!r.ok)throw new Error(data.error||'读取失败');return data;
    }catch(e){if(e.name==='AbortError')throw new Error('请求超时，请重试');throw e;}
    finally{clearTimeout(timer);}
  }
  let readingAll=false;
  function setUnread(value){
    feed.unread_count=Number(value)||0;
    document.querySelectorAll('[data-resource-inbox-count]').forEach(el=>{el.textContent=feed.unread_count||'';});
  }
  function entry(){
    return `<button class="resource-inbox-entry" onclick="StrayResourceInbox.open(event)"><span class="ri-dot"></span>动态 <b data-resource-inbox-count>${feed.unread_count||''}</b><span class="ri-entry-note">MR / CI</span></button><div class="resource-inbox-inline"></div>`;
  }
  function caption(){
    if(feedError)return feedError;
    if(feed.pending_count)return `正在检查 ${feed.pending_count} 个 MR`;
    if(feed.error_count)return `${feed.error_count} 个 MR 检查异常`;
    return feed.tracking_count?`跟踪 ${feed.tracking_count} 个 MR · 暂无新变化`:'暂无关联 MR';
  }
  const noticeOwner=row=>(row.cards||[]).find(c=>c.work_state==='active'&&c.current_session_id);
  const noticeIcon=paths=>`<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${paths}</svg>`;
  function noticeRows(){
    return (feed.items||[]).map(row=>{
      const owner=noticeOwner(row),repo=row.repo||'';
      return `<article class="ri-notice ${esc(row.tone)}"><button class="ri-notice-open" data-message="${row.id}"><small><span class="ri-notice-owner">${esc(owner?.name||row.cards?.[0]?.name||'MR 更新')}</span><time>${esc(date(row.created_at))}</time></small><strong>${esc(row.title)}</strong><span>${esc(row.summary)}</span></button><footer><span class="ri-notice-repo" title="${esc(repo)}">${esc(repo.split('/').filter(Boolean).pop()||'仓库未知')}</span><div class="ri-notice-actions"><button data-open-mr="${row.id}" aria-label="打开 MR" title="打开 MR" ${safeUrl(row.url)?'':'disabled'}>${noticeIcon('<path d="M14 3h7v7m0-7L10 14"/><path d="M10 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5"/>')}</button><button data-open-card="${row.id}" aria-label="跳转到对应会话" title="${owner?'跳转到会话：'+esc(owner.name):'关联卡片当前无法打开会话'}" ${owner?'':'disabled'}>${noticeIcon('<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3m6 0h4"/>')}</button><button class="ri-notice-read" data-read="${row.id}" aria-label="标为已读" title="标为已读">${noticeIcon('<path d="m5 12 4 4L19 6"/>')}</button></div></footer></article>`;
    }).join('');
  }
  function paintNotices(){
    document.querySelectorAll('.ri-notices').forEach(box=>{
      const html=noticeRows();if(box.innerHTML!==html)box.innerHTML=html;
      box.querySelectorAll('[data-message]').forEach(b=>b.onclick=e=>open(e,{message:Number(b.dataset.message)}));
      box.querySelectorAll('[data-open-mr]').forEach(b=>b.onclick=e=>{
        e.stopPropagation();const row=feed.items.find(r=>r.id===Number(b.dataset.openMr)),url=safeUrl(row?.url);
        if(url)config.openUrl?.(url);
      });
      box.querySelectorAll('[data-open-card]').forEach(b=>b.onclick=e=>{
        e.stopPropagation();const row=feed.items.find(r=>r.id===Number(b.dataset.openCard)),owner=row&&noticeOwner(row);
        if(owner)config.openCard?.(owner);
      });
      box.querySelectorAll('[data-read]').forEach(b=>b.onclick=async e=>{
        e.stopPropagation();b.disabled=true;
        try{await request('/api/resource-inbox/read',{ids:[Number(b.dataset.read)]});await refresh();}
        catch(error){b.disabled=false;config.notify?.(error.message);}
      });
    });
    document.querySelectorAll('.ri-feed-caption').forEach(el=>{el.textContent=caption();el.hidden=!!feed.items?.length&&!feedError;});
    document.querySelectorAll('.ri-read-all').forEach(b=>{b.disabled=readingAll||!feed.items?.length;b.onclick=readAll;});
    setUnread(feed.unread_count);
  }
  function readAllButton(){
    return `<button class="ri-read-all" title="全部标为已读" aria-label="全部标为已读">${noticeIcon('<path d="m3 12 4 4L17 6m-6 10 2 2L23 8"/>')}</button>`;
  }
  async function readAll(event){
    event?.stopPropagation();
    const through= Math.max(0,...(feed.items||[]).map(r=>Number(r.id)));
    if(readingAll||!through)return;
    readingAll=true;paintNotices();
    try{await request('/api/resource-inbox/read',{through_id:through});await refresh();}
    catch(error){config.notify?.(error.message);}
    finally{readingAll=false;paintNotices();}
  }
  function attach(){
    const modal=document.getElementById('termModal'),side=modal?.querySelector('.termside');
    if(!side)return;
    let rail=modal.querySelector('.resource-notifications');
    if(!rail){
      rail=document.createElement('aside');rail.className='resource-notifications';rail.setAttribute('aria-label','工作动态');
      rail.innerHTML='<header><span>工作动态</span><button onclick="StrayResourceInbox.open(event)">全部 <b data-resource-inbox-count></b> ↗</button>'+readAllButton()+'</header><div class="ri-notices" aria-live="polite"></div><button class="ri-feed-caption" onclick="StrayResourceInbox.open(event,{tab:\'watches\'})"></button>';
      modal.append(rail);
    }
    const inline=side.querySelector('.resource-inbox-inline');
    if(inline&&!inline.firstChild)inline.innerHTML='<div class="ri-inline-actions">'+readAllButton()+'</div><div class="ri-notices" aria-live="polite"></div><button class="ri-feed-caption" onclick="StrayResourceInbox.open(event,{tab:\'watches\'})"></button>';
    if(observed!==side){observer?.disconnect();observer=new ResizeObserver(place);observer.observe(side);observed=side;}
    place();paintNotices();
  }
  function place(){
    const side=document.querySelector('#termModal .termside'),rail=document.querySelector('.resource-notifications');
    if(!side||!rail)return;
    const rect=side.getBoundingClientRect(),wide=document.body.classList.contains('surface-mode')&&rect.left>=206;
    rail.hidden=!wide;
    const inline=side.querySelector('.resource-inbox-inline');if(inline)inline.hidden=wide;
    if(wide){const width=Math.min(248,rect.left-28);Object.assign(rail.style,{left:`${rect.left-width-14}px`,top:`${rect.top+14}px`,width:`${width}px`,maxHeight:`${Math.max(180,rect.height-80)}px`});}
  }
  async function refresh(){
    if(flight){queued=true;return flight;}
    flight=(async()=>{
      try{
        const next=await request('/api/resource-inbox/feed');
        if(!Array.isArray(next.items))throw new Error('动态暂不可用');
        feed=next;feedError='';attach();paintNotices();panel?.reload();
      }catch(e){feedError=e.message;attach();paintNotices();}
      finally{flight=null;if(queued){queued=false;refresh();}}
    })();return flight;
  }
  function close(){if(!panel)return;const previous=panel;panel=null;previous.node.close();previous.node.remove();if(previous.trigger?.isConnected)previous.trigger.focus();}
  function open(event,options={}){
    event?.preventDefault();event?.stopPropagation();close();attach();
    const node=document.createElement('dialog');
    node.className='ri-panel';node.setAttribute('aria-label','动态详情');
    node.innerHTML='<header><strong>工作动态</strong><button class="ri-refresh" title="刷新" aria-label="刷新">↻</button><button class="ri-close" aria-label="关闭">关闭</button></header><nav><button data-filter="unread">未读</button><button data-filter="all">全部消息</button><button data-filter="watches">正在跟踪</button></nav><p class="ri-error" role="status"></p><div class="ri-layout"><div class="ri-list"></div><section class="ri-preview"></section></div>';
    const state={node,trigger:event?.currentTarget,tab:options.tab||'unread',selected:options.message||options.url||null,data:{items:[],watches:[]},before:null,loading:false,again:false};panel=state;
    const list=node.querySelector('.ri-list'),preview=node.querySelector('.ri-preview'),error=node.querySelector('.ri-error');
    const current=()=>panel===state;
    function link(url,label){const b=document.createElement('button');b.className='ri-link';b.textContent=label;b.disabled=!safeUrl(url);b.onclick=()=>config.openUrl?.(safeUrl(url));return b;}
    function detail(row,watch){
      const box=document.createElement('div');box.className='ri-detail';
      for(const c of row.cards||[]){const b=document.createElement('button');b.className='ri-link ri-owner';b.textContent=c.name||'打开卡片';b.disabled=c.work_state!=='active'||!c.current_session_id;b.onclick=()=>{close();config.openCard?.(c);};box.append(b);}
      const facts=row.facts||{};box.append(link(watch?(facts.url||row.artifact.url):row.url,'打开 MR ↗'));
      if(watch){
        const labels={passed:'通过',failed:'失败',running:'进行中',approved:'已通过',pending:'等待中',open:'有未解决讨论',closed:'已解决',unknown:'未知',waived:'无需检查'};
        const dl=document.createElement('dl');dl.className='ri-facts';
        dl.innerHTML=`<dt>MR</dt><dd>${esc({pending:'进行中',merged:'已合并 · 已停止检查',closed:'已关闭 · 已停止检查'}[facts.status]||'等待首次检查')}</dd>`;
        for(const [key,label] of [['ci','CI'],['review','评审'],['comments','评论']]){const g=facts.gates?.[key]||{};dl.innerHTML+=`<dt>${label}</dt><dd>${esc(g.summary||labels[g.state]||'等待首次检查')}</dd>`;}
        box.append(dl);
        if(facts.ci){const p=document.createElement('small');p.textContent='提交 '+facts.ci.commit.slice(0,12);box.append(p);}
        const errors=[row.error,...Object.values(facts.errors||{})].filter(Boolean);
        if(errors.length){const p=document.createElement('p');p.className='ri-error';p.textContent='状态可能过期：'+errors.join('；');box.append(p);}
      }else{
        if(row.ai_summary){const p=document.createElement('p');p.className='ri-ai';p.textContent='AI 归纳 · '+row.ai_summary;box.append(p);}
        for(const change of row.changes||[]){const section=document.createElement('section');section.className='ri-change';section.innerHTML=`<strong>${esc(change.text)}</strong>${change.author?`<small>${esc(change.author)}</small>`:''}${change.commit?`<small>提交 ${esc(change.commit.slice(0,12))}</small>`:''}`;if(change.issues?.length){const ul=document.createElement('ul');ul.className='ri-failed-checks';for(const issue of change.issues){const li=document.createElement('li');li.append(link(issue.url,issue.name+' · '+issue.state));ul.append(li);}section.append(ul);}if(change.detail){const p=document.createElement('p');p.textContent=change.detail;section.append(p);}if(safeUrl(change.url))section.append(link(change.url,change.kind==='ci'?'查看检查 ↗':'查看评论 ↗'));box.append(section);}
        const b=document.createElement('button');b.className='ri-read ri-link';b.textContent=row.read_at?'已读':'标为已读';b.disabled=!!row.read_at;
        b.onclick=async()=>{b.disabled=true;error.textContent='';try{await request('/api/resource-inbox/read',{ids:[row.id]});if(!current())return;await refresh();await load();}catch(e){if(current()){error.textContent=e.message;b.disabled=false;}}};box.append(b);
      }return box;
    }
    function render(){
      const scroll=list.scrollTop,detailScroll=preview.scrollTop;list.replaceChildren();preview.replaceChildren();
      node.querySelectorAll('[data-filter]').forEach(b=>b.classList.toggle('on',b.dataset.filter===state.tab));
      const watching=state.tab==='watches';
      const rows=watching?state.data.watches:state.data.items.filter(r=>state.tab!=='unread'||!r.read_at);
      const active=watching?rows.filter(w=>!terminal(w)):rows;
      function append(row,container=list){
        const key=watching?row.artifact.url:row.id,wrap=document.createElement('article');wrap.className='ri-row';
        const title=watching?(row.facts.title||row.artifact.title||'MR'):row.title;
        const description=watching?(row.error?'检查异常':terminal(row)?'已结束':row.checked_at?'已跟踪 · '+date(row.checked_at):'等待首次检查'):(row.changes||[]).map(c=>c.text).slice(0,2).join(' · ');
        const b=document.createElement('button');b.className='ri-row-open';b.setAttribute('aria-expanded',String(state.selected===key));
        b.innerHTML=`<small>${esc(row.cards?.[0]?.name||'MR')}<time>${esc(date(watching?row.checked_at:row.created_at))}</time></small><strong>${!watching&&!row.read_at?'<i></i>':''}${esc(title)}</strong><span>${esc(description)}</span>`;
        b.onclick=()=>{state.selected=key;preview.scrollTop=0;render();};wrap.append(b);
        if(state.selected===key){
          b.classList.add('selected');const heading=document.createElement('h3');heading.textContent=title;
          preview.append(heading,detail(row,watching));
        }
        container.append(wrap);
      }
      active.forEach(row=>append(row));
      if(!active.length){const p=document.createElement('p');p.className='ri-empty';p.textContent=watching?'当前没有进行中的 MR':state.tab==='unread'?'没有新变化':'暂无消息';list.append(p);}
      if(watching&&rows.length>active.length){const history=document.createElement('details');history.className='ri-ended';history.innerHTML=`<summary>已结束 ${rows.length-active.length}</summary>`;rows.filter(terminal).forEach(row=>append(row,history));history.open=rows.some(row=>terminal(row)&&state.selected===row.artifact.url);list.append(history);}
      if(!watching&&state.before){const more=document.createElement('button');more.className='ri-link';more.textContent='更早消息';more.onclick=()=>load(true);list.append(more);}
      if(!preview.firstChild){const p=document.createElement('p');p.className='ri-empty';p.textContent='选择一项查看详情';preview.append(p);}
      list.scrollTop=scroll;
      preview.scrollTop=detailScroll;
    }
    async function load(append=false){
      if(state.loading){state.again=true;return;}state.loading=true;error.textContent='正在读取…';
      try{
        const q=new URLSearchParams();if(state.tab==='unread')q.set('unread','1');if(append&&state.before)q.set('before',state.before);
        const next=await request('/api/resource-inbox?'+q);if(!current())return;
        if(!Array.isArray(next.items)||!Array.isArray(next.watches))throw new Error('动态暂不可用，请重试');
        state.data={...next,items:append?[...state.data.items,...next.items]:next.items};state.before=next.next_before;error.textContent='';setUnread(next.unread_count);render();
      }catch(e){if(current())error.textContent=e.message;}finally{state.loading=false;if(state.again&&current()){state.again=false;load();}}
    }
    state.reload=()=>load();node.querySelector('.ri-refresh').onclick=()=>{refresh();load();};node.querySelector('.ri-close').onclick=close;
    node.querySelectorAll('[data-filter]').forEach(b=>b.onclick=()=>{if(state.loading)return;state.tab=b.dataset.filter;state.selected=null;load();});
    node.addEventListener('cancel',e=>{e.preventDefault();close();});
    node.addEventListener('click',e=>{if(e.target===node){const r=node.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)close();}});
    document.body.append(node);node.showModal();load();
    // Explicit opening may focus its close control. Incoming notices never do.
    node.querySelector('.ri-close').focus();
  }
  function configure(c){
    config=c;const style=document.createElement('style');style.textContent=`
.resource-inbox-entry{display:flex;align-items:center;gap:7px;width:100%;margin-top:10px;padding:9px 0 0;border:0;border-top:1px solid var(--hair);background:none;color:var(--ink-dim);text-align:left;cursor:pointer;font:11px var(--sans)}.resource-inbox-entry b{color:var(--needs);font:10px var(--mono)}.ri-dot{width:5px;height:5px;border-radius:50%;background:var(--run)}.ri-entry-note{margin-left:auto;color:var(--ink-faint);font:9px var(--mono)}
.resource-notifications{position:fixed;z-index:74;overflow:auto;color:var(--ink)}.resource-notifications[hidden],.resource-inbox-inline[hidden]{display:none}.resource-notifications>header{display:flex;align-items:center;justify-content:space-between;margin:0 2px 12px;color:var(--ink);font:600 13px var(--sans);letter-spacing:.5px}.resource-notifications>header button,.ri-feed-caption{border:0;background:transparent;color:var(--ink-faint);font:10px var(--sans);cursor:pointer}.resource-notifications>header>span{margin-right:auto}.resource-notifications>header{gap:8px}.ri-read-all{display:grid;place-items:center;width:26px;height:26px;border:0;border-radius:5px;background:none;color:var(--ink-dim);cursor:pointer}.ri-read-all svg{width:16px;height:16px}.ri-read-all:hover:not(:disabled){color:var(--run);background:var(--bg-row-hover)}.ri-read-all:disabled{opacity:.35;cursor:default}.ri-inline-actions{display:flex;justify-content:flex-end}.resource-inbox-inline{padding-top:8px}.resource-inbox-inline .ri-notices{max-height:210px;overflow:auto}.ri-feed-caption{text-align:left;line-height:1.6;padding:4px 0}.ri-feed-caption:hover{color:var(--run)}.ri-notice{position:relative;margin-bottom:8px;border:1px solid rgba(255,255,255,.08);border-left:2px solid var(--run);border-radius:9px;background:rgba(20,20,25,.78);backdrop-filter:blur(22px);-webkit-backdrop-filter:blur(22px);box-shadow:0 8px 24px #0002}.ri-notice.bad{border-left-color:var(--needs)}.ri-notice-open{display:block;text-align:left;border:0;background:none;color:var(--ink);padding:11px 12px;width:100%;cursor:pointer}.ri-notice small,.ri-row-open small{display:flex;gap:8px;color:var(--ink-faint);font:9px var(--sans);line-height:1.4}.ri-notice time,.ri-row-open time{margin-left:auto;white-space:nowrap;font:8px var(--mono)}.ri-notice strong,.ri-row-open strong{display:block;font-size:12px;font-weight:550;line-height:1.5;margin:7px 0 4px;padding-right:12px;overflow-wrap:anywhere}.ri-notice-open>span,.ri-row-open>span{display:block;color:var(--ink-dim);font-size:11px;line-height:1.6}.ri-notice-owner{min-width:0;overflow-wrap:anywhere;color:var(--ink-dim);font:550 11px/1.5 var(--sans)}.ri-notice footer{display:flex;align-items:center;gap:8px;padding:0 8px 8px 12px}.ri-notice-repo{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ink-faint);font:10px var(--mono)}.ri-notice-actions{display:flex;gap:2px;margin-left:auto;flex-shrink:0}.ri-notice-actions button{display:grid;place-items:center;width:26px;height:26px;padding:5px;border:0;border-radius:5px;background:transparent;color:var(--ink-faint);cursor:pointer}.ri-notice-actions svg{width:15px;height:15px}.ri-notice-actions button:hover:not(:disabled){color:var(--run);background:var(--bg-row-hover)}.ri-notice-actions button:disabled{opacity:.35;cursor:default}.ri-notice button:focus-visible{outline:1px solid var(--run);outline-offset:2px}

.ri-panel{position:fixed;inset:0;margin:auto;width:960px;height:min(720px,82vh);z-index:88;box-sizing:border-box;max-width:calc(100vw - 40px);max-height:82vh;display:flex;flex-direction:column;border:1px solid var(--hair);border-radius:12px;background:rgba(22,23,29,.97);backdrop-filter:blur(24px);-webkit-backdrop-filter:blur(24px);color:var(--ink);box-shadow:0 18px 55px #0006;padding:24px}.ri-panel::backdrop{background:rgba(0,0,0,.42);backdrop-filter:blur(5px);-webkit-backdrop-filter:blur(5px)}.ri-panel>header{display:flex;align-items:center;gap:10px;margin-bottom:12px}.ri-panel>header strong{font:600 18px var(--sans)}.ri-panel>header button{border:0;background:none;color:var(--ink-dim);font-size:17px;cursor:pointer}.ri-refresh{margin-left:auto}.ri-panel nav{display:flex;gap:16px;border-bottom:1px solid var(--hair);padding:0 0 8px}.ri-panel nav button{border:0;background:none;color:var(--ink-faint);font:13px var(--sans);cursor:pointer;padding:3px 0}.ri-panel nav button.on{color:var(--run)}.ri-error{font-size:11px;color:var(--needs);line-height:1.6}.ri-error:empty{display:none}.ri-layout{display:grid;grid-template-columns:minmax(220px,35%) minmax(0,1fr);flex:1;min-height:0;margin-top:16px}.ri-list{min-height:0;overflow:auto;padding-right:16px}.ri-preview{min-width:0;overflow:auto;border-left:1px solid var(--hair);padding-left:24px}.ri-preview>h3{font:600 16px var(--sans);line-height:1.5;margin:0 0 16px;overflow-wrap:anywhere}.ri-row-open.selected{background:var(--bg-row-hover);box-shadow:inset 2px 0 var(--run)}.ri-panel .ri-detail,.ri-panel .ri-change strong,.ri-panel .ri-facts{font-size:13px}.ri-panel .ri-link{font-size:12px}.ri-panel .ri-close{font-size:13px;padding:7px 12px;border:1px solid var(--hair);border-radius:7px}.ri-panel .ri-row-open{padding:12px 10px}.ri-panel .ri-row-open strong{font-size:13px}@media(max-width:640px){.ri-panel{padding:16px}.ri-layout{grid-template-columns:1fr;grid-template-rows:minmax(100px,35%) minmax(0,1fr)}.ri-list{padding-right:0}.ri-preview{border-left:0;border-top:1px solid var(--hair);padding:16px 0 0}}.ri-row{border-bottom:1px solid var(--hair-soft)}.ri-row-open{width:100%;padding:12px 3px;text-align:left;border:0;background:none;color:var(--ink);cursor:pointer}.ri-row-open:hover{background:var(--bg-row-hover)}.ri-row-open i{display:inline-block;width:5px;height:5px;border-radius:50%;background:var(--needs);margin-right:6px}.ri-detail{padding:0 4px 14px;font-size:11px;line-height:1.65}.ri-link{border:0;background:none;color:var(--run);font:10px var(--sans);padding:5px 8px 5px 0;cursor:pointer;text-align:left}.ri-link:disabled{color:var(--ink-faint);cursor:default}.ri-owner{display:block}.ri-facts{display:grid;grid-template-columns:34px 1fr;gap:7px;font-size:11px}.ri-facts dt{color:var(--ink-faint)}.ri-facts dd{margin:0}.ri-change{padding:10px 0;border-top:1px solid var(--hair-soft)}.ri-change strong{font-size:11px}.ri-change small{display:block;color:var(--ink-faint);font-size:9px}.ri-failed-checks{padding-left:14px;margin:6px 0}.ri-failed-checks li{margin:3px 0}.ri-change p,.ri-ai{white-space:pre-wrap;overflow-wrap:anywhere;margin:6px 0}.ri-ai{border-left:2px solid var(--run);padding-left:8px;color:var(--ink-dim)}.ri-empty,.ri-ended summary{padding:15px 3px;color:var(--ink-faint);font-size:11px}.ri-ended summary{cursor:pointer}.ri-panel button:focus-visible,.resource-notifications button:focus-visible{outline:1px solid var(--run);outline-offset:2px}
`;document.head.append(style);
    window.addEventListener('resize',place);
    document.addEventListener('keydown',e=>{if(panel&&e.key==='Escape'){e.preventDefault();e.stopImmediatePropagation();close();}},true);
  }
  async function track(event,card,url){event?.stopPropagation();try{await request('/api/resource-inbox/track',{card,url});refresh();open(event,{tab:'watches',url});}catch(e){config.notify?.(e.message);}}
  window.StrayResourceInbox={configure,entry,attach,open,setUnread,track,refresh};
})();
