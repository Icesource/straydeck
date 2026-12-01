const {test,expect}=require('@playwright/test');
const path=require('path');
const COCKPIT='file://'+path.resolve(__dirname,'../../../bin/cockpit.html');
async function mount(page,surface=false){
  await page.setViewportSize({width:1440,height:950});
  await page.addInitScript(()=>{
    const card={id:'parent',name:'Java 开发',agent:'codex',sessions:['sid-main'],current_session_id:'sid-main',current_conversation_id:'conv-main',work_state:'active'};
    window.__cxCalls=[];window.__cxFailure=false;window.__cxRules=[{id:'one',revision:1,title:'Java 注释规范',summary:'修改关键方法时说明调用约束',tags:['编码','Java','注释'],projects:[],condition:'修改 Java 方法时',mode:'on_demand',enabled:true,body:'## 约定\n核心方法说明契约\n## 示例\n<script>window.BAD=1</script>',outline:[{id:'line-1',title:'约定',level:2,line:0},{id:'line-3',title:'示例',level:2,line:2}],characters:70,applicable:true,choice:'auto',reads:[],reason:'候选适用 · 修改 Java 方法时'}, {id:'two',revision:1,title:'设计决策写作',summary:'表达决策和取舍',tags:['设计','文档'],projects:[],condition:'设计时',mode:'manual',enabled:true,body:'解释决策',outline:[],characters:4,applicable:false,choice:'auto',reads:[],reason:'手动使用'}];
    const ok=(x,status=200)=>Promise.resolve({ok:status===200,status,json:async()=>x});
    window.fetch=(url,options={})=>{
      const u=String(url),b=options.body?JSON.parse(options.body):{};
      if(u.endsWith('/api/context')){
        window.__cxCalls.push(b);
        if(b.action==='draft'){
          if(window.__cxDraftFailure)return ok({error:'AI 整理失败；输入已保留'},502);
          const rule={...window.__cxRules[0],source_path:b.source_path||'',mode:b.source_path?'manual':'on_demand'};delete rule.id;delete rule.revision;
          const result={rule,preview:{...rule,body:rule.body}};if(b.source_path)rule.body='';
          if(window.__cxDelayDraft)return new Promise(resolve=>window.__cxFinishDraft=()=>resolve({ok:true,status:200,json:async()=>result}));
          return ok(result);
        }
        if(b.action==='list')return ok({items:window.__cxRules.filter(r=>!b.query||JSON.stringify(r).includes(b.query)),binding:b.session?{key:b.session}:null,publication:[]});
        if(b.action==='read')return ok(window.__cxRules.find(r=>r.id===b.id));
        if(b.action==='put'){
          if(window.__cxFailure)return ok({error:'规则已被修改，请重新加载后合并修改'},409);
          const r={...b.rule,id:b.rule.id||'new',revision:(b.rule.revision||0)+1,outline:[],characters:b.rule.body.length};
          window.__cxRules=window.__cxRules.filter(x=>x.id!==r.id).concat(r);return ok({id:r.id,revision:r.revision,publication:{ok:true}});
        }
        if(b.action==='history')return ok({items:[{...window.__cxRules.find(r=>r.id===b.id),updated_at:1800000000}]});
        if(b.action==='choose'){window.__cxRules.find(r=>r.id===b.id).choice=b.choice;return ok({ok:true});}
        if(b.action==='sources')return ok({items:[{title:'code-style',path:'/home/test/.codex/skills/code-style/SKILL.md',manual:true}]});
        return ok({ok:true,targets:[]});
      }
      if(u.includes('/api/data'))return ok({mindmap:{workspaces:[{name:'project',initiatives:[card]}]},archived:[],config:{lang:'zh'}});
      if(u.includes('/api/terminal-tabs'))return ok({sids:['sid-main'],active:'sid-main',tabs:[{sid:'sid-main',card_id:'parent',agent:'codex',kind:'card',name:card.name}]});
      if(u.includes('/api/terminals'))return ok({terminals:[{sid:'sid-main',agent:'codex',kind:'card',url:'about:blank'}]});
      return ok({});
    };
    window.EventSource=class{addEventListener(){}close(){}};
  });
  await page.goto(COCKPIT);await page.waitForFunction(()=>DATA.allRows?.some(r=>r.id==='parent'));
  if(surface)await page.evaluate(async()=>{
    document.documentElement.classList.add('surface-host');document.body.classList.add('surface-mode');
    await serverTerminalTabs();const m=getTermModal(),f=addTerm('sid-main','about:blank',true);f.dataset.ready='1';window.__originalFrame=f;_revealTerm(m);setActiveTerm('sid-main');
  });
}

