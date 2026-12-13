'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const {spawn, execFileSync} = require('node:child_process');
let playwright;
try { playwright = require('playwright'); }
catch {
  playwright = require(execFileSync(process.env.PLAYWRIGHT_PYTHON || 'python', ['-c',
    'import pathlib,playwright; print(pathlib.Path(playwright.__file__).parent/"driver/package")'], {encoding:'utf8'}).trim());
}

const root = path.resolve(__dirname, '../..');

async function upload(page, amount, suffix) {
  const name = '票据-'+suffix+'.pdf';
  await page.locator('#fileInput').setInputFiles({
    name, mimeType:'application/pdf', buffer:Buffer.from('%PDF-1.4\n% '+suffix+'\n%%EOF')
  });
  const confirmation = page.locator('#batchUploadModal');
  await confirmation.waitFor();
  await confirmation.getByLabel('第 1 张发票金额').fill(amount);
  const owner = confirmation.getByLabel('统一提交人');
  if (await owner.isVisible()) await owner.selectOption('1');
  if (Number(amount) > 500) await confirmation.getByText('超出个人报销限额，可继续归档').waitFor();
  await confirmation.getByRole('button', {name:'全部确认入库'}).click();
  await confirmation.waitFor({state:'hidden'});
}

async function addExpense(page, amount) {
  await page.locator('#aAmt').fill(amount);
  await page.locator('#aSD').fill('选票浏览器回归 '+amount);
  const [result] = await Promise.all([
    page.waitForResponse(response => response.url().endsWith('/funds/api/records') && response.request().method() === 'POST'),
    page.locator('#addF button[type=submit]').click(),
  ]);
  const body = await result.json();
  assert.equal(body.code, 0, JSON.stringify(body));
  await page.locator('[data-bs-target="#t-records"]').click();
  return page.locator('#tbody tr').filter({hasText:'选票浏览器回归 '+amount});
}

