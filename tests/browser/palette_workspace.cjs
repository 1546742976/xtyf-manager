'use strict';
const assert=require('node:assert/strict'),{spawn}=require('node:child_process'),fs=require('node:fs'),path=require('node:path');
const {chromium,webkit,devices}=require('playwright');
const root=path.resolve(__dirname,'../..'),out=path.join(root,'.venv','palette-workspace-check');fs.mkdirSync(out,{recursive:true});
const palettes=['silver','rm-light','mist','paw','space','rm-dark','graphite','xueli'];
const widths=[375,390,767,768,850,1280];
async function assertClarityNavigation(page, base) {
  const menu = page.locator('[data-ws-menu]');
  const drawer = page.locator('#workspace-sidebar');
  const current = drawer.locator('[aria-current="page"]');
  await page.setViewportSize({width:850,height:820});
  await page.goto(base+'/');
  await page.locator('#dashboard-stats [aria-label]').first().waitFor();
  const cards = page.locator('.ws-dashboard-stat');
  assert.deepEqual(await cards.evaluateAll(links => links.map(a => new URL(a.href).searchParams.get('focus'))),
    ['mine','ongoing','due7','overdue']);
  await cards.first().focus();
  await page.evaluate(() => renderWorkspaceDashboard());
  assert.ok(await cards.first().evaluate(el => document.activeElement === el), 'sync keeps the focused link');
  assert.equal(await drawer.isVisible(), false);
  await menu.press('Enter');
  assert.equal(await menu.getAttribute('aria-expanded'), 'true');
  assert.equal(await current.getAttribute('href'), '/');
  assert.equal(await page.locator('.workspace-main').evaluate(el => el.inert), true);
  assert.ok(await drawer.locator('.ws-menu-dismiss').evaluate(el => document.activeElement === el));
  await page.keyboard.press('Escape');
  await drawer.waitFor({state:'hidden'});
  assert.ok(await menu.evaluate(el => document.activeElement === el));
  await menu.click();
  await page.setViewportSize({width:851,height:820});
  await menu.waitFor({state:'hidden'});
  await page.waitForFunction(() => !document.querySelector('.workspace-main').inert);
  assert.ok(await current.isVisible());
  assert.equal(await menu.getAttribute('aria-expanded'), 'false');
  // Use the same role-filtered links with a keyboard at the desktop breakpoint.
  const team = drawer.locator('[aria-controls="ws-team"]');
  const finance = drawer.locator('[aria-controls="ws-finance"]');
  const profile = drawer.locator('[aria-controls="ws-profile"]');
  const members = drawer.locator('a[href="/members"]');
  assert.equal(await members.count(), 1);
  assert.equal(await members.isVisible(), false);
  assert.ok(await drawer.evaluate(el => el.clientHeight < 72 && el.scrollWidth <= el.clientWidth + 1));
  await team.press('Enter');
  await page.keyboard.press('Tab');
  assert.equal(await page.locator('#ws-team a[href="/manage"]').evaluate(el => el === document.activeElement), true);
  await page.keyboard.press('Escape');
  assert.ok(await team.evaluate(el => el === document.activeElement));
  assert.equal(await members.isVisible(), false);
  await team.click();
  await finance.click();
  assert.equal(await team.getAttribute('aria-expanded'), 'false');
  assert.ok(await drawer.locator('a[href="/invoices/"]').isVisible());
  await page.locator('.ws-overview-title h1').click();
  assert.equal(await finance.getAttribute('aria-expanded'), 'false');
  const help = page.locator('.ws-explanation summary');
  const heading = page.locator('.ws-recent h2');
  const firstTop = (await heading.boundingBox()).y;
  await help.press('Enter');
  await page.locator('.ws-explanation .task-tone-legend').waitFor();
  assert.equal((await heading.boundingBox()).y, firstTop);
  assert.ok((await help.boundingBox()).x > (await heading.boundingBox()).x);
  await help.press('Enter');
  await profile.press('Space');
  assert.ok(await drawer.locator('form[action="/logout"] button').isVisible());
  await page.setViewportSize({width:320,height:820});
  await menu.waitFor();
  assert.equal(await profile.getAttribute('aria-expanded'), 'false');
  for (const [url,table,action] of [
    ['/members','#member-table','[data-member-profile]'],
    ['/manage','#task-table','[data-edit-task]'],
  ]) {
    await menu.click();
    await drawer.locator('a[href="'+url+'"]').click();
    await page.waitForURL(base+url);
    await page.locator(table+' '+action).first().waitFor();
    assert.equal(await current.getAttribute('href'), url);
    const row = page.locator(table+' tbody tr').first();
    const headers = await page.locator(table+' th').allTextContents();
    assert.deepEqual(await row.locator('td[data-label]').evaluateAll(cells => cells.map(td => td.dataset.label)),
      headers.slice(0,-1), 'mobile labels keep all desktop fields');
    assert.ok(await row.evaluate(tr => tr.scrollWidth <= tr.clientWidth + 1));
    assert.ok(await row.locator(action).evaluate(button => {
      const r = button.getBoundingClientRect();
      return r.left >= 0 && r.right <= innerWidth && r.height >= 44;
    }), 'edit action fits the phone card');
    if (url === '/members') {
      await page.locator('a[href="#member-entry"]').click();
      await page.locator('#member-entry a[href="#members-roster"]').click();
      assert.ok(await page.locator('#members-roster').evaluate(el => el === document.activeElement));
    }
  }
  await menu.click();
  await drawer.locator('a[href="/invoices/"]').click();
  await page.waitForURL(base+'/invoices/');
  const trash = page.locator('#invoiceTrashOpen');
  await trash.waitFor({state:'visible'});
  await trash.click();
  await page.locator('#invoiceTrashModal[open]').waitFor();
  await page.locator('#invoiceTrashClose').click();
  for (const handler of ['scanDuplicates','organizeFiles','refreshPDF']) {
    const selector = 'button[onclick="'+handler+'()"]';
    assert.equal(await page.locator(selector).count(),1);
    await page.locator('.invoice-jobs-head '+selector).waitFor();
  }
  await page.setViewportSize({width:1280,height:900});
  await page.goto(base+'/assets');
  await page.locator('#asset-bulk-toggle').click();
  const organizer = page.locator('#asset-category-organizer');
  await organizer.waitFor();
  await team.click();
  assert.equal(await team.getAttribute('aria-expanded'), 'true');
  await page.keyboard.press('Escape');
  assert.equal(await team.getAttribute('aria-expanded'), 'false');
  assert.ok(await organizer.isVisible());
}

