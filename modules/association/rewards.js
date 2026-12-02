function mountRewards(page) {
  const shop = page.querySelector('#shop');
  const notice = page.querySelector('#notice');
  const pending = new Map();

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
      const img = new Image();
      img.alt = item.title;
      guildRequest('rewards/photo/' + item.id).then(result => { img.src = result.image; })
        .catch(() => { img.alt = '照片暂时无法加载'; });
      const buy = actionButton('兑换', async () => {
        if (!confirm(`用 ${item.price} 铜币兑换「${item.title}」？`)) return;
        if (!pending.has(item.id)) pending.set(item.id, crypto.randomUUID());
        try {
          await guildRequest('rewards/redeem', { id: item.id, request: pending.get(item.id) });
        } catch (problem) {
          if (problem.status === 409) await refresh();
          throw problem;
        }
        pending.delete(item.id);
        playCue('coins');
        notice.textContent = `已兑换「${item.title}」，花费 ${item.price} 铜币。`;
        await refresh();
      });
      buy.disabled = item.stock === 0 || state.role === 'reader' || state.balance < item.price;
      if (buy.disabled) buy.textContent = !item.stock ? '已兑完' : state.role === 'reader' ? '只读账号' : '铜币不足';
      card.append(img, node('h3', item.title), node('p', item.price + ' 铜币 · 剩余 ' + item.stock + ' 件'), buy);
      catalogue.append(card);
    }
    const history = page.querySelector('#history');
    history.replaceChildren();
    if (!state.history.length) history.append(node('p', '暂无兑换记录。'));
    for (const order of state.history) {
      history.append(node('p', `#${order.id} · ${order.member} · ${order.title} · ${order.cost} 铜币 · ${new Date(order.created * 1000).toLocaleString('zh-CN')}`));
    }
  }

  page.querySelector('#refresh').addEventListener('click', () => refresh().catch(error));
  refresh().then(() => { if (page.isConnected) startGuildMusic(); }).catch(error);
}
