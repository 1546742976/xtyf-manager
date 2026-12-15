'use strict';
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const fs = require('node:fs/promises');
const path = require('node:path');
const playwright = require('playwright');

async function post(page, url, data, method = 'POST') {
  const result = await page.evaluate(async ({url, data, method}) => {
    const token = (await (await fetch('/api/csrf')).json()).token;
    const response = await fetch(url, {
      method, headers:{'Content-Type':'application/json','X-CSRF-Token':token},
      body:JSON.stringify(data)
    });
    return {status:response.status, body:await response.json()};
  }, {url, data, method});
  assert.equal(result.status, 200, JSON.stringify(result.body));
  return result.body;
}

async function checkPager(page) {
  // Simulate 51 items becoming 50 while the operator is viewing page 2.
  let total = 51;
  await page.route('**/invoices/api/trash?*', route => {
    const current = Number(new URL(route.request().url()).searchParams.get('page'));
    const data = Array.from({length:Math.min(25,total-(current-1)*25)}, (_,i)=>({
      trash_id:'synthetic-'+current+'-'+i, filename:'已移除的发票.pdf', amount:'2.00', reason:'测试翻页'
    }));
    return route.fulfill({json:{success:true,total,per_page:25,page:current,data}});
  });
  await page.route('**/invoices/api/invoice/restore', route => {
    total--;
    return route.fulfill({json:{success:true,id:'synthetic.pdf'}});
  });
  await page.locator('#invoiceTrashOpen').click();
  await page.locator('#invoiceTrashNext').click();
  await page.locator('#invoiceTrashPage').getByText('2 / 3').waitFor();
  const first = page.locator('.invoice-trash-item').first();
  await first.getByRole('button',{name:'恢复',exact:true}).click();
  await first.getByRole('button',{name:'确认恢复'}).click();
  await page.locator('#invoiceTrashPage').getByText('2 / 2').waitFor();
  await page.locator('#invoiceTrashClose:not([aria-busy])').waitFor();
  assert.ok(await page.locator('#invoiceTrashNext').isDisabled());
  assert.ok(await page.locator('#invoiceTrashPrev').isEnabled());
  await page.keyboard.press('Escape');
  await page.unroute('**/invoices/api/trash?*');
  await page.unroute('**/invoices/api/invoice/restore');
}

async function checkLegacyOwner(page, base, root, owner) {
  const folder = path.join(root, 'invoices', '历史归档');
  const filename = '合成旧票-23.17元-器件.pdf';
  await fs.mkdir(folder, {recursive:true});
  await fs.writeFile(path.join(folder, filename), '%PDF-1.4\n% legacy test only\n%%EOF');
  await post(page, '/invoices/api/refresh', {});
  await page.goto(base+'/invoices/');
  const row = page.locator('#invoiceTableBody tr').filter({hasText:'23.17'});
  await row.locator('button[data-invoice-detail]').click();
  const detail = page.locator('#detailModal[open]');
  assert.equal(await detail.locator('#detMonth').inputValue(), '历史归档');
  await detail.locator('#detSubmitter').selectOption(String(owner.id));
  const saved = page.waitForResponse(response => response.url().endsWith('/invoices/api/invoice/update'));
  await detail.locator('.btn-save').click();
  const response = await saved;
  assert.equal(response.status(), 200, await response.text());
  assert.deepEqual(Object.keys(response.request().postDataJSON()).sort(), ['id','revision','submitter_id']);
  const bill = await response.json();
  assert.equal(bill.id, '历史归档/'+filename);
  assert.equal(bill.moved, false);
  await row.getByText('合成财务',{exact:true}).waitFor();
  await row.locator('button[data-invoice-detail]').click();
  await detail.locator('#detMonth').fill('2026.11');
  await detail.locator('#detDate').fill('2026-11-28');
  await detail.locator('#detNotes').fill('重新归档');
  await detail.locator('#detTags').fill('标签一, 标签二');
  const edited = page.waitForResponse(res => res.url().endsWith('/invoices/api/invoice/update'));
  await detail.locator('.btn-save').click();
  const editResponse = await edited;
  assert.equal(editResponse.status(), 200, await editResponse.text());
  const {id,revision,...changes} = editResponse.request().postDataJSON();
  assert.equal(id,bill.id);
  assert.ok(revision);
  assert.deepEqual(changes,{month:'2026.11',date:'2026-11-28',notes:'重新归档',tags:['标签一','标签二']});
  assert.equal((await editResponse.json()).id,'2026.11/未报销/'+filename);
  await detail.waitFor({state:'hidden'});
  await row.getByText('2026.11',{exact:true}).waitFor();
}

