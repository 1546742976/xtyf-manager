'use strict';
const assert = require('node:assert/strict');
const {randomUUID} = require('node:crypto');

module.exports = async function checkOfflineWorkspace({page, context, base, api, unit, taskId}) {
  const item = await api(page, '/api/assets/catalog/items', {
    name: 'PWA 离线启动入库测试', unit: '个', kind: 'consumable', request_id: randomUUID(),
  });
  const take = await api(page, '/api/assets/units/stocktakes', {
    campus_id: unit.campus_id, item_ids: [unit.item_id], scope: 'warehouse',
    reason: 'PWA 离线启动盘点测试', request_id: randomUUID(),
  });
  assert.equal(item.status, 200, JSON.stringify(item));
  assert.equal(take.status, 200, JSON.stringify(take));
  await page.goto(base+'/assets?stocktake='+take.id);
  await page.locator('#asset-save-stocktake').click();
  await page.locator('#asset-stocktake-saved').filter({hasText:'已保存'}).waitFor();
  const draftKey = String(taskId);
  const draftTitle = 'PWA 本机草稿冷启动测试';
  await page.evaluate(async ({key,title}) => {
    assertAccount(await XTYFPwaLocal.account());
    await XTYFPwaLocal.put('task-progress',key,{title,fields:{note:'重开后仍在',progress:'42'}});
    function assertAccount(account) { if(!account?.assets) throw Error('Missing verified asset workspace'); }
  },{key:draftKey,title:draftTitle});

  const cold = await context.newPage();
  await cold.setViewportSize({width:375,height:812});
  const csrf = await context.request.get(base+'/api/csrf');
  assert.equal(csrf.ok(), true);
  const headers = {'X-CSRF-Token': (await csrf.json()).csrf_token};
  async function setNetworkOffline(offline) {
    const response = await context.request.post(base+'/__pwa_fixture__/network', {
      headers, data:{offline},
    });
    assert.equal(response.ok(), true, await response.text());
    await context.setOffline(offline);
  }
  const printedCode = 'M:'+item.id;
  const unitCode = 'U:'+unit.id;
  try {
    await setNetworkOffline(true);
    await cold.goto(base+'/');
    await cold.getByRole('heading',{name:'离线工作台'}).waitFor();
    await cold.getByRole('heading',{name:draftTitle}).waitFor();
    await cold.getByText('草稿进度 42%',{exact:true}).waitFor();
    await cold.locator('#pwa-scan-start').click();
    const qrBytes = await cold.evaluate(async value => {
      const svg=new ZXing.BrowserQRCodeSvgWriter().write(value,240,240);
      svg.setAttribute('xmlns','http://www.w3.org/2000/svg');
      const image=new Image();
      image.src='data:image/svg+xml,'+encodeURIComponent(new XMLSerializer().serializeToString(svg));
      await image.decode();
      const canvas=document.createElement('canvas');
      canvas.width=canvas.height=240;
      const drawing=canvas.getContext('2d');
      drawing.fillStyle='white';
      drawing.fillRect(0,0,240,240);
      drawing.drawImage(image,0,0);
      const worker=new Worker('/static/asset-zxing-worker.js?offline=1');
      const pixels=drawing.getImageData(0,0,240,240).data.buffer;
      try {
        const decoded=await new Promise((resolve,reject)=>{
          const timer=setTimeout(()=>reject(Error('Offline QR decoder timed out')),5000);
          worker.onmessage=event=>{clearTimeout(timer);resolve(event.data.text);};
          worker.onerror=event=>{clearTimeout(timer);reject(Error(event.message));};
          worker.postMessage({generation:1,width:240,height:240,rgba:pixels},[pixels]);
        });
        if(decoded!==value) throw Error('Offline QR decoder returned the wrong label');
      } finally {
        worker.terminate();
      }
      const png=await new Promise(resolve=>canvas.toBlob(resolve,'image/png'));
      return Array.from(new Uint8Array(await png.arrayBuffer()));
    },printedCode);
    await cold.locator('#asset-camera-photo').setInputFiles({
      name:'offline-label.png',mimeType:'image/png',buffer:Buffer.from(qrBytes),
    });
    await cold.locator('#pwa-scan-result').filter({hasText:'已存入本机清单'}).waitFor();
    await cold.locator('#pwa-scan-close').click();
    await cold.locator('#pwa-scan-labels').getByText(printedCode,{exact:false}).waitFor();

    await cold.locator('#pwa-scan-target').selectOption(String(take.id));
    await cold.locator('#pwa-scan-start').click();
    await cold.locator('[data-scan-input=gun]').click();
    await cold.locator('#asset-scan-raw').fill(unitCode);
    await cold.getByRole('button',{name:'加入清单'}).click();
    await cold.locator('#pwa-scan-result').filter({hasText:'已存入本机清单'}).waitFor();
    await cold.reload();
    await cold.locator('#pwa-scan-target').selectOption(String(take.id));
    await cold.locator('#pwa-scan-labels').getByText(unitCode,{exact:false}).waitFor();
    await cold.locator('#pwa-scan-start').click();
    await cold.locator('[data-scan-input=gun]').click();
    await cold.locator('#asset-scan-raw').fill(unitCode);
    await cold.getByRole('button',{name:'加入清单'}).click();
    await cold.locator('#pwa-scan-result').filter({hasText:'已在清单中'}).waitFor();
    await cold.locator('#pwa-scan-close').click();

    await setNetworkOffline(false);
    await cold.locator('#pwa-scan-resume').click();
    await cold.locator('#asset-take-detail').getByRole('heading',{name:new RegExp('盘点 #'+take.id)}).waitFor();
    await cold.locator('[data-life=take-start-scan]').click();
    await cold.locator('#asset-scan-list').click();
    await cold.locator('#asset-scan-queue').getByText(unitCode,{exact:false}).waitFor();
    await cold.goto(base+'/assets?scan=receive');
    await cold.locator('#asset-scan-dialog[open]').waitFor();
    await cold.locator('#asset-scan-list').click();
    await cold.locator('#asset-scan-queue').getByText('PWA 离线启动入库测试',{exact:false}).waitFor();
  } finally {
    await setNetworkOffline(false);
    await cold.close();
  }
  const close = await api(page,'/api/assets/units/stocktakes/record',{
    take_id:take.id,action:'cancel',revision:take.event_id,reason:'PWA 离线启动测试结束',request_id:randomUUID(),
  });
  assert.equal(close.status,200,JSON.stringify(close));
  await page.evaluate(async ({draftKey,takeId,codes}) => {
    for(const {key,value} of await XTYFPwaLocal.list('asset-scans')){
      if(codes.includes(value.raw)) await XTYFPwaLocal.remove('asset-scans',key);
    }
    await XTYFPwaLocal.remove('task-progress',draftKey);
    await XTYFPwaLocal.remove('favorites','stocktake:'+takeId);
  },{draftKey,takeId:take.id,codes:[printedCode,unitCode]});
  await page.goto(base+'/tasks');
};
