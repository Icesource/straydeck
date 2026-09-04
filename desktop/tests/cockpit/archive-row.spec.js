const { test, expect } = require('@playwright/test');
const path = require('path');

const COCKPIT = 'file://' + path.resolve(__dirname, '../../../bin/cockpit.html');

test('archived cards keep the status cell so the board row columns stay aligned', async ({ page }) => {
  await page.addInitScript(() => {
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    const archived = [{
      ws_name: 'hsf-workspace',
      archived_at: new Date().toISOString(),
      init: {
        id: 'archived-card',
        name: 'HSF Tracer 链路追踪排查',
        level: 2,
        origin_session: 'archived-session',
        sessions: ['archived-session'],
        progress: '问题已经定位并完成验证',
      },
    }];
    window.fetch = url => String(url).includes('/api/data')
      ? ok({ mindmap: { workspaces: [] }, archived, config: { lang: 'zh' } })
      : ok({ live: {}, terminals: [] });
    window.EventSource = class { addEventListener() {} close() {} };
  });
  await page.goto(COCKPIT);
  await page.waitForFunction(() => document.querySelector('.row[data-band="archived"]'));
  await page.locator('.band[data-band="archived"]').evaluate(band => band.classList.remove('collapsed'));

  const layout = await page.locator('.row[data-band="archived"]').evaluate(row => {
    const icon = row.querySelector(':scope > .sic');
    const name = row.querySelector(':scope > .name');
    const badge = row.querySelector('.lv.arch');
    return {
      childCount: row.children.length,
      iconWidth: icon?.getBoundingClientRect().width || 0,
      nameWidth: name?.getBoundingClientRect().width || 0,
      title: name?.querySelector('.t')?.textContent || '',
      badgeWidth: badge?.getBoundingClientRect().width || 0,
      badgeHeight: badge?.getBoundingClientRect().height || 0,
    };
  });

  expect(layout.childCount).toBe(5);
  expect(layout.iconWidth).toBeGreaterThanOrEqual(12);
  expect(layout.nameWidth).toBeGreaterThanOrEqual(168);
  expect(layout.title).toBe('HSF Tracer 链路追踪排查');
  expect(layout.badgeWidth).toBeGreaterThan(40);
  expect(layout.badgeHeight).toBeLessThan(24);
});

test('task details load only when expanded from the compact workbench snapshot', async ({ page }) => {
  await page.addInitScript(() => {
    const ok = body => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    window.__dataUrls = [];
    window.fetch = url => {
      const value = String(url);
      if (value.includes('/api/data')) {
        window.__dataUrls.push(value);
        const compact = value.includes('view=workbench');
        const tasks = [
          { title: '确认回归范围', status: 'done' },
          { title: '补齐展开交互', status: 'done' },
          { title: '验证长卡片', status: 'pending' },
          { title: '检查窄屏布局', status: 'pending' },
          { title: '记录结果', status: 'done' },
          { title: '清理旧样式', status: 'done' },
          { title: '提交变更', status: 'done' },
        ];
        return ok({
          mindmap: {
            workspaces: [{
              name: 'stray',
              initiatives: [{
                id: 'card::compact',
                name: '紧凑任务卡',
                level: 1,
                sessions: ['sid-compact'],
                last_activity_at: new Date().toISOString(),
                ...(compact ? { tasks_total: 7, tasks_pending: 2 } : { tasks }),
              }],
            }],
          },
          archived: [],
          config: { lang: 'zh' },
        });
      }
      return ok({
        live: {
          'sid-compact': {
            status: 'needs_you',
            reason: '等待确认',
            status_since: new Date().toISOString(),
          },
        },
        terminals: [],
      });
    };
    window.EventSource = class { addEventListener() {} close() {} };
  });

  await page.goto(COCKPIT);
  await page.waitForFunction(() => document.querySelector('.row[data-id="card::compact"]'));

  expect(await page.evaluate(() => window.__dataUrls[0])).toContain('/api/data?view=workbench');
  await expect(
    page.locator('.row[data-id="card::compact"] + .detail .task-details summary'),
  ).toContainText('任务 · 共 7 · 待办 2展开全部');
  expect(await page.evaluate(() => window.__dataUrls.length)).toBe(1);

  await page.locator('.row[data-id="card::compact"]').click();
  await page.locator('.row[data-id="card::compact"] + .detail .task-details summary').click();
  await expect(page.locator('.row[data-id="card::compact"] + .detail .task-list li')).toHaveCount(7);
  await expect(page.locator('.row[data-id="card::compact"] + .detail .task-list')).toContainText('验证长卡片');
  expect(await page.evaluate(() => window.__dataUrls[1].endsWith('/api/data'))).toBe(true);
});
