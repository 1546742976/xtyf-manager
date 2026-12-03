'use strict';
const assert = require('node:assert/strict');
const {randomUUID} = require('node:crypto');

module.exports = async function checkPwaAssetScan({page, context, base, api, unit}) {
  const get = path => page.evaluate(async path => {
    const response = await fetch(path);
    if (!response.ok) throw Error('Could not read scanner fixture: ' + response.status);
    return response.json();
  }, path);
  const capture = raw => page.evaluate(raw => AssetScan.resolve(raw), raw);
  const openList = () => page.locator('#asset-scan-list').click();
  const savedScans = () => page.evaluate(async () => {
    await XTYFPwaLocal.flush();
    return XTYFPwaLocal.list('asset-scans');
  });
  const confirm = page.locator('#asset-scan-confirm');
  const scanRows = page.locator('#asset-scan-queue li');

  await page.goto(base + '/assets?scan=1');
  await page.locator('#asset-scan-dialog[open]').waitFor();
  assert.equal(await page.locator('#asset-scan-mode').inputValue(), 'general');
  assert.equal(await page.locator('#asset-scan-dialog.asset-scan-camera-active').count(), 0);
  await page.locator('[data-scan-input=gun]').click();
  await page.locator('#asset-scan-raw').waitFor();

  const item = await api(page, '/api/assets/catalog/items', {
    name: 'PWA 扫码草稿耗材', unit: '个', kind: 'consumable', request_id: randomUUID()
  });
  assert.equal(item.status, 200, JSON.stringify(item));
  const raw = 'M:' + item.id;
  const offlineRequests = [];
  const collectRequest = request => {
    if (new URL(request.url()).pathname.startsWith('/api/assets/scan/')) offlineRequests.push(request.url());
  };

  await page.locator('#asset-scan-mode').selectOption('receive');
  page.on('request', collectRequest);
  await context.setOffline(true);
  try {
    await page.waitForFunction(() => !navigator.onLine);
    assert.equal((await capture(raw)).status, 'queued');
    assert.equal((await capture(raw)).status, 'duplicate');
    await openList();
    assert.equal(await scanRows.count(), 1);
    assert.match(await scanRows.textContent(), /联网后识别/);
    assert.equal(await confirm.isDisabled(), true);
    assert.deepEqual(offlineRequests, []);
    assert.equal((await savedScans())[0].value.raw, raw);
  } finally {
    page.off('request', collectRequest);
    await context.setOffline(false);
  }

  await page.reload();
  await page.locator('#asset-content[aria-busy=false]').waitFor();
  if (!await page.locator('#asset-scan-dialog[open]').count()) {
    await page.locator('#asset-scan-general').click();
  }
  await page.locator('#asset-scan-mode').selectOption('receive');
  await openList();
  await scanRows.filter({hasText: '已匹配'}).waitFor();
  assert.equal((await get('/api/assets/items/' + item.id)).campuses[0].available, 0);
  await confirm.click();
  await page.locator('#asset-form [name=q0]').fill('3');
  await page.locator('#asset-form [name=c0]').selectOption(String(unit.campus_id));
  await page.locator('#asset-form [name=reason]').fill('PWA 扫码草稿核对');
  await page.locator('#asset-save').click();
  await page.locator('#asset-dialog').waitFor({state: 'hidden'});
  await page.locator('#asset-scan-dialog[open]').waitFor();
  assert.equal((await get('/api/assets/items/' + item.id)).campuses[0].available, 3);
  assert.equal((await savedScans()).length, 0);
  await page.locator('#asset-scan-close').click();

  const stocktake = await api(page, '/api/assets/units/stocktakes', {
    campus_id: unit.campus_id, item_ids: [unit.item_id], scope: 'warehouse',
    reason: 'PWA 合成扫码盘点', request_id: randomUUID()
  });
  assert.equal(stocktake.status, 200, JSON.stringify(stocktake));
  const activeTake = '/api/assets/units/stocktakes/' + stocktake.id;
  const openCount = async () => {
    await page.locator('#asset-takes').click();
    await page.locator(`[data-life=take-open][data-id="${stocktake.id}"]`).click();
    await page.locator('[data-life=take-start-scan]').click();
    await page.locator('#asset-scan-dialog[open]').waitFor();
  };
  await openCount();
  await context.setOffline(true);
  try {
    await page.waitForFunction(() => !navigator.onLine);
    assert.equal((await capture('U:' + unit.id)).status, 'queued');
    assert.equal((await capture('U:' + unit.id)).status, 'duplicate');
    await openList();
    await scanRows.filter({hasText: '联网后识别'}).waitFor();
    assert.equal(await confirm.isDisabled(), true);
    assert.equal((await savedScans())[0].value.takeId, stocktake.id);
  } finally {
    await context.setOffline(false);
  }

  await page.reload();
  await openCount();
  await openList();
  await scanRows.filter({hasText: 'U:' + unit.id}).waitFor();
  await page.waitForFunction(() => !document.querySelector('#asset-scan-confirm').disabled);
  assert.equal((await get(activeTake)).units[0].seen_at, null);
  await confirm.click();
  await page.locator('#asset-form [name=reason]').fill('PWA 盘点核对');
  await page.locator('#asset-save').click();
  await page.locator('#asset-dialog').waitFor({state: 'hidden'});
  const counted = await get(activeTake);
  assert.ok(counted.units[0].seen_at);
  assert.equal((await savedScans()).length, 0);
  const closed = await api(page, '/api/assets/units/stocktakes/record', {
    take_id: stocktake.id, action: 'close', revision: counted.revision,
    reason: 'PWA 合成扫码盘点完成', request_id: randomUUID()
  });
  assert.equal(closed.status, 200, JSON.stringify(closed));
  await page.goto(base + '/assets');
};
