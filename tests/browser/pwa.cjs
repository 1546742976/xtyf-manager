'use strict';
const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path'), os = require('node:os');
const {spawn} = require('node:child_process');
const {chromium} = require('playwright');
const {recordFailure} = require('./diagnostics.cjs');
const checkTaskProgressDraft = require('./pwa_draft_checks.cjs');
const root = path.resolve(__dirname,'../..'), output = path.join(root,'.build-tools/pwa-check');
fs.mkdirSync(output,{recursive:true});
const profile = fs.mkdtempSync(path.join(os.tmpdir(),'xtyf-pwa-profile-'));
const server = spawn(process.env.REVIEW_PYTHON||'python',['-B','tests/browser/pwa_server.py'],{cwd:root,env:process.env,stdio:['ignore','pipe','pipe']});
const launch = {headless:true,...(process.env.REVIEW_CHROMIUM_PATH?{executablePath:process.env.REVIEW_CHROMIUM_PATH}:{}),args:['--no-sandbox']};
let context, browser, other, page, log='', phase='startup';
const passed=[], errors=[];
async function login(target,base,username='admin',password='pwa-browser-password',destination='/') {
  await target.goto(base+'/login');
  await target.locator('[name=username]').fill(username);await target.locator('[name=password]').fill(password);
  await target.locator('#login-form button[type=submit]').click();await target.waitForURL(base+destination);
}
async function api(target,url,data) {
 return target.evaluate(async({url,data})=>{
  const response=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  return {status:response.status,...await response.json()};
 },{url,data});
}
async function controlled(target) {
 await target.evaluate(async()=>{await navigator.serviceWorker.ready;if(!navigator.serviceWorker.controller)await new Promise(resolve=>navigator.serviceWorker.addEventListener('controllerchange',resolve,{once:true}));});
}
async function until(check,label) {
 const deadline=Date.now()+20000;
 do {if(await check())return;await new Promise(resolve=>setTimeout(resolve,50));}while(Date.now()<deadline);
 throw Error('Timed out waiting for '+label);
}
async function cacheSnapshot(target) {
 return target.evaluate(async()=>{
  const result={};for(const name of await caches.keys()){
   const cache=await caches.open(name);result[name]=[];
   for(const request of await cache.keys()){
    const response=await cache.match(request);
    result[name].push({url:request.url,type:response.headers.get('Content-Type'),size:(await response.arrayBuffer()).byteLength});
   }
  }return result;
 });
}
(async()=>{
 try {
  const base=await new Promise((resolve,reject)=>{
   const timer=setTimeout(()=>reject(Error('server timeout '+log)),30000);
   server.stderr.on('data',d=>log+=d);server.stdout.on('data',d=>{log+=d;const match=log.match(/PWA_URL=(\S+)/);if(match){clearTimeout(timer);resolve(match[1]);}});
   server.once('exit',code=>{clearTimeout(timer);reject(Error('server exited '+code+' '+log));});
  });
  const open=()=>chromium.launchPersistentContext(profile,{...launch,viewport:{width:1280,height:900},acceptDownloads:true});
  context=await open();page=context.pages()[0]||await context.newPage();page.on('pageerror',e=>errors.push(e.message));
  await login(page,base);await controlled(page);
  const fixture=await page.evaluate(async()=>await (await fetch('/__pwa_fixture__/data')).json());
  phase='metadata and same-origin icons';
  const manifest=await page.evaluate(async()=>{
   const link=document.querySelector('link[rel=manifest]');const response=await fetch(link.href);
   return {data:await response.json(),type:response.headers.get('Content-Type'),url:link.href,secure:isSecureContext};
  });
  assert.equal(manifest.secure,true);assert.match(manifest.type,/application\/manifest\+json/);
  for(const field of ['id','start_url','scope'])assert.equal(manifest.data[field],'/');
  assert.equal(manifest.data.display,'standalone');assert.equal(manifest.data.icons.length,3);
  for(const icon of manifest.data.icons){
   const loaded=await page.evaluate(async src=>{const image=new Image();image.src=src;await image.decode();return [image.naturalWidth,image.naturalHeight];},icon.src);
   assert.deepEqual(loaded,icon.sizes.split('x').map(Number));
  }
  assert.equal((await page.evaluate(async()=>{const r=await navigator.serviceWorker.getRegistration();return r.scope;})),base+'/');
  passed.push('manifest, real icons, secure loopback and root service-worker registration');

  phase='public UI CSS is reused on the next page';
  await page.goto(base+'/tasks');
  const css = await page.evaluate(() => {
   const url = document.querySelector('link[href^="/static/ui.css?v="]').href;
   const entry = performance.getEntriesByName(url).at(-1);
   return {size:entry.decodedBodySize, transferred:entry.transferSize};
  });
  assert.ok(css.size > 0);
  assert.equal(css.transferred,0);
  await page.goto(base+'/');
  passed.push('a second page reuses the public stylesheet without transferring bytes');

  phase='share target adds an image to a selected delivery draft only';
  const shareTarget=manifest.data.share_target;
  assert.deepEqual([shareTarget.action,shareTarget.method,shareTarget.enctype,shareTarget.params.files[0].name],
   ['/pwa/share','POST','multipart/form-data','images']);
  const shareFixture=await page.evaluate(async()=>{
   const title='PWA share delivery fixture';
   const token=(await (await fetch('/api/csrf')).json()).csrf_token;
   async function post(url,data){
    const response=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':token},body:JSON.stringify(data)});
    if(!response.ok)throw new Error(`Share fixture failed with ${response.status}`);
    return response.json();
   }
   const quest=await post('/api/guild-hub/quests',{name:title,detail:'Delivery with a shared photo',mark:'视',coins:1,capacity:3});
   await post('/association/api/action',{id:quest.id,action:'take'});
   return {id:quest.id,title};
  });
  const sharedPng='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j+6kAAAAASUVORK5CYII=';
  await page.goto(base+'/association/');
  await page.locator('#hall').waitFor();await controlled(page);
  await page.evaluate(async()=>{await XTYFPwaLocal.owner();});
  const shareNavigation=page.waitForEvent('domcontentloaded');
  await page.evaluate(({action,fixture})=>{
   const form=document.createElement('form');form.method='post';form.action=action;form.enctype='multipart/form-data';
   const input=document.createElement('input');input.type='file';input.name='images';
   const files=new DataTransfer(), bytes=Uint8Array.from(atob(fixture),letter=>letter.charCodeAt(0));
   files.items.add(new File([bytes],'pwa-shared.png',{type:'image/png'}));input.files=files.files;
   form.append(input);document.body.append(form);form.requestSubmit();
  },{action:shareTarget.action,fixture:sharedPng});
  await shareNavigation;
  await page.locator('#entries [role=status]').filter({hasText:'pwa-shared.png'}).waitFor();
  await page.locator('#entries .title-plank').filter({hasText:shareFixture.title}).click();
  const sharedSummary=page.locator('#delivery [data-pwa-draft-files]').filter({hasText:'pwa-shared.png'});
  await sharedSummary.waitFor();
  await until(()=>page.evaluate(async()=>!(await XTYFPwaLocal.list('tavern-incoming-shares')).length),'share moved to quest draft');
  await page.locator('#delivery [name=note]').fill('PWA 合成交付草稿');
  await page.evaluate(async()=>{await XTYFDrafts.flush();});
  await page.reload();await page.locator('#turn-in').click();
  await page.locator('#entries .title-plank').filter({hasText:shareFixture.title}).click();await sharedSummary.waitFor();
  assert.equal(await page.locator('#delivery [name=note]').inputValue(),'PWA 合成交付草稿');
  const shareQuest=await page.evaluate(async id=>{
   const response=await fetch('/association/api/quests');
   return (await response.json()).quests.find(quest=>quest.id===id).status;
  },shareFixture.id);
  assert.equal(shareQuest,'taken','adding the shared image never submits the quest');
  const noWorkerShare=await context.request.post(base+shareTarget.action,{maxRedirects:0,multipart:{images:{
   name:'pwa-fallback.png',mimeType:'image/png',buffer:Buffer.from(sharedPng,'base64'),
  }}});
  assert.equal(noWorkerShare.status(),303);
  assert.match(noWorkerShare.headers().location,/shared-picture=unavailable$/);
  passed.push('browser multipart navigation adds a shared picture to the selected local quest draft without submitting it');

  phase='persistent profile restarts offline with its drafts';
  const cookies=await context.cookies();assert.ok(cookies.some(c=>c.name==='session'&&c.httpOnly&&c.expires>Date.now()/1000+86400));
  await context.close();
  context=await open();
  page=context.pages()[0]||await context.newPage();
  page.on('pageerror',e=>errors.push(e.message));
  await context.setOffline(true);
  try {
   await page.goto(base+'/');
   await page.getByRole('heading',{name:'离线工作台',exact:true}).waitFor();
   await page.locator('#pwa-offline-draft-list').getByText('PWA 合成交付草稿',{exact:true}).waitFor();
  } finally {
   await context.setOffline(false);
  }
  passed.push('closing the browser and reopening its profile offline restores the workbench and a saved delivery draft');

  phase='persistent login and shared account theme';
  await page.goto(base+'/tasks');await controlled(page);
  assert.equal(new URL(page.url()).pathname,'/tasks');
  browser=await chromium.launch(launch);other=await browser.newContext();const second=await other.newPage();await login(second,base);
  await page.goto(base+'/account');assert.equal((await api(page,'/api/account/preferences',{theme:'dark'})).ok,true);
  await second.reload();assert.equal(await second.locator('html').getAttribute('data-theme'),'dark');
  // All server-rendered shells consume the same preferences and install metadata.
  for(const url of ['/','/tasks','/assets','/members','/funds/','/invoices/','/account']){
   await page.goto(base+url);assert.equal(await page.locator('link[rel=manifest]').count(),1);
   assert.equal(await page.locator('html').getAttribute('data-theme'),'dark');
  }
  await page.goto(base+'/account');await page.setViewportSize({width:375,height:812});
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  assert.match(await page.locator('#pwa-status').textContent(),/浏览器|安装|独立窗口/);
  await page.evaluate(()=>{
   window.pwaSyntheticPromptCalls=0;
   const event=new Event('beforeinstallprompt',{cancelable:true});
   event.prompt=async()=>{window.pwaSyntheticPromptCalls++;};event.userChoice=Promise.resolve({outcome:'dismissed'});
   window.dispatchEvent(event);
  });
  assert.equal(await page.evaluate(()=>window.pwaSyntheticPromptCalls),0,'installation is never prompted automatically');
  await page.locator('#pwa-install').click();
  await page.locator('#pwa-status').filter({hasText:'已取消安装'}).waitFor();
  const accountPush = page.locator('[data-account-push]');
  await accountPush.getByText('应用通知', {exact:true}).click();
  await accountPush.locator('[data-push-status]').filter({hasText:'服务器尚未启用应用通知'}).waitFor();
  assert.equal(await page.evaluate(()=>window.pwaSyntheticPromptCalls),1);
  assert.equal(await page.locator('#pwa-install').isVisible(),false);
  await page.screenshot({path:path.join(output,'account-mobile.png'),fullPage:true});
  passed.push('persistent-profile close/reopen preserves session; independent login refresh receives account theme; mobile account installation and notification settings');

  phase='Android Edge push subscription diagnostics';
  const pushPage = await context.newPage();
  const realEndpoint = 'https://fcm.googleapis.com/fcm/send/browser-fixture';
  let writes = 0, endpoint = null, testSent = false;
  try {
   await pushPage.addInitScript(realEndpoint => {
    Object.defineProperty(navigator, 'userAgent', {
     value: 'Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 Chrome/143.0 Mobile Safari/537.36 EdgA/143.0',
    });
    Object.defineProperty(Notification, 'permission', {get: () => 'granted'});
    let attempts = 0, subscription = null;
    PushManager.prototype.getSubscription = async () => subscription;
    PushManager.prototype.subscribe = async ({applicationServerKey}) => {
     if (++attempts === 1) throw new DOMException('Registration failed', 'AbortError');
     const endpoint = attempts === 2 ? 'https://permanently-removed.invalid/fcm/send/fake' : realEndpoint;
     subscription = {
      endpoint,
      options: {applicationServerKey},
      unsubscribe: async () => { subscription = null; return true; },
      toJSON: () => {
       if (attempts === 2) throw new TypeError('The placeholder cannot be serialized');
       return {endpoint, keys: {p256dh: 'synthetic', auth: 'synthetic'}};
      },
     };
     return subscription;
    };
   }, realEndpoint);
   await pushPage.route('**/association/api/push', async route => {
    if (route.request().method() === 'GET') {
     await route.fulfill({json: {public_key: 'AA', endpoint,
      test_delivery: testSent ? {state:'accepted', code:201} : undefined}, headers: {'X-CSRF-Token':'browser-fixture'}});
    } else if (route.request().postDataJSON().action === 'test') {
     testSent = true;
     await route.fulfill({json: {ok: true, test_delivery: {state:'queued', code:null}}});
    } else if (++writes === 1) {
     await route.fulfill({status: 502, contentType: 'text/html', body: '<p>Bad Gateway</p>'});
    } else {
     endpoint = route.request().postDataJSON().endpoint;
     await route.fulfill({json: {ok: true}});
    }
   });
   await pushPage.goto(base+'/account');
   const pushSettings = pushPage.locator('[data-account-push]');
   const pushStatus = pushSettings.locator('[data-push-status]');
   const enable = pushSettings.getByRole('button', {name:'开启此设备通知'});
   await pushSettings.locator('summary').click();
   await enable.click();
   await pushStatus.filter({hasText:'浏览器未能建立通知订阅（AbortError）'}).waitFor();
   await enable.click();
   await pushStatus.filter({hasText:/返回了无效的推送地址.*Chrome 或 Firefox/}).waitFor();
   assert.equal(writes, 0);
   await enable.click();
   await pushStatus.filter({hasText:'通知服务器返回异常（HTTP 502）'}).waitFor();
   await enable.click();
   await pushStatus.filter({hasText:'已开启此设备的应用通知'}).waitFor();
   assert.equal(endpoint, realEndpoint);
   assert.equal(writes, 2);
   const delivery = pushSettings.locator('[data-push-test-status]');
   await pushSettings.getByRole('button', {name:'发送测试通知'}).click();
   await delivery.filter({hasText:'测试通知已排队'}).waitFor();
   await delivery.filter({hasText:'推送服务已接收测试通知'}).waitFor();
  } finally {
   await pushPage.close();
  }
  passed.push('Android Edge push gets distinct browser, placeholder and HTTP errors; a valid subscription can retry and see push-service acceptance');

  phase='tavern install hint leads to installation and notifications in the profile';
  await page.emulateMedia({reducedMotion:'reduce'});
  await page.setViewportSize({width:1280,height:900});
  await page.goto(base+'/association/?view=commissions');
  const hint = page.locator('[data-guild-install]'), boardFrame = page.locator('.board-frame');
  await hint.waitFor({state:'visible'});
  let hintBox = await hint.boundingBox(), boardBox = await boardFrame.boundingBox();
  assert.ok(hintBox.x + hintBox.width <= boardBox.x);
  await page.setViewportSize({width:375,height:812});
  hintBox = await hint.boundingBox(); boardBox = await boardFrame.boundingBox();
  assert.ok(hintBox.y + hintBox.height <= boardBox.y);
  assert.equal(await page.locator('#board [data-install-action], #board [data-guild-push]').count(),0);
  await page.locator('#lower').click();
  await page.locator('#turn-in').click();
  await page.locator('#board[open]').waitFor();
  assert.equal(await hint.isVisible(),false);
  await page.locator('#lower').click();
  await page.locator('#take').click();
  await hint.waitFor({state:'visible'});
  await page.evaluate(()=>{
   window.guildInstallPromptCalls=0;
   const event=new Event('beforeinstallprompt',{cancelable:true});
   event.prompt=async()=>{window.guildInstallPromptCalls++;};
   event.userChoice=Promise.resolve({outcome:'dismissed'});
   window.dispatchEvent(event);
  });
  await hint.getByRole('link',{name:'前往冒险家名册'}).click();
  await page.waitForURL(base+'/association/profile.html#app-settings');
  const appSettings=page.locator('#app-settings');
  await appSettings.waitFor({state:'visible'});
  assert.equal(await page.evaluate(()=>document.activeElement.id),'app-settings-title');
  assert.equal(await page.evaluate(()=>window.guildInstallPromptCalls),0);
  await appSettings.getByRole('button',{name:'安装巡天御风管理系统'}).click();
  await appSettings.locator('[data-install-status]').filter({hasText:'已取消安装'}).waitFor();
  assert.equal(await page.evaluate(()=>window.guildInstallPromptCalls),1);
  await appSettings.locator('summary').filter({hasText:'酒馆通知'}).click();
  await appSettings.locator('[data-push-status]').filter({hasText:'服务器尚未启用应用通知'}).waitFor();
  await page.evaluate(()=>window.dispatchEvent(new Event('appinstalled')));
  await appSettings.locator('[data-install-status]').filter({hasText:'巡天御风管理系统已安装'}).waitFor();
  assert.equal(await appSettings.locator('[data-install-action]').isVisible(),false);
  assert.equal(await appSettings.locator('[data-guild-push]').isVisible(),true);
  await page.locator('.return-sign').click();
  await page.locator('#take').click();
  await page.locator('#board[open]').waitFor();
  assert.equal(await hint.isVisible(),false);
  passed.push('guild layout and hint link lead to profile installation and per-device notifications');
  await page.emulateMedia({reducedMotion:null});
  await page.setViewportSize({width:375,height:812});

  phase='task progress draft survives offline submission and page reload';
  await checkTaskProgressDraft({page, context, base, taskId: fixture.task_id});
  passed.push('offline task progress and photos survive a failed write and reload, then clear after a confirmed submission');

  phase='camera denial and file controls under the worker';
  await page.goto(base+'/assets');await page.locator('#asset-content[aria-busy=false]').waitFor();
  await page.locator('#asset-scan-general').click();await page.locator('[data-scan-input=camera]').click();
  await page.evaluate(()=>Object.defineProperty(navigator,'mediaDevices',{configurable:true,value:{getUserMedia:async()=>{throw new DOMException('denied','NotAllowedError');}}}));
  await page.locator('#asset-camera-start').click();await page.locator('#asset-camera-status').filter({hasText:/权限|授权|允许|拒绝/}).waitFor();
  assert.equal(await page.locator('#asset-camera-photo').getAttribute('type'),'file');
  await page.locator('[data-scan-input=gun]').click();assert.equal(await page.locator('#asset-scan-raw').isVisible(),true);
  await page.locator('#asset-scan-close').click();
  await page.evaluate(async values=>await AssetLabels.open(values),fixture.units);
  await page.locator('#asset-label-preview canvas').first().waitFor();
  const pdfBytes=Buffer.from(await page.locator('#asset-label-download').evaluate(async link=>Array.from(new Uint8Array(await (await fetch(link.href)).arrayBuffer()))));
  assert.equal(pdfBytes.subarray(0,5).toString(),'%PDF-');
  const downloaded=page.waitForEvent('download');await page.locator('#asset-label-download').click();
  assert.deepEqual(fs.readFileSync(await (await downloaded).path()),pdfBytes);
  await page.locator('#asset-label-close').click();
  const attachment=await page.evaluate(async task=>{
   const canvas=document.createElement('canvas');canvas.width=32;canvas.height=32;
   canvas.getContext('2d').fillRect(0,0,32,32);
   const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/png'));
   const form=new FormData();form.append('files',blob,'pwa-synthetic.png');form.append('description','PWA synthetic upload');
   const response=await fetch(`/api/task/${task}/attachments`,{method:'POST',body:form});
   return {status:response.status,...await response.json()};
  },fixture.task_id);
  assert.equal(attachment.status,200,JSON.stringify(attachment));
  const attachmentURL=attachment.attachments[0].url;
  const image=await page.evaluate(async url=>{
   const response=await fetch(url);
   return {status:response.status,type:response.headers.get('Content-Type'),
    disposition:response.headers.get('Content-Disposition'),size:(await response.arrayBuffer()).byteLength};
  },attachmentURL);
  assert.equal(image.status,200);assert.match(image.type,/image\//);assert.ok(image.size>0);
  assert.match(image.disposition,/attachment;.*pwa-synthetic\.png/i);
  // Exercise an actual download without depending on the assets page's layout and pointer handlers.
  const [imageDownload]=await Promise.all([
   page.waitForEvent('download'),
   page.evaluate(url=>{
    const link=document.createElement('a');
    link.href=url;link.download='pwa-synthetic.png';link.setAttribute('data-no-image-preview','');
    document.body.append(link);link.click();link.remove();
   },attachmentURL),
  ]);
  assert.equal(fs.statSync(await imageDownload.path()).size,image.size);
  // The actual authenticated PDF generator still returns bytes, never cached.
  const pdf=await page.evaluate(async()=>{
   const response=await fetch('/api/assets/labels.pdf?item_ids=999999');return {status:response.status,type:response.headers.get('Content-Type')};
  });
  assert.ok(pdf.status>=400,'invalid private PDF target retains the server error');
  assert.equal(await page.locator('#asset-label-download').getAttribute('download'),'asset-labels.pdf');
  await page.goto(base+'/invoices/');assert.ok(await page.locator('input[type=file]').count()>0);
  passed.push('camera denial keeps photo/manual inputs; actual label PDF preview/download and multipart image upload/protected download work under worker; private errors retain meaning');

  phase='private-cache isolation and offline navigation';
  await page.goto(base+'/tasks');
  const before=await cacheSnapshot(page);const owned=Object.keys(before).filter(name=>name.startsWith('xtyf-pwa-public-'));
  assert.equal(owned.length,1);assert.ok(before[owned[0]].length>=2);
  const scannerFiles = new Set(['/static/assets.css','/static/asset-camera.js','/static/asset-zxing-worker.js',
   '/static/vendor/asset-tools/zxing.js']);
  for(const rows of Object.values(before))for(const row of rows){
   const cachedPath = new URL(row.url).pathname;
   assert.ok(/^\/static\/(pwa\/|pwa\.(js|css)$)/.test(cachedPath)||scannerFiles.has(cachedPath),cachedPath);
   assert.ok(row.size<=512*1024);
  }
  await context.setOffline(true);
  const apiOffline=await page.evaluate(async()=>{try{await fetch('/api/data');return false;}catch(_){return true;}});assert.equal(apiOffline,true);
  await page.goto(base+'/tasks');assert.match(await page.locator('h1').textContent(),/离线工作台/);
  assert.equal(await page.locator('.task,[data-task-id]').count(),0);
  assert.equal(await page.evaluate(()=>document.documentElement.textContent.includes('PWA-PRIVATE-TASK-SENTINEL')),false);
  await page.screenshot({path:path.join(output,'offline.png'),fullPage:true});
  await context.setOffline(false);await page.locator('#pwa-offline-retry').click();await page.locator('.workspace-sidebar').waitFor();
  await require('./pwa_asset_scan_checks.cjs')({page,context,base,api,unit:fixture.units[0]});
  passed.push('offline intake and stocktake scans survive a reload and are matched before submission');
  await require('./pwa_favorites_checks.cjs')({page,context,base,api,unit:fixture.units[0]});
  passed.push('selected quest and inventory snapshots can be opened and removed offline');
  phase='cold offline start opens a usable workbench';
  await require('./pwa_offline_workspace_checks.cjs')({page,context,base,api,unit:fixture.units[0],taskId:fixture.task_id});
  passed.push('a fresh offline window opens drafts and scans a real QR image; saved labels return to live review');
  await page.evaluate(async()=>{for(const name of await caches.keys())await caches.delete(name);});
  await page.reload();assert.equal(new URL(page.url()).pathname,'/tasks');
  passed.push('only bounded public resources cached; offline APIs fail; navigation gets data-free notice; online retry and cache deletion preserve session');

  phase='deployment update waits without discarding drafts';
  await other.close();other=null;await browser.close();browser=null;
  await page.goto(base+'/account');
  const oldVersion=await page.evaluate(async()=>{const r=await fetch('/sw.js');return (await r.text()).match(/"version":\s*"([^"]+)"/)[1];});
  // Profile loading populates the username asynchronously. Start each draft
  // only after the account page enables saving the loaded profile.
  async function fillAccountDraft(target, value) {
    await target.locator('#account-profile-form [type=submit]:enabled').waitFor();
    await target.locator('#account-profile-form [name=username]').fill(value);
  }
  await fillAccountDraft(page,'unsaved-pwa-draft');
  const release=await api(page,'/__pwa_fixture__/release',{});assert.equal(release.ok,true);assert.notEqual(release.version,oldVersion);
  await page.evaluate(async()=>{await (await navigator.serviceWorker.getRegistration()).update();});
  await until(()=>page.evaluate(async()=>Boolean((await navigator.serviceWorker.getRegistration())?.waiting)),'waiting update');
  assert.equal(await page.locator('#account-profile-form [name=username]').inputValue(),'unsaved-pwa-draft');
  await page.locator('#pwa-status').filter({hasText:'更新已准备好'}).waitFor();
  await context.close();context=await open();page=context.pages()[0]||await context.newPage();await page.goto(base+'/account');await controlled(page);
  await until(()=>page.evaluate(async version=>{
   const names=(await caches.keys()).filter(n=>n.startsWith('xtyf-pwa-public-'));return names.length===1&&names[0].endsWith(version);
  },release.version),'new cache activation');
  passed.push('new worker waits with draft intact; closing all windows activates new content version and removes old owned cache');

  phase='explicit update reloads only the requesting window';
  const watching = await context.newPage();
  await watching.goto(base+'/account');await controlled(watching);
  await fillAccountDraft(watching,'work-in-second-window');
  await page.goto(base+'/account?from=pwa#profile');
  await fillAccountDraft(page,'work-in-first-window');
  assert.equal((await api(page,'/__pwa_fixture__/release',{})).ok,true);
  await page.evaluate(async()=>{await (await navigator.serviceWorker.getRegistration()).update();});
  const update = page.locator('.pwa-update-action');
  await update.waitFor();
  const guildUpdate = await context.newPage();
  await guildUpdate.emulateMedia({reducedMotion:'reduce'});
  await guildUpdate.goto(base+'/association/');
  await guildUpdate.locator('.pwa-update-action').waitFor();
  await guildUpdate.evaluate(()=>{window.pwaUpdateNotice=document.querySelector('.pwa-update-notice');});
  await guildUpdate.locator('a[data-scene-spot="profile"]').click();
  await guildUpdate.waitForURL(base+'/association/profile.html');
  assert.equal(await guildUpdate.evaluate(()=>window.pwaUpdateNotice===document.querySelector('.pwa-update-notice')),true);
  await guildUpdate.close();
  page.once('dialog',dialog=>dialog.dismiss());
  await update.click();
  assert.equal(await page.locator('#account-profile-form [name=username]').inputValue(),'work-in-first-window');
  assert.equal(await page.evaluate(async()=>Boolean((await navigator.serviceWorker.getRegistration()).waiting)),true);
  await page.evaluate(()=>{
   document.getElementById('account-profile-form').reset();
   window.XTYFDrafts={flush:async()=>{
    sessionStorage.setItem('pwa-test-draft-flushed','yes');
    if(!sessionStorage.getItem('pwa-test-allow-update')) throw new Error('synthetic draft write failure');
   }};
  });
  await update.click();
  await page.locator('.pwa-update-notice [role=status]').filter({hasText:'本机草稿暂未保存'}).waitFor();
  assert.equal(await page.evaluate(async()=>Boolean((await navigator.serviceWorker.getRegistration()).waiting)),true);
  await page.evaluate(()=>sessionStorage.setItem('pwa-test-allow-update','yes'));
  const reloaded=page.waitForEvent('domcontentloaded');
  await update.click();await reloaded;
  assert.equal(page.url(),base+'/account?from=pwa#profile');
  assert.equal(await page.evaluate(()=>sessionStorage.getItem('pwa-test-draft-flushed')),'yes');
  await watching.locator('.pwa-update-action').waitFor();
  assert.equal(await watching.locator('#account-profile-form [name=username]').inputValue(),'work-in-second-window');
  await watching.close();
  passed.push('one-click update honors edits and draft write failures, reloads the same URL, and preserves the other window');

  phase='logout and account switch';
  const stale = await context.newPage();
  await stale.goto(base+'/association/profile.html?view=tasks');
  await stale.locator('#guild-profile-tasks:focus').waitFor();
  await stale.evaluate(async()=>{
   await XTYFPwaLocal.put('fixture','cross-tab',{revision:1});
   await XTYFPwaLocal.put('fixture','cross-tab',{revision:2});
   if(await XTYFPwaLocal.removeIf('fixture','cross-tab',1))throw new Error('Tracked newer draft was removed');
  });
  await page.locator('form[action="/logout"] button').click();await page.waitForURL(/\/login/);
  assert.equal(await stale.evaluate(()=>XTYFPwaLocal.owner()),null);
  assert.equal(await stale.evaluate(()=>XTYFPwaLocal.get('fixture','cross-tab')),null);
  assert.equal(await page.evaluate(async url=>(await fetch(url)).status,attachmentURL),401);
  await page.goto(base+'/tasks');await page.waitForURL(/\/login/);
  await login(page,base,'pwa_member_b','pwa-member-initial','/account');
  assert.equal((await api(page,'/api/password',{old:'pwa-member-initial',new:'pwa-member-password'})).ok,true);
  await page.goto(base+'/account');assert.equal(await page.locator('html').getAttribute('data-theme'),'light');
  assert.equal(await page.evaluate(()=>XTYFPwaLocal.get('fixture','cross-tab')),null);
  await stale.close();
  for(const rows of Object.values(await cacheSnapshot(page)))for(const row of rows)assert.ok(new URL(row.url).pathname.startsWith('/static/'));
  passed.push('my commissions shortcut lands on its heading; logout clears device records for stale tabs and the next account');

  phase='worker retirement leaves unrelated storage and cookies intact';
  await page.evaluate(async()=>{await caches.open('unrelated-test-cache');localStorage.setItem('pwa-test-preserved','yes');});
  assert.equal((await api(page,'/__pwa_fixture__/retire',{})).ok,true);
  await page.evaluate(async()=>{await (await navigator.serviceWorker.getRegistration()).update();});
  // Unregister visibility can change while the activate event is still running.
  // Wait for both observable parts of the asynchronous retirement to finish.
  await until(()=>page.evaluate(async()=>!(await navigator.serviceWorker.getRegistration())&&
    !(await caches.keys()).some(name=>name.startsWith('xtyf-pwa-public-'))),'complete retirement');
  const retired=await page.evaluate(async()=>({names:await caches.keys(),value:localStorage.getItem('pwa-test-preserved')}));
  assert.deepEqual(retired.names,['unrelated-test-cache']);assert.equal(retired.value,'yes');
  await page.reload();assert.equal(new URL(page.url()).pathname,'/account');
  assert.equal(await page.locator('link[rel=manifest]').count(),0);
  passed.push('retirement unregisters and removes only PWA caches, retaining session and unrelated local state');
  assert.deepEqual(errors,[]);
  fs.writeFileSync(path.join(output,'result.json'),JSON.stringify({ok:true,passed,realDevices:false,production:false,actualInstallation:false},null,2));
  console.log('PWA_OK '+JSON.stringify({passed,realDevices:false,production:false,actualInstallation:false}));
 }catch(error){
  console.error('PWA failed during '+phase, error);
  await recordFailure(error,{output,page,engine:'Chromium',phase,passed,pageErrors:errors});console.error(log.slice(-3500));process.exitCode=1;
 }finally{
  if(other)await other.close();if(browser)await browser.close();if(context)await context.close();server.kill();fs.rmSync(profile,{recursive:true,force:true});
 }
})();