async function checkQuickLinks(page, base, text) {
  await page.goto(base+'/');
  await page.locator('#quick-links-edit:enabled').click();
  await page.locator('#quick-links-input').fill(`- [${text}](/tasks)`);
  await page.locator('#quick-links-toggle').click();
  await page.locator('#quick-links-preview a').filter({hasText:text}).waitFor();
  await page.locator('#quick-links-form [type=submit]').click();
  await page.locator('#quick-links-dialog').waitFor({state:'hidden'});
  await page.locator('#quick-links-content a').filter({hasText:text}).waitFor();
}

async function assertLayoutPreferences(page, base) {
  const choice = name => page.locator(`[data-layout-choice="${name}"]`);
  const active = name => page.locator(`html[data-workspace-layout="${name}"] [data-layout-choice="${name}"][aria-pressed=true]`);
  await checkQuickLinks(page, base, '经典链接');
  await page.goto(base+'/account');
  await active('classic').waitFor();
  const url = '**/api/account/preferences';
  await page.route(url, route => route.fulfill({status:503,json:{ok:false,error:'模拟保存失败'}}), {times:1});
  await choice('clarity').click();
  await page.locator('[data-layout-result].error').filter({hasText:'模拟保存失败'}).waitFor();
  assert.ok(await active('classic').isVisible());
  await choice('clarity').press('Enter');
  await active('clarity').waitFor();
  assert.equal(await page.locator('[data-palette-choice=silver]').innerText(), '晴空蓝');
  await page.reload();
  await active('clarity').waitFor();
  await page.goto(base+'/');
  await page.locator('#quick-links-content a').filter({hasText:'经典链接'}).waitFor();
  await checkQuickLinks(page, base, '晴空链接');
  await assertClarityNavigation(page, base);
  // Keep the initial profile read in flight until the layout has been saved.
  let releaseProfile;
  const profileGate = new Promise(resolve => { releaseProfile = resolve; });
  await page.route('**/api/account/profile', async route => {
    await profileGate;
    await route.continue();
  }, {times:1});
  const username = page.locator('#account-profile-form [name=username]');
  const submit = page.locator('#account-profile-form [type=submit]');
  try {
    await page.goto(base+'/account');
    await username.fill('unsaved-profile-draft');
    await choice('classic').click();
    await page.locator('[data-layout-result]').filter({hasText:'保留本页输入'}).waitFor();
    assert.ok(await submit.isDisabled(), 'profile is still loading');
  } finally {
    releaseProfile();
  }
  await page.locator('#account-profile-form [type=submit]:enabled').waitFor();
  assert.equal(await username.inputValue(), 'unsaved-profile-draft');
  assert.equal(await choice('classic').getAttribute('aria-pressed'), 'true');
  await page.goto(base+'/');
  await page.locator('#quick-links-content a').filter({hasText:'晴空链接'}).waitFor();
  assert.equal(await page.locator('html').getAttribute('data-workspace-layout'), 'classic');
  assert.equal(await page.locator('.ws-nav-trigger').count(), 0);
  assert.ok(await page.locator('#workspace-sidebar a[href="/members"]').isVisible());
}

