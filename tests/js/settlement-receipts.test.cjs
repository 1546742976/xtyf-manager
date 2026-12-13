const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require.resolve('../../modules/association/rewards.js'), 'utf8');

class Element {
  children = [];
  dataset = {};
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren() { this.children = []; }
  setAttribute() {}
  addEventListener(event, handler) { this[event] = handler; }
}

async function openShop({storage = new Map(), scope = 'file/1', orders = new Map(), signal} = {}) {
  const elements = {};
  const page = {querySelector: key => elements[key] ??= new Element()};
  const calls = [];
  const faults = {};
  let uuid = 0;
  async function guildRequest(path, body) {
    if (path === 'rewards') {
      const snapshot = {
        balance: 20 - orders.size * 6, role: 'member', request_scope: scope, history: [...orders.values()],
        items: [{id: 4, title: '徽章', price: 6, stock: 3 - orders.size}],
      };
      if (faults.read) await faults.read();
      return snapshot;
    }
    assert.equal(path, 'rewards/redeem');
    calls.push(body.request);
    if (!orders.has(body.request)) orders.set(body.request, {id: orders.size + 1, request:body.request, status:'pending'});
    if (faults.response) await faults.response();
    return {...orders.get(body.request), balance: 20 - orders.size * 6};
  }
  vm.runInNewContext(source + '\nmountRewards(page, signal)', {
    page, signal, guildRequest, document: {createElement: () => new Element()}, Image: Element,
    sessionStorage: {getItem:k=>storage.get(k), setItem:(k,v)=>storage.set(k,v), removeItem:k=>storage.delete(k)},
    integratedGuild: true, crypto: {randomUUID: () => 'order-' + ++uuid}, confirm: () => true,
    playCue() {}, describeGuildRedemption: order => order.status,
  });
  await new Promise(resolve => setImmediate(resolve));
  const card = () => elements['#catalogue'].children[0].children;
  return {faults, orders, calls, buy: () => card()[3], message: () => card()[4].textContent,
    balance: elements['#balance'], notice: elements['#notice'], refresh: elements['#refresh'].click};
}

test('accepted purchase survives a failed refresh without resubmission or a stale balance', async () => {
  const shop = await openShop();
  let release;
  shop.faults.read = () => new Promise(resolve => { release = resolve; });
  const stale = shop.refresh();
  shop.faults.read = () => { throw new Error('读取失败'); };
  await shop.buy().click();
  release();
  await stale;
  assert.match(shop.notice.textContent, /已提交.*刷新失败/);
  assert.match(shop.message(), /已提交，待审核，当前可用 14 铜币/);
  assert.equal(shop.balance.textContent, '我的余额 · 14 铜币');
  assert.equal(shop.buy().disabled, true);
  await shop.buy().click();
  await shop.refresh();
  assert.equal(shop.buy().disabled, true);
  assert.deepEqual(shop.calls, ['order-1']);
  shop.faults.read = null;
  await shop.refresh();
  assert.equal(shop.orders.size, 1);
  assert.equal(shop.buy().disabled, false);
  // A deliberate new purchase is possible after the history has been read.
  await shop.buy().click();
  assert.deepEqual(shop.calls, ['order-1', 'order-2']);
  assert.match(shop.message(), /当前可用 8 铜币/);
});

test('lost purchase response is retryable under the original request key', async () => {
  const shop = await openShop();
  shop.faults.response = () => { throw new Error('连接中断'); };
  await Promise.all([shop.buy().click(), shop.buy().click()]);
  assert.deepEqual(shop.calls, ['order-1']);
  assert.equal(shop.message(), '');
  assert.equal(shop.notice.textContent, '连接中断');
  assert.equal(shop.buy().disabled, false);
  shop.faults.response = null;
  await shop.buy().click();
  assert.deepEqual(shop.calls, ['order-1', 'order-1']);
  assert.equal(shop.orders.size, 1);
  assert.match(shop.message(), /已提交，待审核，当前可用 14 铜币/);
});

test('a history read reconciles a lost response before a deliberate second purchase', async () => {
  const shop = await openShop();
  shop.faults.response = () => { throw new Error('连接中断'); };
  await shop.buy().click();
  await shop.refresh();
  assert.match(shop.message(), /已提交，待审核，当前可用 14 铜币/);
  shop.faults.response = null;
  await shop.buy().click();
  assert.deepEqual(shop.calls, ['order-1', 'order-2']);
  assert.equal(shop.orders.size, 2);
});

test('unconfirmed purchases survive navigation only in the original account', async () => {
  const storage = new Map();
  const shop = await openShop({storage});
  shop.faults.response = () => { throw new Error('未收到回执'); };
  await shop.buy().click();
  assert.equal(storage.size, 1);
  const other = await openShop({storage, scope:'member/1'});
  assert.equal(other.message(), '');
  assert.equal(storage.size, 1);
  const same = await openShop({storage, orders:shop.orders});
  assert.match(same.message(), /已提交，待审核，当前可用 14 铜币/);
  assert.equal(storage.size, 0);
  assert.equal(same.orders.size, 1);
});

test('a refresh from a departed screen preserves the current purchase request', async () => {
  const storage = new Map();
  const screen = new AbortController();
  const previous = await openShop({storage, signal:screen.signal});
  let release;
  previous.faults.read = () => new Promise(resolve => { release = resolve; });
  const late = previous.refresh();
  screen.abort();
  const current = await openShop({storage});
  current.faults.response = () => { throw new Error('未收到回执'); };
  await current.buy().click();
  release();
  await late;
  assert.deepEqual(JSON.parse(storage.get('xtyf:redeem:file/1')), [[4, 'order-1']]);
  const reopened = await openShop({storage, orders:current.orders});
  assert.match(reopened.message(), /已提交，待审核，当前可用 14 铜币/);
  assert.equal(current.orders.size, 1);
});
