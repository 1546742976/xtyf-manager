// Exercise the destructive-action prompts through the actual forms and an isolated SQLite fixture.
'use strict';
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const path = require('node:path');
const {chromium} = require('playwright');

async function main() {
  const root = path.resolve(__dirname, '../..');
  const server = spawn(process.env.REVIEW_PYTHON || 'python', ['-B', 'tests/browser/pwa_server.py'],
    {cwd: root, stdio: ['ignore', 'pipe', 'pipe']});
  let browser, log = '';
  server.stderr.on('data', chunk => { log += chunk; });
  try {
    const base = await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(Error('Fixture startup timed out: ' + log)), 30000);
      server.stdout.on('data', chunk => {
        log += chunk;
        const match = log.match(/PWA_URL=(\S+)/);
        if (match) { clearTimeout(timer); resolve(match[1]); }
      });
      server.once('exit', code => { clearTimeout(timer); reject(Error('Fixture exited ' + code + ': ' + log)); });
    });
    browser = await chromium.launch({headless: true, executablePath: process.env.REVIEW_CHROMIUM_PATH});
    const admin = await browser.newContext({baseURL: base});
    const member = await browser.newContext({baseURL: base});
    async function post(context, url, data) {
      const token = (await (await context.request.get('/api/csrf')).json()).csrf_token;
      const res = await context.request.post(url, {data, headers: {'X-CSRF-Token': token}});
      assert.ok(res.ok(), await res.text());
      return res.json();
    }
    await post(admin, '/login', {username: 'admin', password: 'pwa-browser-password'});
    const credentials = {username: 'role-check', password: 'initial-password'};
    const {id} = await post(admin, '/api/member', {...credentials, name: '角色验收'});
    await post(member, '/login', credentials);
    await post(member, '/api/password', {old: credentials.password, new: 'rotated-password'});
    const page = await admin.newPage(), writes = [];
    page.on('request', req => { if (req.method() === 'POST') writes.push(new URL(req.url()).pathname); });
    async function confirmAction(action, accept, expected) {
      const [message] = await Promise.all([
        page.waitForEvent('dialog').then(async dialog => {
          const text = dialog.message();
          if (accept) await dialog.accept(); else await dialog.dismiss();
          return text;
        }),
        action(),
      ]);
      assert.match(message, expected);
    }
    await page.goto('/members');
    const select = page.locator('[data-role-id="' + id + '"]');
    const rolePath = '/api/member/' + id + '/role';
    await confirmAction(() => select.selectOption('reserve'), false, /成员.*梯队队员.*原会话会失效/);
    assert.equal(await select.inputValue(), 'member');
    assert.ok(!writes.includes(rolePath));
    assert.equal((await member.request.get('/api/data')).status(), 200);
    await Promise.all([page.waitForResponse(r => new URL(r.url()).pathname === rolePath && r.ok()),
      confirmAction(() => select.selectOption('reserve'), true, /需要重新登录/)]);
    assert.equal((await member.request.get('/api/data')).status(), 401);
    await page.waitForFunction(id => document.querySelector('[data-role-id="' + id + '"]')?.disabled === false, id);
    await page.locator('[data-member-profile="' + id + '"]').click();
    const form = page.locator('#member-profile-form'), profilePath = '/api/member/' + id + '/profile';
    await form.locator('[name=role]').selectOption('member');
    await confirmAction(() => form.getByRole('button', {name:'保存全部修改'}).click(), false, /梯队队员.*成员.*原会话会失效/);
    assert.ok(!writes.includes(profilePath));
    await Promise.all([page.waitForResponse(r => new URL(r.url()).pathname === profilePath && r.ok()),
      confirmAction(() => form.getByRole('button', {name:'保存全部修改'}).click(), true, /需要重新登录/)]);
    await page.goto('/guild');
    await page.getByRole('tab', {name:'酒馆公告'}).click();
    const panel = page.locator('[data-notice-admin]');
    await panel.getByLabel('公告标题').fill('Edge 公告');
    await panel.getByLabel('公告正文').fill('初稿');
    await panel.getByRole('button', {name:'发布公告'}).click();
    const row = panel.locator('article').filter({hasText:'Edge 公告'});
    await row.getByRole('button', {name:'修改'}).click();
    await panel.getByLabel('公告正文').fill('更新后的正文');
    await panel.getByRole('button', {name:'保存修改'}).click();
    await row.getByText('更新后的正文').waitFor();
    const noticeWrites = () => writes.filter(p => p === '/association/api/admin/announcements').length;
    const before = noticeWrites();
    await confirmAction(() => row.getByRole('button', {name:'撤下'}).click(), false, /撤下公告《Edge 公告》/);
    assert.equal(noticeWrites(), before);
    await confirmAction(() => row.getByRole('button', {name:'撤下'}).click(), true, /可在此恢复发布/);
    await row.getByRole('button', {name:'恢复发布'}).click();
    await row.getByRole('button', {name:'撤下'}).waitFor();
    await page.getByRole('tab', {name:'操作日志'}).click();
    await page.locator('#log-filter-category').selectOption('announcements');
    await page.waitForFunction(() => document.querySelectorAll('#guild-logs-body tr td[data-label="动作"]').length === 4);
    assert.deepEqual(await page.locator('#guild-logs-body td[data-label="动作"]').allTextContents(),
      ['恢复发布', '撤下', '修改', '发布']);
    const details = await page.locator('#guild-logs-body td[data-label="详情"]').allTextContents();
    assert.ok(details.some(text => text.includes('正文有修改：是') && text.includes('原公告标题：Edge 公告')));
    // Two administrators open the same notice, then the other one saves first.
    const secondCredentials = {username:'notice-reviewer', password:'reviewer-initial'};
    await post(admin, '/api/member', {...secondCredentials, name:'复核人', role:'admin'});
    const second = await browser.newContext({baseURL:base});
    await post(second, '/login', secondCredentials);
    await post(second, '/api/password', {old:secondCredentials.password, new:'reviewer-rotated'});
    await page.getByRole('tab', {name:'酒馆公告'}).click();
    await row.getByRole('button', {name:'修改'}).click();
    await panel.getByLabel('公告正文').fill('尚未提交的草稿');
    const notices = '/association/api/admin/announcements';
    const current = (await (await second.request.get(notices)).json()).items.find(n => n.title === 'Edge 公告');
    await post(second, notices, {action:'edit', id:current.id, revision:current.revision, title:current.title, content:'另一位管理员已保存'});
    await Promise.all([page.waitForResponse(r => new URL(r.url()).pathname === notices && r.status() === 409),
      panel.getByRole('button', {name:'保存修改'}).click()]);
    await row.getByText('另一位管理员已保存').waitFor();
    assert.match(await panel.getByRole('status').textContent(), /重新核对/);
    assert.equal(await panel.getByLabel('公告正文').inputValue(), '尚未提交的草稿');
    await row.getByRole('button', {name:'修改'}).click();
    await panel.getByLabel('公告正文').fill('复核双方意见后定稿');
    await panel.getByRole('button', {name:'保存修改'}).click();
    await row.getByText('复核双方意见后定稿').waitFor();
    await require('./guild_integrity_checks.cjs')({browser, base, admin, second, post, memberId: id});
    console.log(browser.version() + ' role and notice management passed');
  } finally {
    if (browser) await browser.close();
    server.kill();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
