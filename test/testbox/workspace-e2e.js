#!/usr/bin/env node
// DD-062: real owner/API, Git, Card creation and product host in the disposable testbox.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const common = execFileSync('git', ['rev-parse', '--path-format=absolute', '--git-common-dir'], { encoding: 'utf8' }).trim();
const { chromium } = require(process.env.STRAY_PLAYWRIGHT_MODULE ||
  path.join(path.dirname(common), 'desktop/node_modules/playwright'));
const base = process.env.STRAY_TESTBOX_URL || 'http://127.0.0.1:19876';
const container = process.env.STRAY_TESTBOX_CONTAINER || 'stray-testbox';
if (new URL(base).port === '9876' || !container.startsWith('stray-testbox')) {
  throw new Error('Use the disposable testbox, never production.');
}
const root = '/workspace/dd062-' + Date.now();
const artifacts = process.env.STRAY_WORKSPACE_ARTIFACTS || '/tmp/stray-workspace-acceptance';
fs.mkdirSync(artifacts, { recursive: true });
function python(code) {
  return execFileSync('docker', ['exec', '-i', '--user', 'stray', container, 'python3', '-'],
    { input: code, encoding: 'utf8' }).trim();
}
async function json(response) {
  const value = await response.json();
  assert.equal(response.ok(), true, JSON.stringify(value));
  return value;
}
async function main() {
  python(`
import json, subprocess
from pathlib import Path
root=Path(${JSON.stringify(root)})
root.mkdir()
def git(p,*args):
    return subprocess.check_output(['git','-c','core.hooksPath=/dev/null','-C',str(p),*args],stderr=subprocess.PIPE,text=True).strip()
for name in ('remote','tools-remote','test-remote','hsf-workspace','legacy-workspace'):
    p=root/name; p.mkdir()
    git(p,'init','-q','-b','main')
    git(p,'config','user.name','Workspace acceptance')
    git(p,'config','user.email','workspace@example.invalid')
    (p/'README.md').write_text('HSF workspace acceptance\\n')
    (p/'.gitignore').write_text('failover/\\npandora-sar/\\nplugins/\\nlegacy/\\n.claude/\\nexternal/\\nmstest/\\n')
    if name == 'remote':
        (p/'duct-client').mkdir()
        (p/'duct-client/pom.xml').write_text('<project/>')
        (p/'pom.xml').write_text('<project><modules><module>duct-client</module></modules></project>')
manifest={'schema_version':1,'name':'HSF 预热与自愈控制','repositories':{
    'failover':{'path':'failover','url':(root/'remote').as_uri(),'description':'预热调度与控制面'},
    'pandora-sar':{'path':'pandora-sar','url':(root/'remote').as_uri(),'description':'Pandora 插件与 HSF 客户端','components':{'hsf':{'path':'hsf/hsf-core'}}},
    'application-warmup':{'path':'plugins/application-warmup','url':(root/'remote').as_uri(),'description':'应用启动预热'},
    'configclient':{'path':'plugins/configclient','url':(root/'remote').as_uri(),'description':'配置客户端'},
    'legacy-client':{'path':'legacy/client','url':(root/'remote').as_uri(),'archived':True}
},'groups':{'client':{'selection':'explicit','description':'客户端相关仓库','repositories':['pandora-sar','application-warmup']}}}
(root/'hsf-workspace/.workspace.yaml').write_text(json.dumps(manifest,ensure_ascii=False))
for name in ('remote','tools-remote','test-remote','hsf-workspace','legacy-workspace'):
    git(root/name,'add','.'); git(root/name,'commit','-qm','fixture')
git(root/'legacy-workspace','worktree','add','-qb','old-card',str(root/'old-card'))
`);
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const request = context.request;
  let ideaFixture = false;
  try {
    // The Card predates the manifest; its linked worktree never receives that file.
    const legacy = await json(await request.post(base + '/api/new-session', { data: {
      cwd: root + '/old-card', name: '已有卡 · 自动读取清单', agent: 'codex',
    } }));
    python(`
import shutil, subprocess
from pathlib import Path
root=Path(${JSON.stringify(root)})
shutil.copyfile(root/'hsf-workspace/.workspace.yaml',root/'legacy-workspace/.workspace.yaml')
subprocess.run(['git','clone','-q',(root/'remote').as_uri(),str(root/'old-card/failover')],check=True)
(root/'old-card/failover/README.md').write_text('legacy Card changes\\n')
`);
    const legacyView = await json(await request.get(base + '/api/workspace?' + new URLSearchParams({card:legacy.card_id})));
    assert.equal(legacyView.enabled, true);
    assert.equal(legacyView.snapshot_id, null);
    assert.equal(legacyView.root, root + '/old-card');
    const legacyPage = await context.newPage();
    const legacyCommands = [];
    legacyPage.on('request', req => {
      if(req.method()==='POST' && new URL(req.url()).pathname.startsWith('/api/workspace/')) legacyCommands.push(req.url());
    });
    await legacyPage.goto(base + '/?workbench=1#surface=' + encodeURIComponent(legacy.sid || legacy.token));
    await legacyPage.getByRole('button', { name: '工作区', exact: true }).click();
    await legacyPage.locator('[data-repo="failover"]').click();
    await legacyPage.locator('[data-file="README.md"]').click();
    await legacyPage.waitForFunction(()=>document.querySelector('.wp-diff')?.textContent.includes('+legacy Card changes'));
    assert.equal(await legacyPage.getByRole('button', {name:'接入工作区',exact:true}).count(), 0);
    assert.deepEqual(legacyCommands, []);
    assert.equal((await json(await request.get(base+'/api/workspace?'+new URLSearchParams({card:legacy.card_id})))).snapshot_id, null);
    await legacyPage.screenshot({path:path.join(artifacts,'workspace-old-card-1440.png')});
    await legacyPage.close();
    const registered = await json(await request.post(base+'/api/workspace/ensure', {data:{card:legacy.card_id,repo:'failover'}}));
    assert.ok(registered.snapshot_id);
    assert.equal(registered.repositories.find(r=>r.id==='failover').git.dirty, true);
    const parent = await json(await request.post(base + '/api/new-session', { data: {
      cwd: root + '/hsf-workspace', name: '预热融合 MR 进展梳理 · 工作区验收', agent: 'codex',
    } }));
    function cli(...args) {
      return JSON.parse(execFileSync('docker', ['exec', '--user', 'stray', '-e',
        'STRAY_PORT=' + new URL(base).port, container, 'bash', '/app/bin/stray', ...args, '--json'], {encoding:'utf8'}));
    }
    // Agent-facing CLI and UI share the live owner. Definitions are family-wide;
    // checkouts are still prepared independently in each Card.
    const toolsUrl='file://' + root + '/tools-remote', testUrl='file://' + root + '/test-remote';
    const extraView=cli('repo','add',toolsUrl,'--base','main','--card',parent.card_id);
    const toolsRepo=extraView.repositories.find(r=>r.id===extraView.added_repo);
    assert.ok(toolsRepo.path.startsWith('external/'));
    assert.equal(toolsRepo.git.upstream,'origin/main');
    python(`
import subprocess
from pathlib import Path
root=Path(${JSON.stringify(root)})
subprocess.run(['git','clone','-q',${JSON.stringify(testUrl)},str(root/'hsf-workspace/mstest')],check=True)
(root/'hsf-workspace/mstest/README.md').write_text('existing mstest uncommitted\\n')
Path(${JSON.stringify(toolsRepo.absolute_path + '/README.md')}).write_text('parent extra dirty\\n')
`);
    const adopted=cli('repo','add',testUrl,'--adopt','mstest','--card',parent.card_id);
    const adoptedRepo=adopted.repositories.find(r=>r.id===adopted.added_repo);
    assert.equal(adoptedRepo.path,'mstest'); assert.equal(adoptedRepo.git.dirty,true);
    await json(await request.post(base + '/api/workspace/ensure', { data: {
      card: parent.card_id, repo: 'failover', bases: { failover: 'main' },
    } }));
    python(`from pathlib import Path\nPath(${JSON.stringify(root + '/hsf-workspace/failover/README.md')}).write_text('parent uncommitted work\\n')`);
    const child = await json(await request.post(base + '/api/new-session', { data: {
      cwd: root + '/hsf-workspace', parent: parent.card_id, worktree: true,
      name: '预热插件开发', agent: 'codex',
    } }));
    // Child provisioning is asynchronous; bounded condition polling, not a fixed sleep.
    const deadline = Date.now() + 30000;
    let view;
    while (Date.now() < deadline) {
      const response = await request.post(base + '/api/workspace/ensure', { data: { card: child.card_id, repo: 'failover' } });
      if (response.ok()) { view = await response.json(); break; }
      const error = await response.json();
      if (!['git_failed', 'directory_not_ignored'].includes(error.error)) throw new Error(JSON.stringify(error));
      await new Promise(resolve => setTimeout(resolve, 200));
    }
    assert.ok(view, 'child workspace becomes available');
    assert.equal(view.repositories.find(r=>r.id===toolsRepo.id).state,'inactive');
    const extraChild=cli('repo','add',toolsUrl,'--card',child.card_id);
    const childTools=extraChild.repositories.find(r=>r.id===extraChild.added_repo);
    assert.notEqual(childTools.absolute_path,toolsRepo.absolute_path);
    assert.equal(childTools.git.upstream,'origin/main');
    const adoptedChild=cli('repo','add',testUrl,'--card',child.card_id);
    const childTest=adoptedChild.repositories.find(r=>r.id===adoptedChild.added_repo);
    assert.ok(childTest.path.startsWith('external/'));
    python(`
from pathlib import Path
for name in ${JSON.stringify([childTools.absolute_path,childTest.absolute_path])}:
    p=Path(name)
    assert (p/'README.md').read_text()=='HSF workspace acceptance\\n'
    assert not (p/'.git/objects/info/alternates').exists()
Path(${JSON.stringify(childTools.absolute_path + '/README.md')}).write_text('supplemental child changes\\n')
`);
    const extraDiff=await json(await request.get(base+'/api/workspace/diff?'+new URLSearchParams({card:child.card_id,repo:toolsRepo.id,path:'README.md'})));
    assert.ok(extraDiff.diff.includes('+supplemental child changes'));
    const extraGuard=await request.post(base+'/api/subcard-close',{data:{id:child.card_id}});
    assert.equal(extraGuard.status(),409);
    assert.ok((await extraGuard.json()).reasons.some(reason=>reason.includes(toolsRepo.id)));
    const repo = view.repositories.find(r => r.id === 'failover');
    assert.equal(repo.source_dirty, true);
    assert.equal(repo.git.upstream,'origin/main');
    assert.equal(repo.git.ahead,0); assert.equal(repo.git.behind,0);
    const check = python(`
from pathlib import Path
p=Path(${JSON.stringify(repo.absolute_path)})
assert (p/'README.md').read_text() == 'HSF workspace acceptance\\n'
assert not (p/'.git/objects/info/alternates').exists()
(p/'README.md').write_text('child workspace changes\\n')
(p/'WarmupPlan.java').write_text('class WarmupPlan {}\\n')
assert Path(${JSON.stringify(root + '/hsf-workspace/failover/README.md')}).read_text() == 'parent uncommitted work\\n'
print('independent')
`);
    assert.equal(check, 'independent');
    // Preparation repairs missing tracking without changing this Card's work.
    python(`
import subprocess
subprocess.run(['git','-C',${JSON.stringify(repo.absolute_path)},'branch','--unset-upstream'],check=True)
`);
    const repaired=await json(await request.post(base+'/api/workspace/ensure',{data:{card:child.card_id,repo:'failover'}}));
    const repairedRepo=repaired.repositories.find(r=>r.id==='failover');
    assert.equal(repairedRepo.git.upstream,'origin/main');
    assert.equal(repairedRepo.git.sha,repo.git.sha);
    assert.equal(repairedRepo.git.changed_files,2);
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(String(error)));
    await page.goto(base + '/?workbench=1#surface=' + encodeURIComponent(parent.sid || parent.token));
    await page.waitForFunction(() => window.StrayWorkspace);
    await page.getByRole('button', { name: '工作区', exact: true }).click();
    await page.getByLabel('查看卡片').selectOption(child.card_id);
    await page.locator('[data-repo="'+toolsRepo.id+'"]').click();
    await page.locator('[data-file="README.md"]').click();
    await page.waitForFunction(()=>document.querySelector('.wp-diff')?.textContent.includes('+supplemental child changes'));
    await page.screenshot({path:path.join(artifacts,'workspace-supplemental-1440.png')});
    await page.locator('[data-repo="failover"]').click();
    await page.locator('[data-file="README.md"]').click();
    await page.waitForFunction(() => document.querySelector('.wp-diff')?.textContent.includes('+child workspace changes'));
    for (const [width, height] of [[1440, 900], [1920, 1080]]) {
      await page.setViewportSize({ width, height });
      const bounds = await page.locator('.workspace-panel').boundingBox();
      assert.ok(bounds.x >= 0 && bounds.y >= 0 && bounds.x + bounds.width <= width);
      const host = await page.locator('.termwork').boundingBox();
      assert.ok(Math.abs(bounds.x - host.x) < 2 && Math.abs(bounds.width - host.width) < 2);
      await page.screenshot({ path: path.join(artifacts, `workspace-${width}.png`) });
    }
    // UI activation uses the same serve-owned command and inherits the parent on demand.
    await page.locator('[data-repo="pandora-sar"]').click();
    await page.getByLabel('pandora-sar 起始分支').fill('main');
    await page.locator('.wp-ensure').click();
    await page.waitForFunction(() => document.querySelector('.wp-detail')?.textContent.includes('工作目录干净'));
    // Cross the real browser -> HTTP -> local launcher boundary. Docker has
    // no desktop: an executable recorder stands in for IDEA, not for the API.
    python(`
from pathlib import Path
import sys
root=Path(${JSON.stringify(root)})
launcher=Path.home()/'.local/bin/idea'
launcher.parent.mkdir(parents=True,exist_ok=True)
if launcher.exists() or launcher.is_symlink(): launcher.rename(root/'idea-backup')
launcher.write_text('#!'+sys.executable+'\\nimport json,sys\\nfrom pathlib import Path\\nPath('+repr(str(root/'idea-opened.json'))+').write_text(json.dumps(sys.argv[1:]))\\n')
launcher.chmod(0o755)
`);
    ideaFixture = true;
    await page.locator('.wp-idea').click();
    await page.getByLabel('项目目录', {exact:true}).selectOption('pandora-sar/duct-client');
    await page.waitForFunction(() => !document.querySelector('.ide-launch')?.disabled);
    await page.screenshot({path:path.join(artifacts,'workspace-idea-1920.png')});
    await page.getByRole('button',{name:'在 IDEA 打开',exact:true}).click();
    await page.waitForFunction(() => !document.querySelector('.project-ide-dialog'));
    const ideaView=await json(await request.get(base+'/api/workspace/projects?'+new URLSearchParams({card:child.card_id})));
    assert.equal(ideaView.selected,'pandora-sar/duct-client');
    const opened=JSON.parse(python(`from pathlib import Path\nprint(Path(${JSON.stringify(root+'/idea-opened.json')}).read_text())`));
    assert.deepEqual(opened,[ideaView.root+'/pandora-sar/duct-client']);
    const closed = await request.post(base + '/api/subcard-close', { data: { id: child.card_id } });
    assert.equal(closed.status(), 409);
    assert.equal((await closed.json()).error, 'workspace_cleanup_blocked');
    assert.deepEqual(errors, []);
    // Test the CLI adapter against the real owner too.
    assert.equal(cli('workspace','show','--card',child.card_id).card_id, child.card_id);
    // Reproduce legacy/manual clones that were never enrolled. A normal close
    // warns; explicit force removes this whole worktree, even with dirty repos.
    python(`
import subprocess
subprocess.run(['git','clone','-q',${JSON.stringify(toolsUrl)},${JSON.stringify(view.root + '/external/unregistered')}],check=True)
`);
    const unknownClose = await request.post(base+'/api/subcard-close', {data:{id:child.card_id}});
    assert.equal(unknownClose.status(),409);
    const guard = await unknownClose.json();
    assert.equal(guard.unknown,true);
    assert.equal(guard.needs_confirm,true);
    assert.ok(guard.hint.includes('/external/unregistered'));
    const forced = await json(await request.post(base+'/api/subcard-close', {data:{id:child.card_id,force:true}}));
    assert.equal(forced.ok,true);
    assert.equal(forced.removed_worktree,view.root);
    python(`
import sqlite3
from contextlib import closing
from pathlib import Path
assert not Path(${JSON.stringify(view.root)}).exists()
assert Path(${JSON.stringify(root + '/hsf-workspace/failover/README.md')}).read_text() == 'parent uncommitted work\\n'
assert Path(${JSON.stringify(toolsRepo.absolute_path + '/README.md')}).read_text() == 'parent extra dirty\\n'
with closing(sqlite3.connect('/app/cache/control-plane.sqlite')) as conn:
    conn.execute('PRAGMA query_only=ON')
    assert conn.execute('SELECT deleted_at FROM cards WHERE id=?',(${JSON.stringify(child.card_id)},)).fetchone()[0]
    assert not conn.execute('SELECT deleted_at FROM cards WHERE id=?',(${JSON.stringify(parent.card_id)},)).fetchone()[0]
`);
    const evidence = { parent: parent.card_id, child: child.card_id, root, artifacts, base };
    fs.writeFileSync(path.join(artifacts, 'workspace-e2e.json'), JSON.stringify(evidence, null, 2));
    console.log(JSON.stringify({ passed: true, ...evidence }));
  } finally {
    if(ideaFixture) python(`
from pathlib import Path
launcher=Path.home()/'.local/bin/idea'
launcher.unlink(missing_ok=True)
backup=Path(${JSON.stringify(root)})/'idea-backup'
if backup.exists() or backup.is_symlink(): backup.rename(launcher)
`);
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