async function exercise(browser, base, engine, root) {
  const page = await browser.newPage({viewport:{width:1280,height:860}, serviceWorkers:'block'});
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(base+'/login');
  const password = 'browser-test-initial';
  assert.equal((await post(page,'/login',{username:'admin',password})).ok,true);
  assert.equal((await post(page,'/api/password',{old:password,new:'Invoice-browser-updated'})).ok,true);
  const other = await post(page,'/api/member',{username:'invoice-other',name:'合成财务',role:'admin',password});
  assert.ok(other.id);
  await page.goto(base+'/invoices/');
  assert.equal(await page.locator('#invoiceTrashOpen').count(), 1, 'designated finance has a recycle bin');
  const key = await page.evaluate(async () => {
    const body = new FormData();
    body.append('file',new Blob(['%PDF-1.4\n% synthetic corrections\n%%EOF'],{type:'application/pdf'}),'测试票.pdf');
    const upload = await (await fetch('/invoices/api/upload',{method:'POST',body})).json();
    return upload.tmp_path;
  });
  assert.ok(key);
  const invoice = await post(page,'/invoices/api/upload/confirm',{
    tmp_path:key, amount:'32.50', invoice_number:'202612150001', month:'2026.12',
    date:'2026-12-15', status:'已报销', submitter_id:1
  });
  assert.ok(invoice.success);
  const application = await post(page,'/funds/api/records',{
    request_id:'invoice-lock-browser-'+engine, record_type:'出', self_funded:true, amount:'32.50',
    source_dest:'合成支出', record_date:'2026-12-15', invoice_ids:[invoice.rel_path]
  });
  await page.reload();
  const row = page.locator('#invoiceTableBody tr').filter({hasText:'32.50'});
  await row.locator('button[data-invoice-detail]').click();
  const detail = page.locator('#detailModal[open]');
  const correction = page.locator('#invoiceCorrectionModal[open]');
  await detail.locator('#detAllocation').filter({hasText:'已关联个人报销'}).waitFor();
  for (const id of ['detCorrectAmount','detTrash','detOwnerSearch','detSubmitter','detClearMeta']) {
    assert.ok(await detail.locator('#'+id).isDisabled(),id);
  }
  await page.keyboard.press('Escape');
  await post(page,'/funds/api/records/'+application.id+'/application-invoices',
    {version:1,invoice_ids:[]},'PUT');
  await row.locator('button[data-invoice-detail]').click();
  await detail.getByRole('button',{name:'修正金额'}).click();
  await correction.locator('#correctedAmount').fill('0.004');
  await correction.locator('button[type=submit]').click();
  await correction.getByRole('alert').filter({hasText:'大于'}).waitFor();
  await correction.locator('#correctedAmount').fill('520.125');
  await correction.getByText(/520\.13.*限额/).waitFor();
  await page.route('**/invoices/api/invoice/correct-amount', route => route.fulfill({
    status:503, json:{success:false,error:'模拟文件忙'}
  }), {times:1});
  await correction.locator('button[type=submit]').click();
  await correction.getByRole('alert').filter({hasText:'模拟文件忙'}).waitFor();
  assert.equal(await correction.locator('#correctedAmount').inputValue(),'520.125');
  await correction.locator('button[type=submit]').click();
  const updated = page.locator('#invoiceTableBody tr').filter({hasText:'520.13'});
  await updated.getByText('人工修正').waitFor();
  await page.locator('#statsGrid').getByText('¥520.13',{exact:true}).waitFor();
  await updated.locator('button[data-invoice-detail]').click();
  assert.equal(await detail.locator('#detStatus').inputValue(),'已报销');
  await detail.locator('#detHistory summary').click();
  await detail.locator('#detHistory').filter({hasText:/32\.50.*520\.13/}).waitFor();
  const search = detail.locator('#detOwnerSearch');
  await search.fill('找不到的编号');
  await detail.getByText(/未找到匹配成员/).waitFor();
  assert.equal(await detail.locator('#detSubmitter option').count(),2);
  await search.fill('invoice-other');
  assert.equal(await detail.locator('#detSubmitter').inputValue(),'1','search cannot silently switch owner');
  await detail.locator('#detSubmitter').selectOption(String(other.id));
  const ownerSave = page.waitForRequest(req => req.url().endsWith('/invoices/api/invoice/update'));
  await detail.locator('.btn-save').click();
  assert.deepEqual(Object.keys((await ownerSave).postDataJSON()).sort(), ['id','revision','submitter_id']);
  await updated.getByText('合成财务',{exact:true}).waitFor();
  await updated.locator('[data-invoice-select]').check();
  await page.locator('#batchOwnerSearch').fill('#1');
  await page.locator('#batchSubmitter').selectOption('1');
  await page.locator('#batchBar').getByRole('button',{name:'执行'}).click();
  await updated.getByText('管理员',{exact:true}).waitFor();

  await page.locator('#filterMonth').selectOption('2026.12');
  await page.setViewportSize({width:320,height:640});
  await updated.locator('button[data-invoice-detail]').click();
  await detail.waitFor();
  for (const edge of ['start','end']) {
    assert.ok(await detail.evaluate((dialog,edge)=>{
      const fields = dialog.querySelector('.detail-grid');
      fields.scrollTop = edge === 'start' ? 0 : fields.scrollHeight;
      const header = dialog.querySelector('.modal-header').getBoundingClientRect();
      const footer = dialog.querySelector('.detail-actions').getBoundingClientRect();
      return header.top >= 0 && footer.bottom <= innerHeight && fields.clientHeight > 100
        && fields.scrollWidth <= fields.clientWidth+1;
    },edge),'mobile header and actions remain reachable at '+edge);
  }
  await detail.locator('#detNotes').fill('待保存');
  await detail.locator('#detTrash').click();
  await detail.getByRole('alert').filter({hasText:'先保存'}).waitFor();
  assert.equal(await detail.locator('#detNotes').inputValue(),'待保存');
  await detail.locator('#detNotes').fill('');
  await detail.locator('#detTrash').click();
  await page.keyboard.press('Escape');
  await correction.waitFor({state:'hidden'});
  assert.ok(await detail.isVisible());
  await detail.locator('#detTrash').click();
  await correction.locator('#trashReason').fill('   ');
  await correction.locator('button[type=submit]').click();
  await correction.getByRole('alert').filter({hasText:'原因'}).waitFor();
  const reason = '发票有误 <img src=x onerror=alert(1)>';
  await correction.locator('#trashReason').fill(reason);
  for (const dialog of [detail,correction]) {
    assert.ok(await dialog.locator('.modal-content').evaluate(el=>el.scrollWidth <= el.clientWidth+1));
  }
  await correction.locator('button[type=submit]').click();
  await updated.waitFor({state:'detached'});
  await page.waitForFunction(()=>window.App.stats?.total_count===0);
  assert.equal(await page.locator('#filterMonth').inputValue(),'2026.12');
  await page.reload();
  await page.locator('#invoiceTrashOpen').click();
  const bin = page.locator('#invoiceTrashModal[open]');
  await bin.getByText(reason,{exact:true}).waitFor();
  assert.equal(await bin.locator('img').count(),0);
  assert.ok(await bin.locator('.modal-content').evaluate(el=>el.scrollWidth <= el.clientWidth+1));
  await bin.getByRole('button',{name:'恢复',exact:true}).click();
  await bin.getByRole('button',{name:'确认恢复'}).click();
  await bin.getByText('回收站为空',{exact:true}).waitFor();
  await page.keyboard.press('Escape');
  await updated.locator('button[data-invoice-detail]').click();
  await detail.waitFor();
  assert.equal(await detail.locator('#detHistory li').count(),5);
  await detail.locator('#detHistory summary').click();
  await page.waitForFunction(()=>{
    const panel=document.querySelector('#detailModal .detail-grid').getBoundingClientRect();
    const history=document.querySelector('#detHistory').getBoundingClientRect();
    return history.top>=panel.top-1 && history.top<panel.bottom-45;
  });
  await detail.locator('.btn-cancel').click();
  await checkPager(page);
  await checkLegacyOwner(page, base, root, other);
  await page.goto(base+'/invoices/?scope=mine');
  await updated.waitFor();
  await page.waitForFunction(()=>window.App.stats?.total_count===1);
  assert.equal(await page.locator('#invoiceTrashOpen').isVisible(),false);

  await page.context().clearCookies();
  await page.goto(base+'/login');
  assert.equal((await post(page,'/login',{username:'invoice-other',password})).ok,true);
  assert.equal((await post(page,'/api/password',{old:password,new:'Invoice-another-updated'})).ok,true);
  await page.goto(base+'/invoices/');
  assert.equal(await page.locator('#invoiceTrashOpen,#detCorrectAmount,#detTrash').count(),0);
  await updated.locator('button[data-invoice-detail]').click();
  await detail.waitFor();
  assert.ok(await detail.locator('#detOwnerSearch').isEnabled());
  assert.deepEqual(errors,[]);
  console.log(engine+': amount and rounding, owner search and batch, mobile recycle and restore, permissions PASS');
}