(async () => {
  const server = spawn(process.env.REVIEW_PYTHON || 'python', ['-B', path.join(__dirname,'server.py')], {
    cwd:root, env:{...process.env,PYTHONUTF8:'1',FUNDS_PERSONAL_REVIEWER_ID:'1'}, stdio:['ignore','pipe','pipe'],
  });
  let browser, output = '', log = '';
  server.stderr.on('data', data => log += data);
  try {
    const base = await new Promise((resolve, reject) => {
      const timeout = setTimeout(() => reject(Error('fixture startup timeout')), 30000);
      server.stdout.on('data', data => {
        output += data;
        const match = output.match(/BROWSER_URL=(\S+)/);
        if (match) { clearTimeout(timeout); resolve(match[1]); }
      });
      server.once('exit', code => { clearTimeout(timeout); reject(Error('fixture exit '+code)); });
    });
    browser = await playwright.chromium.launch({headless:true, executablePath:process.env.REVIEW_CHROMIUM_PATH});
    const page = await browser.newPage({serviceWorkers:'block', viewport:{width:390,height:844}});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(base+'/login');
    await page.locator('[name=username]').fill('admin');
    await page.locator('[name=password]').fill('browser-test-initial');
    await page.locator('#login-form [type=submit]').click();
    await page.waitForURL('**/account');
    await page.locator('#account-password-form [name=old]').fill('browser-test-initial');
    await page.locator('#account-password-form [name=new]').fill('invoice-browser-regression-password');
    await page.locator('#account-password-form [name=confirm]').fill('invoice-browser-regression-password');
    await page.locator('#account-password-form [type=submit]').click();
    await page.waitForURL(base+'/');
    await page.goto(base+'/invoices/');
    await page.getByText('开票信息', {exact:true}).click();
    await page.getByText('南京航空航天大学', {exact:true}).waitFor();
    await page.evaluate(() => Object.defineProperty(navigator, 'clipboard', {
      configurable:true, value:{writeText:async text => { window.copiedInvoiceInfo = text; }}
    }));
    await page.getByRole('button', {name:'复制开票信息'}).click();
    await page.getByText('已复制开票信息').waitFor();
    assert.match(await page.evaluate(() => window.copiedInvoiceInfo), /请将发票备注留空/);
    await page.evaluate(() => {
      navigator.clipboard.writeText = async () => { throw Error('clipboard unavailable'); };
      document.execCommand = () => false;
    });
    await page.getByRole('button', {name:'复制开票信息'}).click();
    await page.getByText('已选中开票信息，请手动复制').waitFor();
    await page.evaluate(() => document.addEventListener('copy', event => {
      event.preventDefault();
      window.manualInvoiceInfo = event.clipboardData.getData('text/plain');
    }, {once:true}));
    await page.keyboard.press('Control+c');
    assert.ok(await page.evaluate(() => window.manualInvoiceInfo === window.copiedInvoiceInfo));

    await upload(page, '350', 'one');
    await page.getByRole('button', {name:'用这些发票申请报销'}).click();
    await page.waitForURL('**/funds/');
    await page.locator('#new-application-summary').filter({hasText:'已选 1 张'}).waitFor();
    const complete = await addExpense(page, '350');
    page.once('dialog', dialog => dialog.accept());
    await complete.getByRole('button', {name:'审核',exact:true}).click();
    await complete.getByText('待付款').waitFor();
    await complete.getByRole('button', {name:'登记报销'}).click();
    await page.getByRole('button', {name:'确认已付款'}).click();
    await complete.getByText('已个人报销').waitFor();

    await page.goto(base+'/invoices/');
    await page.getByRole('button', {name:'我的发票',exact:true}).click();
    await page.locator('tbody').getByText('已个人报销').waitFor();
    await upload(page, '680', 'over');
    await page.locator('tbody').getByText('超出个人报销限额', {exact:true}).waitFor();
    assert.equal(await page.locator('#invoice-upload-next').isVisible(), false);

    await upload(page, '500', 'partial');
    await page.getByRole('button', {name:'用这些发票申请报销'}).click();
    await page.locator('#new-application-summary').filter({hasText:'已选 1 张'}).waitFor();
    const partial = await addExpense(page, '700');
    await partial.getByText('还差 ¥200.00').waitFor();
    assert.equal(await partial.getByRole('button', {name:'审核',exact:true}).count(), 0);
    await page.locator('[data-bs-target="#t-add"]').click();
    await page.locator('#aT').selectOption('出');
    await page.locator('#aSelfFunded').check();
    const other = await addExpense(page, '250');
    await other.getByText('还差 ¥250.00').waitFor();
    await page.goto(base+'/invoices/');
    await upload(page, '200', 'remaining');
    await page.getByRole('button', {name:'补到已有申请'}).click();
    await page.locator('#application-transfer-notice').waitFor();
    const stored = (name, id) => page.evaluate(([name, id]) => {
      const scope = [name, location.origin, window.XTYF_USER.memberId];
      if (id) scope.push(id);
      return JSON.parse(sessionStorage.getItem(JSON.stringify(scope)));
    }, [name, id]);
    const transfer = await stored('xtyf:invoice-transfer');
    assert.equal(transfer.ids.length, 1);
    assert.match(transfer.ids[0], /^[0-9a-f]{64}$/);
    const partialId = await partial.locator('[data-application-invoices]').getAttribute('data-application-invoices');
    const draft = () => stored('xtyf:invoice-draft', partialId);
    await complete.getByRole('button', {name:'查看申请发票'}).click();
    await page.locator('#application-invoice-summary').filter({hasText:'已选 1 张'}).waitFor();
    await page.locator('#application-invoice-close').click();
    assert.deepEqual(await stored('xtyf:invoice-transfer'), transfer);
    const partialPath = '**/records/'+partialId+'/application-invoices';
    await page.route(partialPath, route => route.fulfill({json:{
      code:0, version:2, amount_cents:'70000', editable:false, data:[],
    }}), {times:1});
    await partial.getByRole('button', {name:'补票或换票'}).click();
    await page.locator('#application-transfer-notice').filter({hasText:'请选择另一笔'}).waitFor();
    assert.deepEqual(await stored('xtyf:invoice-transfer'), {...transfer, recordId:null});
    assert.equal(await draft(), null);
    await page.locator('#application-invoice-close').click();
    let releaseRead;
    const heldRead = new Promise(resolve => { releaseRead = resolve; });
    await page.route(partialPath, async route => {
      await heldRead;
      await route.continue();
    }, {times:1});
    const initialRead = page.waitForResponse(partialPath);
    try {
      await Promise.all([
        page.waitForRequest(partialPath),
        partial.getByRole('button', {name:'补票或换票'}).click(),
      ]);
      await page.locator('#application-invoice-close').click();
      await other.getByRole('button', {name:'补票或换票'}).click();
      await page.locator('#application-invoice-summary').filter({hasText:'已选'}).waitFor();
      assert.equal(await page.locator('#application-invoice-choices input:checked').count(), 0);
      assert.deepEqual(await stored('xtyf:invoice-transfer'), {...transfer, recordId:partialId});
      assert.equal(await draft(), null);
    } finally { releaseRead(); await initialRead; }
    await page.waitForFunction(id => sessionStorage.getItem(JSON.stringify([
      'xtyf:invoice-draft', location.origin, window.XTYF_USER.memberId, id,
    ])) !== null, partialId);
    assert.equal(await stored('xtyf:invoice-transfer'), null);
    assert.deepEqual(await draft(), {added:transfer.ids,removed:[]});
    await page.locator('#application-invoice-close').click();
    await page.route(partialPath, route => route.fulfill({status:503, json:{code:1,msg:'模拟读取失败'}}), {times:1});
    await partial.getByRole('button', {name:'补票或换票'}).click();
    await page.locator('#application-invoice-error').filter({hasText:'模拟读取失败'}).waitFor();
    assert.deepEqual(await draft(), {added:transfer.ids,removed:[]});
    await page.locator('#application-invoice-close').click();
    await page.reload();
    await partial.getByRole('button', {name:'补票或换票'}).click();
    await page.locator('#application-invoice-summary').filter({hasText:'已选 2 张'}).waitFor();
    await page.locator('#application-invoice-close').click();
    await page.reload();
    await partial.getByText('还差 ¥200.00').waitFor();
    assert.equal(await page.locator('#fundsPendingBadge .nav-badge').textContent(), '0');
    assert.equal(await partial.getByRole('button', {name:'审核',exact:true}).count(), 0);
    await partial.getByRole('button', {name:'补票或换票'}).click();
    await page.locator('#application-invoice-summary').filter({hasText:'已选 2 张'}).waitFor();
    await page.route('**/application-invoices', route => route.request().method()==='PUT'
      ? route.fulfill({status:409, contentType:'application/json',body:JSON.stringify({code:1,msg:'请重新核对'})})
      : route.continue());
    await page.locator('#application-invoice-save').click();
    await page.locator('#application-invoice-error').filter({hasText:'请重新核对'}).waitFor();
    assert.deepEqual(await draft(), {added:transfer.ids,removed:[]});
    assert.equal(await page.locator('#application-invoice-choices input:disabled').count(), 0);
    await page.unroute('**/application-invoices');
    await page.locator('#application-invoice-close').click();
    await page.route('**/application-invoices', async route => {
      const response = await route.fetch();
      const body = await response.json();
      body.data = body.data.filter(invoice => invoice.selected);
      await route.fulfill({response,json:body});
    });
    await partial.getByRole('button', {name:'补票或换票'}).click();
    await page.locator('#application-invoice-error').filter({hasText:'被占用'}).waitFor();
    assert.equal(await draft(), null);
    await page.locator('#application-invoice-close').click();
    await page.unroute('**/application-invoices');
    await partial.getByRole('button', {name:'补票或换票'}).click();
    await page.locator('#application-invoice-summary').filter({hasText:'已选 1 张'}).waitFor();
    await page.locator('#application-invoice-choices input:not(:checked)').check();
    await page.locator('#application-invoice-discard').click();
    assert.equal(await draft(), null);
    // Old drafts may contain a path which could now identify a different invoice.
    const legacyPath = await page.evaluate(async id => {
      const server = location.origin, member = window.XTYF_USER.memberId;
      const choices = await (await fetch('/funds/api/records/'+id+'/application-invoices')).json();
      const old = choices.data.find(item => !item.selected).id;
      sessionStorage.setItem('xtyf:invoice-transfer', JSON.stringify({mode:'existing', member, server, ids:[old]}));
      for (const account of [member, member+1]) {
        sessionStorage.setItem(JSON.stringify(['xtyf:invoice-draft', server, account, id]),
          JSON.stringify({added:[old], removed:[choices.data.find(item => item.selected).id]}));
      }
      return old;
    }, partialId);
    await page.reload();
    await page.locator('#application-transfer-notice').filter({hasText:'重新核对'}).waitFor();
    assert.ok(await page.evaluate(path => Object.values(sessionStorage).every(value => !value.includes(path)), legacyPath));
    await partial.getByRole('button', {name:'补票或换票'}).click();
    await page.locator('#application-invoice-summary').filter({hasText:'已选 1 张'}).waitFor();
    await page.locator('#application-invoice-error').filter({hasText:'重新核对'}).waitFor();
    assert.equal(await draft(), null);
    await page.locator('#application-invoice-choices input:not(:checked)').check();
    assert.equal(await page.getByRole('dialog').getByRole('link', {name:'查看原件'}).count(), 2);
    let release;
    const held = new Promise(resolve => { release = resolve; });
    await page.route('**/application-invoices', async route => {
      if (route.request().method() === 'PUT') await held;
      await route.continue();
    });
    try {
      const [request] = await Promise.all([
        page.waitForRequest(r => r.method() === 'PUT' && r.url().endsWith('/application-invoices')),
        page.getByRole('button', {name:'保存发票'}).click(),
      ]);
      assert.ok(request.postDataJSON().invoice_ids.every(id => /^[0-9a-f]{64}$/.test(id)));
      assert.equal(await page.locator('#application-invoice-choices input:disabled').count(), 2);
      assert.equal(await page.locator('#application-invoice-dialog button:enabled').count(), 0);
      await page.keyboard.press('Escape');
      assert.ok(await page.locator('#application-invoice-dialog').isVisible());
    } finally { release(); }
    await page.locator('#application-invoice-dialog').waitFor({state:'hidden'});
    assert.equal(await draft(), null);
    assert.equal(await page.locator('#application-invoice-error').textContent(), '');
    await partial.getByRole('button', {name:'审核',exact:true}).waitFor();
    await page.waitForFunction(() => document.querySelector('#fundsPendingBadge .nav-badge').textContent === '1');
    await page.unroute('**/application-invoices');
    // A post-commit refresh error must not present a retryable save error.
    await page.evaluate(() => { window.refreshFundsBadge = async () => { throw Error('refresh failed'); }; });
    await partial.getByRole('button', {name:'补票或换票'}).click();
    await page.locator('#application-invoice-summary').filter({hasText:'已选 2 张'}).waitFor();
    await page.getByRole('button', {name:'保存发票'}).click();
    await page.locator('#funds-feedback').filter({hasText:'已保存申请发票，请刷新'}).waitFor();
    assert.equal(await page.locator('#application-invoice-dialog').isVisible(), false);
    assert.deepEqual(errors, []);
    console.log('INVOICE_APPLICATION_OK: invoice upload, complete payment, oversized archive and partial supplementation');
  } catch (error) { console.error(error, log.slice(-3500)); process.exitCode = 1; }
  finally { if (browser) await browser.close(); server.kill(); }
})();
