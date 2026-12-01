/* Run against stray-testbox, never production. Real UI/API/SQLite; no Agent call. */
const { chromium }=require('../../desktop/node_modules/@playwright/test');
const {execFileSync}=require('child_process');
const path=require('path');
const fs=require('fs');
const port=process.env.STRAY_TESTBOX_PORT||'19878';
if(port==='9876')throw Error('Use an isolated stray-testbox port');
const base='http://127.0.0.1:'+port;
async function command(body){const r=await fetch(base+'/api/context',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const d=await r.json();if(!r.ok)throw Error(JSON.stringify(d));return d;}
(async()=>{
  const topics=[['Java 注释契约','编码','注释'],['集合与 Map 命名','编码','命名'],['核心函数职责边界','编码','结构'],['异常处理与资源释放','编码','可靠性'],['兼容性与协议字段','编码','兼容性'],['测试断言与回归边界','测试','可靠性'],['设计方案的取舍表达','设计','文档'],['文档中的图表与示例','设计','文档'],['MR 修改范围与评审回复','交付','评审'],['Java 并发与生命周期的约束说明：跨模块调用时需要保留的细节','编码','并发'],['发布与回滚记录','交付','发布'],['接口命名与单位表达','编码','接口']];
  for(let i=0;i<topics.length;i++){
    const [title,...tags]=topics[i];
    const rule={title:'[隔离验收] '+title,summary:'在相关任务中明确约定、适用边界与依据，只处理当前任务范围。',body:'## 约定\n核心行为应有清晰的调用约束。\n\n## 适用边界\n只处理本次涉及的代码，沿用准确的已有约定。\n\n## 示例与依据\n'+('这是可按章节读取的完整文档，不应因为长度被自动截断。\n'.repeat(i===9?120:1)),tags,projects:[],condition:i%2?'相关开发任务':'编写方案或审查变更时',mode:i%3===0?'manual':'on_demand',enabled:i!==10};
    await command({action:'put',rule,operation_id:'context-fixture-v1-'+i});
  }
  const cli=execFileSync('python3',[path.resolve(__dirname,'../../bin/_context_cli.py'),'search','隔离验收','--json'],{env:{...process.env,STRAY_PORT:port},encoding:'utf8'});
  if(JSON.parse(cli).items.length<12)throw Error('CLI did not see saved rules');
  const browser=await chromium.launch();
  try{
    const page=await browser.newPage({viewport:{width:1440,height:950}});
    const errors=[];page.on('pageerror',e=>errors.push(e.message));
    await page.goto(base);await page.locator('#contextLibraryBtn').click();
    await page.locator('.cx-item').first().waitFor();
    await page.locator('.cx-search input').fill('Java 并发');await page.locator('.cx-search button').click();
    await page.locator('.cx-item').filter({hasText:'Java 并发'}).click();
    await page.locator('.cx-body').waitFor();
    await page.screenshot({path:'/tmp/stray-context-real-wide.png'});
    await page.setViewportSize({width:820,height:900});await page.screenshot({path:'/tmp/stray-context-real-compact.png'});
    await page.locator('.cx-edit').click();await page.locator('.cx-metadata summary').click();await page.locator('[name=summary]').fill('真实界面保存：Java 并发任务读取此约定。');await page.locator('button[type=submit]').click();
    await page.waitForFunction(()=>document.querySelector('.cx-detail-head p')?.textContent==='真实界面保存：Java 并发任务读取此约定。');
    const rows=await command({action:'list',query:'Java 并发'});
    const result=await command({action:'read',id:rows.items[0].id});
    if(result.characters<2000||result.summary!=='真实界面保存：Java 并发任务读取此约定。')throw Error('UI save lost content');
    fs.writeFileSync('/tmp/stray-context-real-restart.json',JSON.stringify({id:result.id,revision:result.revision,body:result.body}));
    if(process.argv.includes('--ai')){
      await page.setViewportSize({width:1440,height:950});await page.locator('.cx-new').click();
      await page.locator('.cx-thought').fill('Java 方法注释应说明调用约束、边界条件与副作用。自解释的方法不用机械补注释。只修改本次任务涉及的代码，不做全仓补注释。');
      await page.screenshot({path:'/tmp/stray-context-compose.png'});
      await page.locator('.cx-generate').click();
      await page.locator('.cx-save-draft').waitFor({timeout:110000});
      await page.screenshot({path:'/tmp/stray-context-ai-preview.png'});
      const title=await page.locator('.cx-detail-head h2').textContent();
      await page.locator('.cx-save-draft').click();await page.locator('.cx-edit').waitFor();
      const saved=await command({action:'list',query:title});
      if(!saved.items.some(r=>r.title===title&&r.tags.length&&r.mode==='on_demand'))throw Error('AI preview was not saved');
      console.log(JSON.stringify({ai:'real worker passed',title}));
    }
    if(errors.length)throw Error(errors.join('\n'));
    console.log(JSON.stringify({ok:true,id:result.id,revision:result.revision,characters:result.characters,cli:'passed',browser:'passed'}));
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