async function check(engine) {
  const server = spawn(process.env.REVIEW_PYTHON || 'python',['-B','tests/browser/server.py'],{
    cwd:path.resolve(__dirname,'../..'),env:{...process.env,PYTHONUTF8:'1',INVOICE_CORRECTOR_MEMBER_ID:'1'},
    stdio:['ignore','pipe','pipe']
  });
  let output='', log='', browser;
  server.stderr.on('data', data=>log+=data);
  try {
    const [,base,root] = await new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>reject(Error('server startup timeout')),30000);
      server.stdout.on('data', chunk=>{
        output+=chunk;
        const match=output.match(/BROWSER_URL=(\S+)\r?\nBROWSER_ROOT=([^\r\n]+)\r?\n/);
        if(match){clearTimeout(timer);resolve(match);}
      });
      server.once('exit',code=>{clearTimeout(timer);reject(Error('server exit '+code));});
    });
    browser = await playwright[engine].launch({headless:true});
    await exercise(browser,base,engine,root);
  } catch(error) {
    console.error(engine,log.slice(-2500));
    throw error;
  } finally {
    if(browser)await browser.close();
    server.kill();
  }
}
(async()=>{for (const engine of ['chromium','webkit']) await check(engine);})()
  .catch(error=>{console.error(error);process.exitCode=1;});