// The vector fills its native viewBox; ensure rounded logo hosts cannot cut it off.
async function assertCompleteLogo(page, selector) {
 const logo=await page.locator(selector).evaluate(host=>{
  const img=host.querySelector('img.brand-logo');
  const style=getComputedStyle(img), outer=getComputedStyle(host);
  return {
   path:new URL(img.currentSrc||img.src).pathname,
   loaded:img.complete&&img.naturalWidth>0&&img.naturalHeight>0,
   clip:outer.overflow, fit:style.objectFit,
   padding:[style.paddingTop,style.paddingRight,style.paddingBottom,style.paddingLeft].map(parseFloat),
  };
 });
 assert.equal(logo.path,'/static/brand/xtyf-logo.svg');
 assert.equal(logo.loaded,true);
 assert.equal(logo.clip,'visible');
 assert.equal(logo.fit,'contain');
 assert.ok(logo.padding.every(value=>value>=3),JSON.stringify(logo));
}
// Exercise the shared sidebar badge on pages with different stylesheet stacks.
async function assertSidebarUnreadBadge(page, url) {
 const metrics=await page.locator('#collab-unread').evaluate(el=>{
  // Simulate a nonzero unread count without relying on persisted message fixtures.
  el.hidden=false;el.style.removeProperty('display');el.textContent='99+';
  const style=getComputedStyle(el),rect=el.getBoundingClientRect();
  return {display:style.display,background:style.backgroundColor,color:style.color,
   radius:parseFloat(style.borderRadius),fontSize:style.fontSize,
   width:rect.width,height:rect.height,padding:parseFloat(style.paddingLeft)};
 });
 // CSS blockifies inline-flex on flex items, so getComputedStyle reports flex.
 assert.equal(metrics.display,'flex',`${url} unread badge display`);
 assert.equal(metrics.background,'rgb(227, 76, 95)',`${url} unread badge background`);
 assert.equal(metrics.color,'rgb(255, 255, 255)',`${url} unread badge foreground`);
 assert.equal(metrics.fontSize,'11px',`${url} unread badge font size`);
 assert.ok(metrics.radius>=10 && metrics.height>=20 && metrics.height<=22 &&
  metrics.width>=metrics.height && metrics.padding>=6,`${url} unread badge shape: ${JSON.stringify(metrics)}`);
}
(async()=>{
 const server=spawn(process.env.REVIEW_PYTHON||'python',['-B',path.join(__dirname,'theme_server.py')],{cwd:root,env:{...process.env,INVOICE_CORRECTOR_MEMBER_ID:'1'},stdio:['ignore','pipe','pipe']});let browser,log='';const results=[];
 try{
  const base=await new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(Error(log)),30000);server.stderr.on('data',d=>log+=d);server.stdout.on('data',d=>{const m=String(d).match(/THEME_DEMO_URL=(\S+)/);if(m){clearTimeout(timer);resolve(m[1]);}});server.once('exit',code=>{clearTimeout(timer);reject(Error('server '+code+' '+log));});});
  browser=await chromium.launch({headless:true});const context=await browser.newContext({viewport:{width:1280,height:900},reducedMotion:'reduce',serviceWorkers:'block'});const page=await context.newPage(),errors=[];page.on('pageerror',e=>errors.push(e.message));
  await context.route('**/discussions/api/**',r=>r.fulfill({json:{ok:true,source:'api',items:[]}}));
  await page.goto(base+'/login');await assertCompleteLogo(page,'.login-mark');await page.locator('[name=username]').fill('admin');await page.locator('[name=password]').fill('theme-demo-password');await page.locator('#login-form button[type=submit]').click();await page.waitForURL(base+'/');
  const api=async(url,data,method='POST')=>page.evaluate(async({url,data,method})=>{const r=await fetch(url,{method,headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});return {status:r.status,...await r.json()};},{url,data,method});
  const today=new Date(new Date().toLocaleString('en-US',{timeZone:'Asia/Shanghai'}));today.setDate(today.getDate()+24);const target=[today.getFullYear(),String(today.getMonth()+1).padStart(2,'0'),String(today.getDate()).padStart(2,'0')].join('-');
  assert.equal((await api('/api/workspace/countdown',{title:'完整形态考核',target_date:target,version:1},'PUT')).ok,true);await page.reload();
  for(const url of ['/','/invoices/','/funds/']){
   await page.goto(base+url);
   await assertSidebarUnreadBadge(page,url);
  }

  await assertLayoutPreferences(page,base);
  results.push('classic and clarity, retained drafts, quick links, keyboard and responsive navigation');

  for(const [i,palette] of palettes.entries()){
   await page.setViewportSize({width:1280,height:900});
   await page.goto(base+'/account');
   await Promise.all([page.waitForResponse(r=>r.url().endsWith('/api/account/preferences')&&r.request().method()==='POST'),page.locator(`[data-palette-choice="${palette}"]`).press("Enter")]);
   await page.waitForFunction(p=>document.documentElement.dataset.palette===p&&document.querySelector('[data-theme-toggle]').disabled===false,palette);
   assert.equal(await page.locator(`[data-palette-choice="${palette}"]`).evaluate(el=>el===document.activeElement),true);
   if(palette==='rm-dark'){
    assert.equal(await page.locator('[data-palette-choice="rm-dark"]').getAttribute('data-palette-mode'),'dark');
    assert.match(await page.locator('[data-palette-choice="rm-dark"]').innerText(),/黑白极简/);
   }
   await page.goto(base+'/');
   await assertCompleteLogo(page,'.ws-brand-mark');
   assert.equal(await page.locator('[data-palette-choice]').count(),0,'workspace shortcuts do not expose palette choices');
   const contrast=await page.evaluate(()=>{
    const s=getComputedStyle(document.documentElement);const rgb=v=>{const e=document.createElement('span');e.style.color=v;document.body.append(e);const a=getComputedStyle(e).color.match(/[\d.]+/g).slice(0,3).map(Number);e.remove();return a;};
    const lum=c=>c.map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((s,v,i)=>s+v*[.2126,.7152,.0722][i],0);
    const ratio=(a,b)=>{a=lum(rgb(s.getPropertyValue(a)));b=lum(rgb(s.getPropertyValue(b)));return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);};
    return {text:ratio('--text','--card'),muted:ratio('--muted','--card'),button:ratio('--on-primary','--primary')};
   });
   for(const [kind,value]of Object.entries(contrast)) assert.ok(value>=4.5,`${palette} ${kind} contrast ${value}`);
   for(const width of widths){await page.setViewportSize({width,height:900});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`${palette} overflow ${width}`);if([375,1280].includes(width))await page.screenshot({path:path.join(out,`${palette}-${width}.png`),fullPage:true});}
   results.push({palette,widths,contrast});
   // Independent finance shell, task center and account all consume the same selected palette.
   for(const url of ['/invoices/','/tasks','/tasks?type=daily','/account']){
    await page.goto(base+url);assert.equal(await page.locator('html').getAttribute('data-palette'),palette);
    await page.setViewportSize({width:375,height:812});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`${palette} ${url} overflow`);
   }
   await page.goto(base+'/');
  }
  await page.setViewportSize({width:1280,height:900});
  const topToggle=page.locator('.ws-top-theme-toggle[data-theme-toggle]'),sideToggle=page.locator('#workspace-sidebar [data-theme-toggle]'),notice=page.locator('[data-theme-notice]');
  const originalPalette=await page.locator('html').getAttribute('data-palette'),lightPalette=await page.locator('html').getAttribute('data-light-theme');
  assert.equal(await topToggle.getAttribute('aria-label'),await sideToggle.getAttribute('aria-label'));
  await topToggle.click();await page.waitForFunction(p=>document.documentElement.dataset.palette===p&&[...document.querySelectorAll('[data-theme-toggle]')].every(el=>!el.disabled),lightPalette);
  await notice.waitFor({state:'visible'});assert.equal(await page.locator('[data-theme-notice-text]').getAttribute('role'),'status');assert.equal(await page.locator('[data-theme-notice-text]').textContent(),'更多主题颜色请切换至账户设置页面更改');
  assert.equal(await topToggle.getAttribute('aria-label'),await sideToggle.getAttribute('aria-label'));
  await page.locator('[data-theme-notice-close]').click();await notice.waitFor({state:'hidden'});assert.equal(await topToggle.evaluate(el=>el===document.activeElement),true);
  await sideToggle.click();await page.waitForFunction(p=>document.documentElement.dataset.palette===p&&[...document.querySelectorAll('[data-theme-toggle]')].every(el=>!el.disabled),originalPalette);
  await notice.waitFor({state:'visible'});assert.equal(await page.locator('[data-theme-notice-text]').textContent(),'更多主题颜色请切换至账户设置页面更改');assert.equal(await topToggle.getAttribute('aria-label'),await sideToggle.getAttribute('aria-label'));
  await page.mouse.move(640,450);await notice.waitFor({state:'hidden',timeout:7000});
  await page.goto(base+'/account');
  await page.route('**/api/account/preferences',r=>r.fulfill({status:503,json:{ok:false,error:'模拟保存失败'}}));await page.locator('[data-palette-choice=silver]').click();await page.locator('#theme-result').filter({hasText:'已恢复原主题'}).waitFor();assert.equal(await page.locator('html').getAttribute('data-palette'),'xueli');await page.unroute('**/api/account/preferences');await page.locator('#theme-retry').click();await page.waitForFunction(()=>document.documentElement.dataset.palette==='silver'&&!document.querySelector('[data-theme-toggle]').disabled);
  await page.emulateMedia({colorScheme:'dark'});await page.locator('[data-theme-mode-choice][value=system]').check();await page.waitForFunction(()=>document.documentElement.dataset.palette==='xueli'&&!document.querySelector('[data-theme-toggle]').disabled);await page.reload();assert.equal(await page.locator('html').getAttribute('data-palette'),'xueli');await page.emulateMedia({colorScheme:'light'});await page.waitForFunction(()=>document.documentElement.dataset.palette==='silver');
  await page.setViewportSize({width:390,height:844});await page.evaluate(()=>{document.documentElement.style.fontSize='20px';});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  assert.deepEqual(errors,[]);await browser.close();browser=null;
  const webkitPath=process.env.REVIEW_WEBKIT_PATH;let webkitAvailable=fs.existsSync(webkitPath||webkit.executablePath());
  if(webkitAvailable){
    browser=await webkit.launch({headless:true,...(webkitPath?{executablePath:webkitPath}:{})});
    const p=await browser.newPage({...devices['iPhone 13']});
    await p.goto(base+'/login');
    await p.locator('[name=username]').fill('admin');
    await p.locator('[name=password]').fill('theme-demo-password');
    const [response]=await Promise.all([
      p.waitForResponse(r=>r.url()===base+'/login' && r.request().method()==='POST'),
      p.locator('#login-form button[type=submit]').tap(),
    ]);
    assert.equal(response.status(),200,'iPhone web login');
    await p.waitForURL(base+'/',{waitUntil:'domcontentloaded'});
    await p.goto(base+'/account');
    await p.locator('[data-palette-choice=xueli]').tap();
    await p.waitForFunction(()=>document.documentElement.dataset.palette==='xueli'&&!document.querySelector('[data-theme-toggle]').disabled);
    await p.goto(base+'/');
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await p.screenshot({path:path.join(out,'webkit-iphone13-xueli.png'),fullPage:true});
    await p.goto(base+'/account');
    await p.locator('[data-layout-choice=clarity]').tap();
    await p.locator('html[data-workspace-layout=clarity][data-palette=xueli]').waitFor();
    await p.locator('[data-ws-menu]').tap();
    await p.locator('#workspace-sidebar a[href="/tasks"]').tap();
    await p.waitForURL(base+'/tasks');
    assert.equal(await p.locator('html').getAttribute('data-workspace-layout'),'clarity');
    assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await p.goto(base+'/account');
    await p.locator('[data-layout-choice=classic]').tap();
    await p.locator('html[data-workspace-layout=classic][data-palette=xueli]').waitFor();
    results.push({engine:'WebKit',device:'iPhone 13 emulation',passed:true});
  }
  fs.writeFileSync(path.join(out,'result.json'),JSON.stringify({ok:true,results,webkitAvailable,realDevices:false},null,2));console.log('PALETTES_OK '+JSON.stringify({palettes:8,widths:6,results,realDevices:false}));
 }catch(e){console.error(e);console.error(log.slice(-2000));process.exitCode=1;}finally{if(browser)await browser.close();server.kill();}
})();
