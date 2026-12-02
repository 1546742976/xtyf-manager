function mountRewards(page) {
  const shop = page.querySelector('#shop');
  const notice = page.querySelector('#notice');
  const mail = page.querySelector('#mail');
  const pending = new Map();
  const labels = {pending:'邮件待发送',failed:'邮件发送失败，等待重试',sent:'邮件已发送'};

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
    const admin = state.role === 'admin';
    shop.hidden = false;
    page.querySelector('#balance').textContent = `我的余额 · ${state.balance} 铜币`;
    page.querySelector('#management').hidden = !admin;
    const catalogue = page.querySelector('#catalogue');
    catalogue.replaceChildren();
    if (!state.items.length) catalogue.append(node('p','暂无上架奖赏。'));
    for (const item of state.items) {
      const card = node('article','');
      const img = new Image();
      img.alt = item.title;
      guildRequest('rewards/photo/' + item.id).then(result => { img.src = result.image; })
        .catch(() => { img.alt = '照片暂时无法加载'; });
      const buy = actionButton('兑换', async () => {
        if (!confirm(`用 ${item.price} 铜币兑换「${item.title}」？`)) return;
        if (!pending.has(item.id)) pending.set(item.id,crypto.randomUUID());
        try {
          await guildRequest('rewards/redeem',{id:item.id, request:pending.get(item.id)});
        } catch (problem) {
          if (problem.status === 409) await refresh();
          throw problem;
        }
        pending.delete(item.id);
        notice.textContent = `已兑换「${item.title}」，花费 ${item.price} 铜币。`;
        await refresh();
      });
      buy.disabled = item.stock === 0 || state.role === 'reader' || state.balance < item.price;
      if (buy.disabled) buy.textContent = !item.stock ? '已兑完' : state.role === 'reader' ? '只读账号' : '铜币不足';
      card.append(img,node('h3',item.title),node('p',item.price + ' 铜币 · 剩余 ' + item.stock + ' 件'),buy);
      if (admin) {
        const form = document.createElement('form');
        const label = node('label', '调整库存（件）');
        const input = document.createElement('input');
        input.type = 'number';
        input.min = '0';
        input.step = '1';
        input.required = true;
        input.value = item.stock;
        label.append(input);
        form.append(label, node('button', '保存库存'));
        submit(form, async () => {
          await guildRequest('rewards/stock', {id:item.id, stock:Number(input.value), previous:item.stock});
          notice.textContent = '库存已更新。';
        });
        card.append(form);
      }
      if (admin) card.append(actionButton('删除物品',async () => {
        if (!confirm(`从柜台删除「${item.title}」？已有兑换记录会保留。`)) return;
        await guildRequest('rewards/remove',{id:item.id});
        notice.textContent = '奖赏已下架。';
        await refresh();
      }));
      catalogue.append(card);
    }
    const history = page.querySelector('#history');
    history.replaceChildren();
    if (!state.history.length) history.append(node('p','暂无兑换记录。'));
    for (const order of state.history) {
      history.append(node('p',`#${order.id} · ${order.member} · ${order.title} · ${order.cost} 铜币 · ${new Date(order.created*1000).toLocaleString('zh-CN')}${admin ? ' · '+labels[order.mail] : ''}`));
    }
    if (admin) {
      page.querySelector('#mail-state').textContent = state.config ? '已启用兑换邮件提醒。' : '尚未设置邮箱。设置完成后将补发待发送的兑换提醒。';
      if (state.config && !mail.contains(document.activeElement)) {
        for (const [key,value] of Object.entries(state.config)) mail.elements[key].value = value;
      }
    }
  }

  function submit(form, handler) {
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (form.inert) return;
      form.inert = true;
      try { await handler(); await refresh(); } catch (problem) { error(problem); }
      finally { form.inert = false; }
    });
  }
  const add = page.querySelector('#add-reward');
  submit(add,async () => {
    const photo = add.elements.photo.files[0];
    if (photo.size > 5*1024*1024) throw new Error('图片最多 5 MB');
    const image = await new Promise((resolve,reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.split(',')[1]);
      reader.onerror = () => reject(new Error('图片读取失败'));
      reader.readAsDataURL(photo);
    });
    await guildRequest('rewards/add',{title:add.elements.title.value,price:Number(add.elements.price.value),stock:Number(add.elements.stock.value),image});
    add.reset();
    notice.textContent = '奖赏已上架，价格已固定。';
  });
  mail.elements.mode.addEventListener('change', () => { mail.elements.port.value = mail.elements.mode.value === 'ssl' ? 465 : 587; });
  submit(mail,async () => {
    const data = Object.fromEntries(new FormData(mail));
    await guildRequest('rewards/mail',{...data,port:Number(data.port)});
    mail.elements.password.value = '';
    notice.textContent = '邮件设置已保存。';
  });
  page.querySelector('#refresh').addEventListener('click', () => refresh().catch(error));
  refresh().then(() => { if (page.isConnected) startGuildMusic(); }).catch(error);
}
