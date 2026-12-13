function mountRewards(page, signal) {
  const shop = page.querySelector('#shop');
  const notice = page.querySelector('#notice');
  const balance = page.querySelector('#balance');
  const pending = new Map();
  const receipts = new Map();
  let storageKey = '';
  let buying = false;
  let refreshVersion = 0;

  function storedRequests() {
    const requests = new Map();
    if (!storageKey) return requests;
    try {
      for (const [id, request] of JSON.parse(sessionStorage.getItem(storageKey) || '[]')) {
        if (Number.isSafeInteger(id) && typeof request === 'string' && request.length <= 64) requests.set(id, request);
      }
    } catch {}
    return requests;
  }

  function rememberRequest(id, request, keep) {
    if (!storageKey || signal?.aborted) return;
    const requests = storedRequests();
    if (keep) requests.set(id, request);
    else if (requests.get(id) === request) requests.delete(id);
    else return;
    try {
      if (requests.size) sessionStorage.setItem(storageKey, JSON.stringify([...requests]));
      else sessionStorage.removeItem(storageKey);
    } catch {} // In-memory retries still work without browser storage.
  }

  function reconcileRequests(state) {
    const key = state.request_scope ? 'xtyf:redeem:' + state.request_scope : '';
    if (key !== storageKey) {
      storageKey = key;
      pending.clear();
      receipts.clear();
    }
    for (const [id, request] of storedRequests()) pending.set(id, request);
    // A successful POST may lose its response. A matching history item confirms
    // the original request even when the page has since been reopened.
    for (const [id, request] of pending) {
      const order = state.history.find(row => row.request === request);
      if (order) receipts.set(id, order);
      if (order || receipts.get(id)?.requestKey === request) {
        pending.delete(id);
        rememberRequest(id, request, false);
      }
    }
  }

  function node(tag, text) {
    const el = document.createElement(tag);
    el.textContent = text;
    return el;
  }

  function error(problem) {
    notice.textContent = problem.message;
    if (problem.status === 401) shop.hidden = true;
  }

  function showReceipt(feedback, status, available) {
    const message = {pending:'已提交，待审核', approved:'已审核通过', cancelled:'申请已撤销'}[status];
    if (message) feedback.textContent = message + (Number.isFinite(available) ? '，当前可用 ' + available + ' 铜币。' : '。');
  }

  function actionButton(id, handler) {
    const btn = node('button', '兑换');
    btn.type = 'button';
    btn.addEventListener('click', async () => {
      if (buying || btn.disabled || signal?.aborted) return;
      buying = true;
      ++refreshVersion; // Ignore a balance read started before this purchase.
      btn.disabled = true;
      try { await handler(); } catch (problem) { if (!signal?.aborted) error(problem); }
      finally {
        buying = false;
        // A committed order must not become a new purchase on a failed refresh.
        btn.disabled = pending.has(id) && receipts.has(id);
      }
    });
    return btn;
  }

  async function refresh(manual = false) {
    if (signal?.aborted) return;
    const version = ++refreshVersion;
    let state;
    try { state = await guildRequest('rewards'); }
    catch (problem) {
      if (!signal?.aborted && version === refreshVersion) throw problem;
      return;
    }
    if (signal?.aborted || version !== refreshVersion) return;
    if (manual) notice.textContent = '';
    reconcileRequests(state);
    for (const receipt of receipts.values()) {
      const order = state.history.find(row => row.id === receipt.id);
      if (order) receipt.status = order.status;
    }
    shop.hidden = false;
    balance.textContent = `我的余额 · ${state.balance} 铜币`;
    const catalogue = page.querySelector('#catalogue');
    catalogue.replaceChildren();
    if (!state.items.length) catalogue.append(node('p', '暂无上架奖赏。'));
    for (const item of state.items) {
      const card = node('article', '');
      const photo = node('a', '');
      photo.href = `api/rewards/photo/${item.id}?raw=1&photo=${item.photo_revision}`;
      photo.dataset.imagePreview = '';
      photo.dataset.imageRevalidate = '';
      photo.dataset.imageName = item.title;
      photo.setAttribute('aria-label', `查看「${item.title}」大图`);
      const img = new Image();
      img.alt = item.title;
      img.loading = 'lazy';
      img.src = photo.href;
      photo.append(img);
      const buy = actionButton(item.id, async () => {
        const question = integratedGuild
          ? `申请兑换「${item.title}」？将预留 ${item.price} 铜币及 1 件库存，等待审核。`
          : `用 ${item.price} 铜币兑换「${item.title}」？`;
        if (!confirm(question)) return;
        if (!pending.has(item.id)) {
          const request = storedRequests().get(item.id) || crypto.randomUUID();
          pending.set(item.id, request);
          rememberRequest(item.id, request, true);
        }
        receipts.delete(item.id);
        feedback.textContent = '';
        const requestKey = pending.get(item.id);
        let order;
        try {
          order = await guildRequest('rewards/redeem', { id: item.id, price: item.price, request: requestKey });
        } catch (problem) {
          if (problem.status === 409) await refresh();
          throw problem;
        }
        if (signal?.aborted) return;
        receipts.set(item.id, {...order, requestKey});
        if (Number.isFinite(order.balance)) balance.textContent = `我的余额 · ${order.balance} 铜币`;
        showReceipt(feedback, order.status, order.balance);
        notice.textContent = {
          pending: '兑换申请已提交，库存和铜币已预留，请等待审核。',
          approved: '兑换已通过，请查看兑换记录。',
          cancelled: '该兑换申请已撤销，请查看兑换记录。',
        }[order.status] || '兑换记录已更新。';
        playCue('coins');
        try { await refresh(); }
        catch (problem) {
          if (signal?.aborted) return;
          if (problem.status === 401) shop.hidden = true;
          notice.textContent += '记录刷新失败，请刷新记录。';
        }
      });
      buy.disabled = item.stock === 0 || state.role === 'reader' || state.balance < item.price;
      if (buy.disabled) buy.textContent = !item.stock ? '已兑完' : state.role === 'reader' ? '只读账号' : '铜币不足';
      card.append(photo, node('h3', item.title), node('p', item.price + ' 铜币 · 剩余 ' + item.stock + ' 件'), buy);
      const feedback = node('span', '');
      feedback.setAttribute('role', 'status');
      showReceipt(feedback, receipts.get(item.id)?.status, state.balance);
      card.append(feedback);
      catalogue.append(card);
    }
    const history = page.querySelector('#history');
    history.replaceChildren();
    if (!state.history.length) history.append(node('p', '暂无兑换记录。'));
    for (const order of state.history) {
      history.append(node('p', `#${order.id} · ${describeGuildRedemption(order)}`));
    }
  }

  page.querySelector('#refresh').addEventListener('click', () => {
    if (!buying) return refresh(true).catch(error);
  });
  refresh().then(() => { if (page.isConnected) startGuildMusic(); }).catch(error);
}
