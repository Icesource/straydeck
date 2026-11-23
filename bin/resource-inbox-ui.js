/* Resource changes are independent of terminal activity and acknowledgement. */
(() => {
  'use strict';
  let config = {}, count = 0, dialog = null, generation = 0;
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const safeUrl = value => { try { const u=new URL(value); return ['https:','http:'].includes(u.protocol)?u.href:''; } catch { return ''; } };
  const date = value => value ? new Date(value*1000).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}) : '尚未检查';
  async function request(path, body) {
    const controller=new AbortController(), timer=setTimeout(()=>controller.abort(),15000);
    try {
      const r=await fetch((config.origin?.()||'')+path,{signal:controller.signal,...(body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})});
      const data=await r.json();
      if(!r.ok)throw new Error(data.error||'读取失败');
      return data;
    } catch(e) { if(e.name==='AbortError')throw new Error('请求超时，请重试'); throw e; }
    finally { clearTimeout(timer); }
  }
  function setUnread(value) {
    count=Number(value)||0;
    document.querySelectorAll('[data-resource-inbox-count]').forEach(el=>{el.textContent=count?String(count):'';});
  }
  function entry() {
    return `<button class="resource-inbox-entry" onclick="StrayResourceInbox.open(event)"><span>收件箱</span><b data-resource-inbox-count>${count||''}</b><span class="ri-entry-note">MR · CI · 评论</span></button>`;
  }
  function open(event, options={}) {
    event?.preventDefault(); event?.stopPropagation();
    dialog?.close();
    const trigger=event?.currentTarget, token=++generation, d=document.createElement('dialog');dialog=d;
    d.className='context-source-picker resource-inbox-dialog';
    d.innerHTML='<header><div><h3>收件箱</h3><p>关联 MR 的变化，保留到你查看。</p></div><button class="btn ri-close">关闭</button></header><nav><button class="btn on" data-filter="unread">未读</button><button class="btn" data-filter="all">全部消息</button><button class="btn" data-filter="watches">正在跟踪</button><button class="btn ri-refresh">刷新</button></nav><p class="ri-error" role="status"></p><div class="ri-layout"><div class="ri-list"></div><section class="ri-detail"><p>选择一条消息查看详情。</p></section></div>';
    let data={items:[],watches:[]}, filter=options.tab||'unread', selected=null, before=null, loading=false;
    const list=d.querySelector('.ri-list'), detail=d.querySelector('.ri-detail'), error=d.querySelector('.ri-error');
    d.querySelector('.ri-close').onclick=()=>d.close();
    d.addEventListener('close',()=>{d.remove();if(dialog===d){dialog=null;generation++;if(trigger?.isConnected)trigger.focus();}},{once:true});
    d.addEventListener('click',e=>{if(e.target===d){const r=d.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)d.close();}});
    const current=()=>dialog===d&&token===generation&&d.open;
    function link(url,label) {
      const b=document.createElement('button');b.className='btn';b.textContent=label;b.disabled=!safeUrl(url);
      b.onclick=()=>config.openUrl?.(safeUrl(url)); return b;
    }
    function owners(cards) {
      const box=document.createElement('div');box.className='ri-owners';
      for(const c of cards||[]){
        const b=document.createElement('button');b.className='btn';b.textContent=c.name||c.id;
        b.disabled=c.work_state!=='active'||!c.current_session_id;
        b.title=b.disabled?'卡片已归档或暂无可打开会话':'';
        b.onclick=()=>{d.close();config.openCard?.(c);};box.append(b);
      }
      return box;
    }
    function show(row,watch=false) {
      selected=watch?row.resource_key:row.id;
      const facts=row.facts||{}, title=watch?(facts.title||row.artifact.title||'MR'):row.title;
      detail.innerHTML=`<h3>${esc(title)}</h3><p class="ri-meta">${esc(date(watch?row.checked_at:row.created_at))}</p>`;
      detail.append(owners(row.cards));
      detail.append(link(watch?(facts.url||row.artifact.url):row.url,'打开 MR'));
      if(watch){
        const labels={passed:'通过',failed:'失败',running:'进行中',approved:'已通过',pending:'等待中',open:'有未解决讨论',closed:'已解决',unknown:'未知',waived:'无需检查'};
        const dl=document.createElement('dl');dl.className='ri-facts';
        dl.innerHTML=`<dt>MR</dt><dd>${esc({pending:'进行中',merged:'已合并 · 已停止检查',closed:'已关闭 · 已停止检查'}[facts.status]||'等待首次检查')}</dd>`;
        for(const [key,label] of [['ci','CI'],['review','评审'],['comments','评论']]){
          const g=facts.gates?.[key]||{};dl.innerHTML+=`<dt>${label}</dt><dd>${esc(g.summary||labels[g.state]||'等待首次检查')}</dd>`;
        }
        detail.append(dl);
        if(facts.ci){const p=document.createElement('p');p.className='ri-meta';p.textContent='最近确认的提交 '+facts.ci.commit.slice(0,12);detail.append(p);}
        const errs=[row.error,...Object.values(facts.errors||{})].filter(Boolean);
        if(errs.length){const p=document.createElement('p');p.className='ri-error';p.textContent='状态可能过期：'+errs.join('；');detail.append(p);}
        else if(!['merged','closed'].includes(facts.status)&&row.checked_at&&Date.now()/1000-row.checked_at>600){const p=document.createElement('p');p.className='ri-error';p.textContent='已超过 10 分钟未更新，显示上次结果';detail.append(p);}
      }else{
        if(row.ai_summary){const p=document.createElement('p');p.className='ri-ai';p.textContent='AI 归纳 · '+row.ai_summary;detail.append(p);}
        for(const change of row.changes||[]){
          const section=document.createElement('section');section.className='ri-change';
          section.innerHTML=`<strong>${esc(change.text)}</strong>${change.author?`<small>${esc(change.author)}</small>`:''}${change.commit?`<small>提交 ${esc(change.commit.slice(0,12))}</small>`:''}`;
          if(change.detail){const p=document.createElement('p');p.textContent=change.detail;section.append(p);}
          if(safeUrl(change.url))section.append(link(change.url,change.kind==='ci'?'查看检查':'查看评论'));
          detail.append(section);
        }
        const read=document.createElement('button');read.className='btn ri-read';read.textContent=row.read_at?'已读':'标为已读';read.disabled=!!row.read_at;
        read.onclick=async()=>{
          read.disabled=true;error.textContent='';
          try{await request('/api/resource-inbox/read',{ids:[row.id]});if(!current())return;row.read_at=Date.now()/1000;setUnread(Math.max(0,count-1));render();show(row);}
          catch(e){if(current()){error.textContent=e.message;read.disabled=false;}}
        };detail.append(read);
      }
      list.querySelectorAll('[data-key]').forEach(b=>b.classList.toggle('selected',b.dataset.key===String(selected)));
    }
    function render(){
      list.replaceChildren();
      const rows=filter==='watches'?data.watches:data.items.filter(r=>filter!=='unread'||!r.read_at);
      if(!rows.length){const p=document.createElement('p');p.className='ri-empty';p.textContent=filter==='watches'?'尚无关联 MR。会话明确交付的 MR 会自动加入。':'暂无'+(filter==='unread'?'未读':'')+'消息';list.append(p);}
      for(const row of rows){
        const watch=filter==='watches', b=document.createElement('button');b.className='ri-row';b.dataset.key=String(watch?row.resource_key:row.id);
        const title=watch?(row.facts.title||row.artifact.title||'MR'):row.title;
        const description=watch?((row.error||Object.keys(row.facts.errors||{}).length)?'检查异常 · 可查看上次结果':{merged:'已合并 · 已停止检查',closed:'已关闭 · 已停止检查'}[row.facts.status]||(row.checked_at?'已跟踪 · '+date(row.checked_at):'等待首次检查')):(row.changes||[]).map(c=>c.text).slice(0,3).join(' · ');
        b.innerHTML=`<strong>${!watch&&!row.read_at?'<i aria-label="未读"></i>':''}${esc(title)}</strong><span>${esc(description)}</span><small>${esc((row.cards||[]).map(c=>c.name).join(' · '))}</small>`;
        b.onclick=()=>show(row,watch);list.append(b);
      }
      if(filter!=='watches'&&before){const more=document.createElement('button');more.className='btn';more.textContent='加载更早消息';more.onclick=()=>load(true);list.append(more);}
    }
    async function load(append=false){
      if(loading)return;loading=true;error.textContent='正在读取…';
      try{
        const query=new URLSearchParams();if(filter==='unread')query.set('unread','1');if(append&&before)query.set('before',before);
        const result=await request('/api/resource-inbox?'+query);
        if(!current())return;
        if(!Array.isArray(result.items)||!Array.isArray(result.watches))throw new Error('收件箱尚不可用，请重启服务后重试');
        data={...result,items:append?[...data.items,...result.items]:result.items};before=result.next_before;setUnread(result.unread_count);error.textContent='';render();
        if(options.url&&filter==='watches'){const match=data.watches.find(w=>w.artifact.url===options.url||w.facts.url===options.url);if(match)show(match,true);}
      }catch(e){if(current())error.textContent=e.message;}finally{loading=false;}
    }
    d.querySelector('.ri-refresh').onclick=()=>load();
    d.querySelectorAll('[data-filter]').forEach(b=>b.onclick=()=>{if(loading)return;filter=b.dataset.filter;selected=null;detail.innerHTML='<p>选择一项查看详情。</p>';d.querySelectorAll('[data-filter]').forEach(n=>n.classList.toggle('on',n===b));load();});
    d.querySelectorAll('[data-filter]').forEach(b=>b.classList.toggle('on',b.dataset.filter===filter));
    document.body.append(d);d.showModal();load();
  }
  function configure(c){config=c;const style=document.createElement('style');style.textContent=`
.resource-inbox-entry{display:flex;align-items:center;gap:9px;width:100%;margin-top:12px;padding:9px 0 0;border:0;border-top:1px solid var(--hair);background:none;color:var(--ink);text-align:left;cursor:pointer;font:500 12px var(--sans)}.resource-inbox-entry b{color:var(--needs)}.ri-entry-note{margin-left:auto;color:var(--ink-faint);font-size:10px}
.resource-inbox-dialog{width:min(1000px,90vw)!important;max-width:90vw!important;padding:22px!important;color:var(--ink);background:var(--bg-elev);border:1px solid var(--hair);border-radius:12px}.resource-inbox-dialog header{display:flex;justify-content:space-between;align-items:start;gap:16px}.resource-inbox-dialog header h3{margin:0}.resource-inbox-dialog header p{font-size:12px;color:var(--ink-dim)}.resource-inbox-dialog nav{display:flex;gap:8px;border-bottom:1px solid var(--hair);padding-bottom:12px}.resource-inbox-dialog .on{color:var(--run);border-color:var(--run)}.ri-refresh{margin-left:auto}.ri-error{color:var(--needs);font-size:12px;min-height:16px}.ri-layout{display:grid;grid-template-columns: minmax(220px,.9fr) minmax(300px,1.5fr);height:min(60vh,600px);min-height:240px}.ri-list,.ri-detail{overflow:auto}.ri-list{border-right:1px solid var(--hair);padding-right:14px}.ri-detail{padding:0 0 12px 22px}.ri-row{display:block;width:100%;text-align:left;background:none;border:0;border-bottom:1px solid var(--hair-soft);padding:15px 10px;color:var(--ink);cursor:pointer}.ri-row:hover,.ri-row.selected{background:var(--bg-row-hover)}.ri-row strong{display:block;font-size:13px}.ri-row span,.ri-row small{display:block;font-size:11px;color:var(--ink-dim);margin-top:7px;line-height:1.5}.ri-row i{display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--needs);margin-right:7px}.ri-empty,.ri-meta{color:var(--ink-faint);font-size:12px}.ri-owners{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:12px}.ri-change{margin:18px 0;padding-top:14px;border-top:1px solid var(--hair)}.ri-change strong{font-size:13px}.ri-change small{display:block;font-size:11px;color:var(--ink-dim);margin-top:6px}.ri-change p,.ri-ai{font-size:12px;line-height:1.7;white-space:pre-wrap;overflow-wrap:anywhere}.ri-ai{color:var(--ink-dim);border-left:2px solid var(--run);padding-left:12px}.ri-facts{display:grid;grid-template-columns:50px 1fr;gap:12px;font-size:12px}.ri-facts dd{margin:0}.resource-inbox-dialog button:focus-visible{outline:2px solid var(--run);outline-offset:2px}@media(max-width:650px){.ri-layout{grid-template-columns:1fr;overflow:auto;height:65vh}.ri-list{max-height:24vh;border-right:0;border-bottom:1px solid var(--hair)}.ri-detail{padding:16px 0}}
`;document.head.append(style);}
  async function track(event, card, url){
    event?.stopPropagation();
    try{await request('/api/resource-inbox/track',{card,url});open(event,{tab:'watches',url});}
    catch(e){config.notify?.(e.message);}
  }
  window.StrayResourceInbox={configure,entry,open,setUnread,track};
})();
