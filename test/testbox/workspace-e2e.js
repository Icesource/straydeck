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
for name in ('remote','hsf-workspace'):
    p=root/name; p.mkdir()
    git(p,'init','-q','-b','main')
    git(p,'config','user.name','Workspace acceptance')
    git(p,'config','user.email','workspace@example.invalid')
    (p/'README.md').write_text('HSF workspace acceptance\\n')
    (p/'.gitignore').write_text('failover/\\npandora-sar/\\nplugins/\\nlegacy/\\n.claude/\\n')
manifest={'schema_version':1,'name':'HSF 预热与自愈控制','repositories':{
    'failover':{'path':'failover','url':(root/'remote').as_uri(),'description':'预热调度与控制面'},
    'pandora-sar':{'path':'pandora-sar','url':(root/'remote').as_uri(),'description':'Pandora 插件与 HSF 客户端','components':{'hsf':{'path':'hsf/hsf-core'}}},
    'application-warmup':{'path':'plugins/application-warmup','url':(root/'remote').as_uri(),'description':'应用启动预热'},
    'configclient':{'path':'plugins/configclient','url':(root/'remote').as_uri(),'description':'配置客户端'},
    'legacy-client':{'path':'legacy/client','url':(root/'remote').as_uri(),'archived':True}
},'groups':{'client':{'selection':'explicit','description':'客户端相关仓库','repositories':['pandora-sar','application-warmup']}}}
(root/'hsf-workspace/.workspace.yaml').write_text(json.dumps(manifest,ensure_ascii=False))
for name in ('remote','hsf-workspace'):
    git(root/name,'add','.'); git(root/name,'commit','-qm','fixture')
`);
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const request = context.request;
  try {
    const parent = await json(await request.post(base + '/api/new-session', { data: {
      cwd: root + '/hsf-workspace', name: '预热融合 MR 进展梳理 · 工作区验收', agent: 'codex',
    } }));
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
    const repo = view.repositories.find(r => r.id === 'failover');
    assert.equal(repo.source_dirty, true);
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
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(String(error)));
    await page.goto(base);
    await page.waitForFunction(() => window.StrayWorkspace);
    const entry = page.locator(`[data-workspace-card="${parent.card_id}"]`).first();
    await entry.waitFor({ state: 'attached' });
    const project = page.locator('.proj').filter({ has: entry });
    if ((await project.getAttribute('class')).includes('collapsed')) {
      await project.locator('.proj-head').click();
    }
    await entry.click();
    await page.getByLabel('查看卡片').selectOption(child.card_id);
    await page.locator('[data-repo="failover"]').click();
    await page.locator('[data-file="README.md"]').click();
    await page.waitForFunction(() => document.querySelector('.wp-diff')?.textContent.includes('+child workspace changes'));
    for (const [width, height] of [[1440, 900], [1920, 1080]]) {
      await page.setViewportSize({ width, height });
      const bounds = await page.locator('.workspace-panel').boundingBox();
      assert.ok(bounds.x >= 0 && bounds.y >= 0 && bounds.x + bounds.width <= width);
      await page.screenshot({ path: path.join(artifacts, `workspace-${width}.png`) });
    }
    // UI activation uses the same serve-owned command and inherits the parent on demand.
    await page.locator('[data-repo="pandora-sar"]').click();
    await page.getByLabel('pandora-sar 起始分支').fill('main');
    await page.locator('.wp-ensure').click();
    await page.waitForFunction(() => document.querySelector('.wp-detail')?.textContent.includes('工作目录干净'));
    const closed = await request.post(base + '/api/subcard-close', { data: { id: child.card_id } });
    assert.equal(closed.status(), 409);
    assert.equal((await closed.json()).error, 'workspace_cleanup_blocked');
    assert.deepEqual(errors, []);
    // Test the CLI adapter against the real owner too.
    const cli = execFileSync('docker', ['exec', '--user', 'stray', '-e',
      'STRAY_PORT=' + new URL(base).port, container, 'bash',
      '/app/bin/stray', 'workspace', 'show', '--card', child.card_id, '--json'], { encoding: 'utf8' });
    assert.equal(JSON.parse(cli).card_id, child.card_id);
    const evidence = { parent: parent.card_id, child: child.card_id, root, artifacts, base };
    fs.writeFileSync(path.join(artifacts, 'workspace-e2e.json'), JSON.stringify(evidence, null, 2));
    console.log(JSON.stringify({ passed: true, ...evidence }));
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
