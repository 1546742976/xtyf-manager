function mountRewards(page) {
  const shop = page.querySelector('#shop');
  const notice = page.querySelector('#notice');
  const pending = new Map();
  const receipts = new Map();

  function node(tag, text) {
    const el = document.createElement(tag);
    el.textContent = text;
    return el;
  }

  function error(problem) {
    notice.textContent = problem.message;
    if (problem.status === 401) shop.hidden = true;
  }

  function actionButton(label, handler) {
    const btn = node('button', label);
    btn.type = 'button';
    btn.addEventListener('click', async () => {
      btn.disabled = true;
      try { await handler(); } catch (problem) { error(problem); }
      finally { btn.disabled = false; }
    });
    return btn;
  }

  async function refresh() {
    const state = await guildRequest('rewards');
    shop.hidden = false;
    page.querySelector('#balance').textContent = `我的余额 · ${state.balance} 铜币`;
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
      const buy = actionButton('兑换', async () => {
        const question = integratedGuild
          ? `申请兑换「${item.title}」？将预留 ${item.price} 铜币及 1 件库存，等待审核。`
          : `用 ${item.price} 铜币兑换「${item.title}」？`;
        if (!confirm(question)) return;
        if (!pending.has(item.id)) pending.set(item.id, crypto.randomUUID());
        receipts.delete(item.id);
        feedback.textContent = '';
        let order;
        try {
          order = await guildRequest('rewards/redeem', { id: item.id, price: item.price, request: pending.get(item.id) });
        } catch (problem) {
          if (problem.status === 409) await refresh();
          throw problem;
        }
        pending.delete(item.id);
        receipts.set(item.id, order.status);
        playCue('coins');
        notice.textContent = {
          pending: '兑换申请已提交，库存和铜币已预留，请等待审核。',
          approved: '兑换已通过，请查看兑换记录。',
          cancelled: '该兑换申请已撤销，请查看兑换记录。',
        }[order.status] || '兑换记录已更新。';
        await refresh();
      });
      buy.disabled = item.stock === 0 || state.role === 'reader' || state.balance < item.price;
      if (buy.disabled) buy.textContent = !item.stock ? '已兑完' : state.role === 'reader' ? '只读账号' : '铜币不足';
      card.append(photo, node('h3', item.title), node('p', item.price + ' 铜币 · 剩余 ' + item.stock + ' 件'), buy);
      const feedback = node('span', '');
      feedback.setAttribute('role', 'status');
      const message = {pending:'已提交，待审核', approved:'已审核通过', cancelled:'申请已撤销'}[receipts.get(item.id)];
      if (message) feedback.textContent = message + '，当前可用 ' + state.balance + ' 铜币。';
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

  page.querySelector('#refresh').addEventListener('click', () => refresh().catch(error));
  refresh().then(() => { if (page.isConnected) startGuildMusic(); }).catch(error);
}
