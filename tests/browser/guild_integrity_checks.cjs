'use strict';
const assert = require('node:assert/strict');

// Use the isolated server and two real admin sessions from member_roles_and_notices.
module.exports = async function checkGuild({browser, base, admin, second, post, memberId}) {
  const get = async (context, path) => {
    const response = await context.request.get(path);
    assert.equal(response.status(), 200, path);
    return response.json();
  };
  const page = await admin.newPage();
  const errors = [];
  page.on('pageerror', err => errors.push(err.message));
  const permissions = '/api/admin/permissions';
  const memberState = async () => (await get(second, permissions)).members.find(m => m.id === memberId);
  const grant = async values => post(second, permissions + '/' + memberId, {
    permissions: values, permission_revision: (await memberState()).permission_revision,
  });
  await grant(['guild.manage']);
  await page.goto(base + '/admin/security');
  const row = page.locator('#permission-members [data-member-id="' + memberId + '"]');
  assert.ok(await row.locator('[data-permission="guild.manage"]').isChecked());
  await grant([]);
  await row.locator('[data-permission="assets.manage"]').check();
  await row.getByRole('button', {name:'保存权限'}).click();
  await page.locator('#permission-result').filter({hasText:'重新核对'}).waitFor();
  assert.deepEqual((await memberState()).explicit_permissions, []);

  const hub = '/api/guild-hub', guild = '/association/api';
  const overview = () => get(admin, hub + '/overview');
  const groupName = '转正回归专业组';
  await post(admin, '/api/groups', {name:groupName});
  const applicants = [];
  for (const username of ['pilot01', 'pilot010']) {
    const credentials = {username, password:'fixture-guild-password'};
    await post(admin, hub + '/users', {...credentials, role:'member', real_name:'测试' + username});
    const member = await browser.newContext({baseURL:base, serviceWorkers:'block'});
    await post(member, '/login', {...credentials, portal:'association'});
    applicants.push(member);
  }
  const [first, other] = applicants;
  const file = (await overview()).users.find(u => u.name === 'pilot01').file_id;
  const candidate = base + '/guild/promotions/' + file;
  const claim = async (member, id) => post(member, guild + '/action', {id, action:'take'});
  const quest = {name:'合成委托', mark:'控', detail:'材料说明', coins:20, capacity:2};
  const {id} = await post(admin, hub + '/quests', quest);
  for (const applicant of applicants) await claim(applicant, id);
  const image = await page.evaluate(() => {
    const c = document.createElement('canvas');
    c.width = c.height = 8;
    return c.toDataURL().split(',')[1];
  });
  const deliver = (member, note) => post(member, guild + '/action', {id, action:'deliver', note, image});
  const name = page.locator('[data-promotion-input] [name=name]');
  const login = page.locator('[data-promotion-input] [name=username]');
  const group = page.getByLabel(groupName);
  const draft = async () => [await name.inputValue(), await login.inputValue(), await group.isChecked()];
  const values = ['拟用姓名甲', 'corrected_login', true];
  const fillDraft = async () => {
    await name.fill(values[0]);
    await login.fill(values[1]);
    await group.check();
  };
  await page.goto(candidate);
  const original = await draft();
  await fillDraft();
  await page.getByRole('link', {name:'取消', exact:true}).click();
  await page.waitForURL('**/guild#users');
  await page.goto(candidate);
  assert.deepEqual(await draft(), original);
  await fillDraft();
  const closeClaim = async () => {
    await page.locator('#unresolved summary').first().click();
    await page.getByLabel('结案原因').fill('人员变动');
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url().includes('/close/') && r.request().method() === 'POST'),
      page.getByRole('button', {name:/结案并释放/}).click(),
    ]);
    return response.status();
  };
  await deliver(first, '甲的第一份材料');
  await deliver(other, '乙的材料中提及 pilot01');
  assert.equal(await closeClaim(), 409);
  await page.getByText(/委托状态已变化/).waitFor();
  assert.deepEqual(await draft(), values);
  await page.getByRole('link', {name:/审核此人的待审交付/}).click();
  const list = page.locator('#guild-deliveries-list article');
  await list.first().waitFor();
  assert.equal(await list.count(), 1);
  assert.match(await list.first().innerText(), /甲的第一份材料/);
  await page.locator('#delivery-filter-q').fill('pilot0');
  await page.locator('#delivery-match-count').filter({hasText:'2 条记录'}).waitFor();
  await page.goto(candidate);
  await page.goto(base + '/guild#deliveries?member=pilot01');
  await page.getByText('旧审核链接已失效，请从外部用户的转正档案重新进入审核。').waitFor();
  assert.equal(new URL(page.url()).hash, '#users');

  const delivery = (await overview()).deliveries.find(d => d.user_name === 'pilot01');
  const path = hub + '/deliveries/' + delivery.submission;
  const approve = page.locator('#guild-image-dialog').getByRole('button', {name:/审核通过/});
  const preview = async () => {
    await page.goto(candidate);
    await page.getByRole('link', {name:'查看图片并审核'}).click();
    await approve.waitFor();
  };
  await preview();
  await post(second, path + '/reject', {reason:'请提供新材料', revision:delivery.revision});
  await deliver(first, '甲的第二份材料');
  const attempt = async () => {
    const [result] = await Promise.all([page.waitForResponse(r => r.url().endsWith(path + '/approve')), approve.click()]);
    return result.status();
  };
  assert.equal(await attempt(), 409);
  await page.locator('#guild-image-error').filter({hasText:'重新核对'}).waitFor();
  assert.equal((await get(first, guild + '/profile')).balance, 0);
  await preview();
  assert.match(await page.locator('#guild-image-note').innerText(), /甲的第二份材料/);
  assert.equal(await attempt(), 200);
  assert.equal((await get(first, guild + '/profile')).balance, 20);

  const another = await post(admin, hub + '/quests', {...quest, name:'手动结案'});
  await claim(first, another.id);
  await page.goto(candidate);
  assert.equal(await closeClaim(), 303);
  await page.getByRole('button', {name:'确认转正'}).waitFor();
  await page.waitForFunction(() => !document.querySelector('#unresolved'));
  assert.deepEqual(await draft(), values);
  assert.equal(await page.getByRole('button', {name:'确认转正'}).isEnabled(), true);

  // Fail only the GET after a committed POST. The receipt and available balance
  // must survive, and retrying the read must not create another order.
  const title = '合成兑换奖赏';
  await post(admin, hub + '/rewards', {title, price:6, stock:3, image});
  const shop = await first.newPage();
  shop.on('pageerror', err => errors.push(err.message));
  shop.on('dialog', dialog => dialog.accept());
  await shop.goto(base + '/association/rewards.html');
  const card = shop.locator('#catalogue article').filter({hasText:title});
  const buy = card.getByRole('button', {name:'兑换'});
  await buy.waitFor();
  await shop.route('**/association/api/rewards', route =>
    route.fulfill({status:503, json:{error:'模拟刷新失败'}}), {times:1});
  await buy.click();
  await shop.locator('#notice').filter({hasText:'刷新失败'}).waitFor();
  assert.match(await card.getByRole('status').innerText(), /已提交，待审核.*14 铜币/);
  assert.match(await shop.locator('#balance').innerText(), /14 铜币/);
  assert.ok(await buy.isDisabled());
  await shop.getByRole('button', {name:'刷新记录'}).click();
  await shop.locator('#history p').filter({hasText:title}).waitFor();
  const state = await get(first, guild + '/rewards');
  assert.equal(state.history.length, 1);
  assert.equal(state.history[0].status, 'pending');
  assert.equal(state.balance, 14);
  assert.equal(state.items.find(item => item.title === title).stock, 2);
  assert.ok(await buy.isEnabled());
  // Deliberately place another order and lose just its POST response.
  // Reopening this tab must identify the receipt without posting again.
  await shop.route('**/association/api/rewards/redeem', async route => {
    const committed = await route.fetch();
    assert.equal(committed.status(), 200);
    await route.abort('failed');
  }, {times:1});
  await buy.click();
  await shop.waitForFunction(() => document.querySelector('#notice').textContent.length > 0);
  assert.equal(await card.getByRole('status').textContent(), '');
  await shop.reload();
  await card.getByRole('status').filter({hasText:/已提交，待审核.*8 铜币/}).waitFor();
  assert.equal((await get(first, guild + '/rewards')).history.length, 2);
  assert.deepEqual(errors, []);
  await Promise.all([first.close(), other.close(), page.close()]);
};