test('board library tags, edit, history, long content and Skill reference',async({page})=>{
  const errors=[];page.on('pageerror',e=>errors.push(e.message));await mount(page);
  await page.locator('#contextLibraryBtn').click();
  await expect(page.locator('main.cx-page')).toBeVisible();await expect(page.locator('dialog.cx-panel')).toHaveCount(0);await expect(page).toHaveURL(/#context$/);
  await expect(page.locator('.cx-item')).toHaveCount(2);
  await page.locator('.cx-tags [data-tag="Java"]').click();await expect(page.locator('.cx-item')).toHaveCount(1);
  await page.locator('.cx-item').click();await expect(page.locator('.cx-body')).toContainText('<script>window.BAD=1</script>');
  expect(await page.evaluate(()=>window.BAD)).toBeUndefined();
  await page.screenshot({path:test.info().outputPath('context-library-wide.png')});
  await page.locator('.cx-edit').click();await page.locator('[name=title]').fill('Java 契约注释');await page.locator('.cx-metadata summary').click();await page.locator('[name=tags]').fill('编码，Java，注释，可维护性');
  await page.locator('button[type=submit]').click();await expect(page.locator('.cx-detail-head h2')).toHaveText('Java 契约注释');
  await page.locator('.cx-history').click();await expect(page.locator('.cx-version')).toHaveCount(1);await page.locator('.cx-back').click();
  await page.setViewportSize({width:820,height:900});await page.screenshot({path:test.info().outputPath('context-library-compact.png')});
  await page.locator('.cx-sources').click();await page.locator('.cx-source-item').click();await expect(page.locator('.cx-detail-head')).toContainText('AI 已整理');await expect(page.locator('.cx-facts')).toContainText('手动使用');await expect(page.locator('.cx-form')).toHaveCount(0);await page.locator('.cx-adjust').click();await expect(page.locator('.cx-settings')).not.toHaveAttribute('open');await expect(page.locator('[name=mode]')).toHaveValue('manual');
  expect(errors).toEqual([]);
});

test('AI creates a draft from one input, failure preserves text and save retries same operation',async({page})=>{
  await mount(page);await page.locator('#contextLibraryBtn').click();
  await page.locator('.cx-search input').fill('设计');await page.locator('.cx-search button').click();await expect(page.locator('.cx-item')).toHaveCount(1);
  await page.locator('.cx-new').click();
  await expect(page.locator('.cx-detail input')).toHaveCount(0);
  await page.locator('.cx-thought').fill('说明 Java 核心方法的调用约束');
  await page.evaluate(()=>window.__cxDraftFailure=true);await page.locator('.cx-generate').click();
  await expect(page.locator('.cx-notice')).toContainText('输入已保留');await expect(page.locator('.cx-thought')).toHaveValue('说明 Java 核心方法的调用约束');
  await page.evaluate(()=>window.__cxDraftFailure=false);await page.locator('.cx-generate').click();
  await expect(page.locator('.cx-detail-head')).toContainText('AI 已整理');
  expect(await page.evaluate(()=>window.__cxCalls.some(c=>c.action==='put'))).toBe(false);
  await page.evaluate(()=>window.__cxFailure=true);await page.locator('.cx-save-draft').click();
  await expect(page.locator('.cx-notice')).toContainText('规则已被修改');await expect(page.locator('.cx-body')).toContainText('核心方法说明契约');
  await page.evaluate(()=>window.__cxFailure=false);await page.locator('.cx-save-draft').click();await expect(page.locator('.cx-detail-head h2')).toHaveText('Java 注释规范');
  await expect(page.locator('.cx-search input')).toHaveValue('');await expect(page.locator('.cx-item.selected')).toContainText('Java 注释规范');
  const calls=await page.evaluate(()=>window.__cxCalls.filter(c=>c.action==='put'));expect(calls).toHaveLength(2);expect(calls[0].operation_id).toBe(calls[1].operation_id);
});

test('board navigation returns without a modal and late AI drafts cannot replace another rule',async({page})=>{
  await mount(page);await page.locator('#contextLibraryBtn').click();await page.locator('.cx-new').click();
  await page.locator('.cx-thought').fill('待整理的内容');await page.evaluate(()=>window.__cxDelayDraft=true);await page.locator('.cx-generate').click();
  await expect(page.locator('.cx-generating')).toBeVisible();
  page.on('dialog',d=>d.accept());await page.locator('.cx-item').first().click();await expect(page.locator('.cx-detail-head h2')).toHaveText('Java 注释规范');
  await page.evaluate(()=>window.__cxFinishDraft());await expect(page.locator('.cx-save-draft')).toHaveCount(0);
  await page.locator('.cx-close').click();await expect(page.locator('.cx-page')).toHaveCount(0);await expect(page.locator('#board')).toBeVisible();
  await page.locator('#contextLibraryBtn').click();await page.goBack();await expect(page.locator('.cx-page')).toHaveCount(0);
  await page.goForward();await expect(page.locator('.cx-page')).toBeVisible();
});

test('session view uses exact fork identity and preserves terminal on close',async({page})=>{
  await mount(page,true);await page.evaluate(()=>{window.StrayForkUI.selected=()=> 'fork::one';});
  await page.locator('.term-context-btn').click();await expect(page.locator('.cx-item')).toHaveCount(1);
  await page.locator('.cx-item').click();await expect(page.locator('.cx-edit')).toBeHidden();
  await page.locator('.cx-choice').selectOption('exclude');
  await expect.poll(()=>page.evaluate(()=>window.__cxCalls.filter(c=>c.action==='choose').at(-1)?.session)).toBe('fork::one');
  await page.locator('.cx-filter').uncheck();await expect(page.locator('.cx-item')).toHaveCount(2);
  await page.keyboard.press('Escape');await expect(page.locator('.cx-panel')).toHaveCount(0);
  expect(await page.evaluate(()=>window.__originalFrame.isConnected)).toBe(true);
  expect(await page.evaluate(()=>window.__cxCalls.some(c=>c.record))).toBe(false);
});
