'use strict';
const assert = require('node:assert/strict');
const {randomUUID} = require('node:crypto');

module.exports = async function checkPwaFavorites({page, context, base, api, unit}) {
  const questTitle = 'PWA 合成已领取委托';
  const requirements = '核对领取说明 <b>保留为纯文本</b>';
  const quest = await api(page, '/api/guild-hub/quests', {
    name: questTitle, detail: requirements, mark: '视', coins: 3, capacity: 2
  });
  assert.equal(quest.status, 200, JSON.stringify(quest));
  const claim = await api(page, '/association/api/action', {id: quest.id, action: 'take'});
  assert.equal(claim.status, 200, JSON.stringify(claim));

  await page.goto(base + '/association/');
  await page.locator('#turn-in').click();
  await page.locator('#entries .quest').filter({hasText: questTitle}).click();
  await page.locator('#contract-save-offline').click();
  await page.locator('#contract-offline-status').filter({hasText: '已保存'}).waitFor();

  await page.goto(base + '/assets');
  const stocktake = await api(page, '/api/assets/units/stocktakes', {
    campus_id: unit.campus_id, item_ids: [unit.item_id], scope: 'warehouse',
    reason: 'PWA 合成离线快照', request_id: randomUUID()
  });
  assert.equal(stocktake.status, 200, JSON.stringify(stocktake));
  await page.locator('#asset-takes').click();
  await page.locator('[data-life=take-open][data-id="' + stocktake.id + '"]').click();
  await page.locator('#asset-save-stocktake').click();
  await page.locator('#asset-stocktake-saved').filter({hasText: '已保存'}).waitFor();

  await context.setOffline(true);
  try {
    await page.goto(base + '/tasks');
    const favorites = page.locator('#pwa-favorites-list');
    const savedQuest = favorites.locator('article').filter({hasText: questTitle});
    await savedQuest.waitFor();
    assert.equal(await savedQuest.locator('.offline-favorite-detail').textContent(), requirements);
    assert.equal(await savedQuest.locator('.offline-favorite-detail b').count(), 0);
    const savedTake = favorites.locator('article').filter({hasText: '盘点 #' + stocktake.id});
    await savedTake.locator('summary').click();
    await savedTake.getByText('U:' + unit.id + ' · 待核实', {exact: true}).waitFor();
    assert.match(await savedTake.textContent(), /保存于/);
    await page.goto(base + '/static/pwa/offline.html#favorites');
    await page.getByRole('heading', {name: '离线收藏', level: 1}).waitFor();
    await savedQuest.getByRole('button').click();
    await savedQuest.waitFor({state: 'detached'});
    await page.reload();
    await savedTake.getByRole('button').click();
    await page.getByText('此设备暂无离线收藏。', {exact: true}).waitFor();
  } finally {
    await context.setOffline(false);
  }
  await page.goto(base + '/assets');
  const close = await api(page, '/api/assets/units/stocktakes/record', {
    take_id: stocktake.id, action: 'cancel', revision: stocktake.event_id,
    reason: 'PWA 合成快照测试结束', request_id: randomUUID()
  });
  assert.equal(close.status, 200, JSON.stringify(close));
  await page.goto(base + '/tasks');
};
