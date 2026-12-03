'use strict';
const test = require('node:test'), assert = require('node:assert/strict');
const fs = require('node:fs'), vm = require('node:vm'), crypto = require('node:crypto');
const origin = 'https://manager.example.invalid';
const offline = '/static/pwa/offline.html', publicJS = '/static/pwa.js', camera = '/static/asset-camera.js';
const bundleURL = path => '/pwa/resources/test-one' + path.slice('/static'.length);
const assetPath = url => new URL(url, origin).pathname.replace(/^\/pwa\/resources\/test-one\//, '/static/');
const icon = '/static/pwa/icon-192.png';
function fixture(offlineCamera = false, previousStores = new Map()) {
  const bodies = {[offline]: fs.readFileSync('static/pwa/offline.html'), [publicJS]: fs.readFileSync('static/pwa.js'),
    [icon]:fs.readFileSync('static/pwa/icon-192.png')};
  const types = {[offline]:'text/html', [publicJS]:'text/javascript', [icon]:'image/png'};
  if(offlineCamera){
    bodies[camera]=fs.readFileSync('static/asset-camera.js');
    types[camera]='text/javascript';
  }
  const config = {version:'test-one', resources:Object.fromEntries(Object.entries(bodies).map(([name,data])=>[name,{
    sha256:crypto.createHash('sha256').update(data).digest('hex'),size:data.length,type:types[name],
  }]))};
  const handlers = {}, stores = previousStores, deleted = [], calls = [], notifications = [], opened = [];
  const key = url => new URL(typeof url==='string'?url:url.url, origin).href;
  const caches = {
    async open(name) {
      if(!stores.has(name)) stores.set(name,new Map());
      const rows = stores.get(name);
      return {async put(url,response) { rows.set(key(url),response.clone()); },async match(url) { return rows.get(key(url))?.clone(); }};
    },
    async keys() { return [...stores.keys()]; },
    async match(url,{cacheName}) { return stores.get(cacheName)?.get(key(url))?.clone(); },
    async delete(name) { deleted.push(name); return stores.delete(name); },
  };
  let network = async url => new Response(bodies[assetPath(url)],{headers:{'Content-Type':types[assetPath(url)]}});
  vm.runInNewContext(fs.readFileSync('static/pwa/sw.js','utf8').replace('__PWA_CONFIG__',JSON.stringify(config)),{
    self:{location:{origin},addEventListener:(name,fn)=>handlers[name]=fn,
      registration:{showNotification:async (title, options)=>notifications.push({title,options})},
      clients:{claim:async()=>{},matchAll:async()=>[],openWindow:async url=>opened.push(url)}},
    caches,URL,Response,Uint8Array,crypto:crypto.webcrypto,
    fetch:async (input,options)=>{calls.push({input,options});return network(input,options);},
  });
  const dispatch = async (type,request,extra={}) => {
    let response;const pending=[];
    handlers[type]({request,waitUntil:p=>pending.push(p),respondWith:p=>{response=p;},...extra});
    await Promise.all(pending);
    return response;
  };
  const request = (path,options={})=>({url:new URL(path,origin).href,method:'GET',mode:'cors',destination:'',headers:new Headers(),...options});
  return {caches,stores,deleted,calls,config,request,dispatch,notifications,opened,setNetwork:fn=>network=fn,
    read:async (path,options)=>dispatch('fetch',request(path,options)),url:path=>path+'?v='+config.resources[path].sha256};
}
test('only exact revisioned public GETs enter the finite cache; credentials are omitted',async()=>{
 const f=fixture();await f.dispatch('install');
 assert.deepEqual(f.calls.map(call=>call.input),[bundleURL(offline),bundleURL(publicJS),bundleURL(icon)]);
 assert.ok(f.calls.every(c=>c.options.credentials==='omit'&&c.options.cache==='no-store'&&c.options.redirect==='error'));
 const before=f.calls.length;
 const response=await f.read(f.url(publicJS));assert.equal(response.status,200);
 assert.equal(f.calls.length,before);
 assert.equal(f.stores.get('xtyf-pwa-public-test-one').size,3);
 for(const [path,options] of [
  ['/',{}],['/login',{}],['/api/data',{}],['/api/account/preferences',{}],['/logout',{}],
  ['/invoices/api/preview/1',{}],['/api/task/1/attachments/1',{}],['/static/avatars/1.png',{}],
  ['/static/asset-camera.js',{}],[publicJS,{}],[publicJS+'?v=old',{}],[f.url(publicJS)+'&user=1',{}],
  [f.url(publicJS),{method:'POST'}],[f.url(publicJS),{headers:new Headers({Range:'bytes=0-4'})}],
  [f.url(publicJS),{headers:new Headers({Authorization:'Bearer synthetic'})}],
  ['https://other.example.invalid'+f.url(publicJS),{}],
  ['/api/data',{mode:'navigate',destination:'document'}],
  ['/association/api/push',{mode:'navigate',destination:'document'}],
  ['/invoices/api/export/download/1',{mode:'navigate',destination:'document'}],
 ]) assert.equal(await f.read(path,options),undefined,path);
 assert.equal(f.stores.get('xtyf-pwa-public-test-one').size,3);
});
test('dynamic navigation never caches HTML and offline navigation has no account data; APIs fail normally',async()=>{
 const f=fixture();await f.dispatch('install');
 f.setNetwork(async()=>new Response('PRIVATE ACCOUNT A',{headers:{'Content-Type':'text/html','Cache-Control':'no-store'}}));
 assert.equal(await (await f.read('/tasks',{mode:'navigate',destination:'document'})).text(),'PRIVATE ACCOUNT A');
 assert.equal(f.calls.at(-1).options.cache,'no-store');
 assert.equal(f.stores.get('xtyf-pwa-public-test-one').size,3);
 f.setNetwork(async()=>{throw new TypeError('offline');});
 const fallback=await f.read('/tasks?private=account-A',{mode:'navigate',destination:'document'});
 assert.match(await fallback.text(),/离线工作台/);
 assert.match(await (await f.read('/association/',{mode:'navigate',destination:'document'})).text(),/离线工作台/);
 assert.equal(await f.read('/api/data'),undefined);
 assert.equal(await f.read('/api/csrf'),undefined);
 assert.ok([...f.stores.get('xtyf-pwa-public-test-one').keys()].every(url=>!url.includes('private')));
});
test('offline camera uses verified cache and ordinary asset pages keep the current network script',async()=>{
 const f=fixture(true);await f.dispatch('install');
 const before=f.calls.length;
 f.setNetwork(async()=>{throw new TypeError('offline');});
 assert.match(await (await f.read(camera+'?offline=1',{destination:'script'})).text(),/Camera\/photo/);
 assert.equal(await f.read(camera,{destination:'script'}),undefined);
 assert.equal(await f.read(camera+'?offline=1',{destination:'document'}),undefined);
 assert.equal(await f.read(camera+'?offline=1&other=1',{destination:'script'}),undefined);
 assert.equal(f.calls.length,before);
});
test('wrong hash, MIME, cookies, privacy directives, errors and oversized responses prevent installation',async()=>{
 const cases=[{body:'untrusted'}, {headers:{'Content-Type':'text/html'}}, {headers:{'Set-Cookie':'synthetic=1'}},
  {headers:{'Cache-Control':'no-store'}},{headers:{'Cache-Control':'private'}},{headers:{'Vary':'Cookie'}},
  {headers:{'Vary':'Authorization'}},{headers:{'X-CSRF-Token':'synthetic'}},{headers:{'Vary':'*'}},
  {body:Buffer.alloc(1024*1024)},{headers:{'Content-Length':'9999999'}},{status:503}];
 for(const item of cases){
  const f=fixture();
  f.setNetwork(async url=>assetPath(url)===offline
   ?new Response(fs.readFileSync('static/pwa/offline.html'),{headers:{'Content-Type':'text/html'}})
   :new Response(item.body||fs.readFileSync('static/pwa.js'),{status:item.status||200,headers:{'Content-Type':'text/javascript',...item.headers}}));
  await assert.rejects(f.dispatch('install'), /Invalid public install resource: \/static\/pwa\.js/);
  assert.equal(f.stores.size,0,JSON.stringify(item.headers||item.status||'bytes'));
 }
});
test('compressed transport lengths do not reject correct decoded public bytes',async()=>{
 const f=fixture();
 f.setNetwork(async url=>{
  const name=assetPath(url);
  return new Response(fs.readFileSync('static/'+name.slice('/static/'.length)),{headers:{
   'Content-Type':name===publicJS?'application/javascript':f.config.resources[name].type,
   'Content-Encoding':'gzip','Content-Length':'1',
  }});
 });
 await f.dispatch('install');assert.equal(f.stores.get('xtyf-pwa-public-test-one').size,3);
});
test('public reads reuse verified local bytes and fall back to HTTP on a cache miss',async()=>{
 const f=fixture();await f.dispatch('install');await f.read(f.url(publicJS));
 f.setNetwork(async()=>{throw new TypeError('offline');});
 assert.match(await (await f.read(f.url(publicJS))).text(),/Installation uses/);
 assert.equal(await f.read(publicJS+'?v=another-deployment'),undefined);
 await f.caches.delete('xtyf-pwa-public-test-one');
 f.setNetwork(async()=>new Response('unavailable',{status:503}));
 assert.equal((await f.read(f.url(publicJS))).status,503);
 f.caches.match=async()=>{throw Error('storage unavailable');};
 f.setNetwork(async()=>new Response(fs.readFileSync('static/pwa.js'),{headers:{'Content-Type':'text/javascript'}}));
 assert.equal((await f.read(f.url(publicJS))).status,200);
});
test('install reuses validated existing bytes and downloads only missing or changed paths',async()=>{
 const previous=fixture();await previous.dispatch('install');
 const old=previous.stores.get('xtyf-pwa-public-test-one');
 const legacyKey=path=>new URL(path+'?v=legacy-version',origin).href;
 const offlineURL=new URL(previous.url(offline),origin).href;
 const iconURL=new URL(previous.url(icon),origin).href;
 const bad=new Response('old javascript',{headers:{'Content-Type':'text/javascript'}});
 const stores=new Map([
  ['xtyf-pwa-public-legacy-version',new Map([[legacyKey(offline),old.get(offlineURL)],
   [legacyKey(publicJS),bad],[iconURL,old.get(iconURL)]])],
  ['unrelated',old],
 ]);
 const current=fixture(false,stores);await current.dispatch('install');
 assert.deepEqual(current.calls.map(call=>call.input),[bundleURL(publicJS)]);
 assert.equal(current.stores.get('xtyf-pwa-public-test-one').size,3);
 await current.dispatch('activate');
 assert.deepEqual(await current.caches.keys(),['unrelated','xtyf-pwa-public-test-one']);
});
test('failed installation removes partial cache; activation removes only owned previous versions',async()=>{
 const f=fixture();f.setNetwork(async()=>new Response('bad offline shell',{headers:{'Content-Type':'text/html'}}));
 await assert.rejects(f.dispatch('install'),/Invalid public install resource/);
 assert.deepEqual(await f.caches.keys(),[]);
 await f.caches.open('xtyf-pwa-public-old');await f.caches.open('unrelated-storage');await f.caches.open('xtyf-pwa-public-test-one');
 await f.dispatch('activate');
 assert.deepEqual(await f.caches.keys(),['unrelated-storage','xtyf-pwa-public-test-one']);
});
test('an in-flight public read cannot recreate a named cache deleted during worker retirement',async()=>{
 const f=fixture();await f.dispatch('install');
 f.stores.get('xtyf-pwa-public-test-one').delete(new URL(f.url(publicJS),origin).href);
 let release,started;
 const began=new Promise(resolve=>started=resolve),hold=new Promise(resolve=>release=resolve);
 f.setNetwork(async()=>{started();await hold;return new Response(fs.readFileSync('static/pwa.js'),{headers:{'Content-Type':'text/javascript'}});});
 const pending=f.read(f.url(publicJS));await began;
 await f.caches.delete('xtyf-pwa-public-test-one');release();
 assert.equal((await pending).status,200);assert.deepEqual(await f.caches.keys(),[]);
});
test('a partial install quota failure removes every owned partial entry',async()=>{
 const f=fixture(),open=f.caches.open;
 f.caches.open=async name=>{
  const cache=await open(name),put=cache.put;let writes=0;
  cache.put=async(...args)=>{if(++writes===2)throw Error('quota');return put(...args);};return cache;
 };
 await assert.rejects(f.dispatch('install'),/quota/);assert.equal(f.stores.size,0);
});
test('guild notifications render fixed text and only open approved sites', async () => {
 const f = fixture();
 const payload = {kind:'review', body:'private task text', url:'https://other.example.invalid/'};
 await f.dispatch('push',undefined,{data:{json:()=>payload}});
 assert.equal(f.notifications.length,1);
 assert.match(f.notifications[0].title,/审核/);
 assert.equal(JSON.stringify(f.notifications).includes(payload.body),false);
 await f.dispatch('push',undefined,{data:{json:()=>({kind:'unknown'})}});
 assert.equal(f.notifications.length,1);
 let closed = false;
 await f.dispatch('notificationclick',undefined,{notification:{
  close(){closed=true;}, data:{kind:'review', url:payload.url},
 }});
 assert.equal(closed,true);
 await f.dispatch('notificationclick',undefined,{notification:{close(){},data:{kind:'quest'}}});
 assert.deepEqual(f.opened,[origin+'/association/profile.html',origin+'/association/?view=commissions']);
});

test('mirrored mail only exposes notification kinds and never verification messages', async () => {
 const f = fixture();
 for (const kind of ['assignment','personal_digest','team_digest','countdown','mail_test','reward_queue','reward_update']) {
  await f.dispatch('push',undefined,{data:{json:()=>({kind,body:'private email content'})}});
 }
 for (const kind of ['verify','password_recovery']) {
  await f.dispatch('push',undefined,{data:{json:()=>({kind,body:'123456'})}});
 }
 assert.equal(f.notifications.length,7);
 assert.equal(JSON.stringify(f.notifications).includes('private email content'),false);
 await f.dispatch('notificationclick',undefined,{notification:{close(){},data:{kind:'assignment'}}});
 await f.dispatch('notificationclick',undefined,{notification:{close(){},data:{kind:'reward_queue'}}});
 assert.deepEqual(f.opened,[origin+'/tasks',origin+'/guild']);
});
