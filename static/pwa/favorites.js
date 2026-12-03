(() => {
  'use strict';
  const collection = 'favorites';
  const store = globalThis.XTYFPwaLocal;
  const view = document.getElementById('pwa-favorites');
  const bindings = new WeakMap();
  const sources = {quest: '/association/', stocktake: '/assets'};

  function showLink(link) {
    if (!link || !store) return;
    store.owner().then(owner => { link.hidden = !owner; }).catch(() => { link.hidden = true; });
  }

  function bindSave(button, status, snapshot) {
    if (!button || !store) return;
    button.hidden = true;
    button.disabled = false;
    status.textContent = '';
    const key = snapshot.kind + ':' + snapshot.id;
    const binding = {};
    bindings.set(button, binding);
    const current = () => bindings.get(button) === binding;

    store.owner().then(owner => {
      if (current()) button.hidden = !owner;
    }).catch(() => {});

    button.onclick = async () => {
      button.disabled = true;
      try {
        await store.put(collection, key, {...snapshot, savedAt: Date.now()});
        if (current()) status.textContent = '已保存到本机的离线收藏。';
      } catch {
        if (current()) status.textContent = '保存失败，请检查本机存储后重试。';
      } finally {
        if (current()) button.disabled = false;
      }
    };
  }

  globalThis.XTYFPwaFavorites = {showLink, bindSave};
  if (!view || !store || window.top !== window.self) return;

  const list = document.getElementById('pwa-favorites-list');
  const status = document.getElementById('pwa-favorites-status');
  const directEntry = location.pathname === '/static/pwa/offline.html';
  if (directEntry) {
    document.title = '离线收藏 · 巡天御风';
    document.querySelector('h1').textContent = '离线收藏';
    document.getElementById('pwa-offline-explanation').hidden = true;
    const retry = document.getElementById('pwa-offline-retry');
    retry.textContent = '返回工作台';
    retry.href = '/';
    if (document.referrer) {
      const previous = new URL(document.referrer);
      if (previous.origin === location.origin && Object.values(sources).includes(previous.pathname)) {
        retry.href = previous.pathname;
        retry.textContent = previous.pathname === sources.quest ? '返回酒馆' : '返回资产管理';
      }
    }
    document.getElementById('pwa-favorites-title').hidden = true;
  }

  function element(tag, text) {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  }

  function addStocktake(card, record) {
    const units = Array.isArray(record.units) ? record.units : [];
    const seen = units.filter(unit => unit.seen).length;
    const scope = record.scope === 'warehouse' ? '仓库在库' : '全量在册';
    card.append(element('p', scope + ' · 已核对 ' + seen + ' / ' + units.length + ' 件'));
    if (!units.length) return;
    const details = document.createElement('details');
    details.append(element('summary', '查看盘点实物'));
    const renderUnits = () => {
      if (!details.open) return;
      const rows = document.createElement('ul');
      for (const unit of units) {
        rows.append(element('li', 'U:' + unit.id + (unit.seen ? ' · 已核对' : ' · 待核实')));
      }
      details.append(rows);
      details.removeEventListener('toggle', renderUnits);
    };
    details.addEventListener('toggle', renderUnits);
    card.append(details);
  }

  function addCard({key, value}, owner) {
    const card = document.createElement('article');
    card.className = 'offline-favorite';
    card.append(element(directEntry ? 'h2' : 'h3', value.title));
    const time = new Date(value.savedAt);
    if (Number.isFinite(time.getTime())) {
      card.append(element('p', '保存于 ' + time.toLocaleString('zh-CN', {hour12: false})));
    }
    if (value.kind === 'quest') {
      const detail = element('p', value.detail);
      detail.className = 'offline-favorite-detail';
      card.append(detail);
    } else {
      addStocktake(card, value);
    }
    const actions = document.createElement('div');
    actions.className = 'offline-favorite-actions';
    const source = element('a', value.kind === 'quest' ? '打开酒馆' : '打开资产管理');
    source.href = sources[value.kind];
    const remove = element('button', '移除收藏');
    remove.type = 'button';
    remove.setAttribute('aria-label', '移除收藏：' + value.title);
    remove.addEventListener('click', async () => {
      remove.disabled = true;
      try {
        if (await store.owner() !== owner) return;
        await store.remove(collection, key, owner);
        await render();
      } catch {
        status.textContent = '移除失败，请重试。';
      } finally {
        remove.disabled = false;
      }
    });
    actions.append(source, remove);
    card.append(actions);
    list.append(card);
  }

  let revision = 0;
  let viewOwner;
  async function render() {
    const current = ++revision;
    list.replaceChildren();
    status.textContent = '';
    try {
      const owner = await store.owner();
      if (current !== revision) return;
      if (viewOwner === undefined) viewOwner = owner;
      const records = owner && owner === viewOwner ? await store.list(collection) : [];
      const latestOwner = await store.owner();
      if (current !== revision || latestOwner !== owner) return;
      const favorites = records.filter(({value}) => Object.hasOwn(sources, value?.kind) && typeof value.title === 'string');
      favorites.sort((a, b) => b.value.savedAt - a.value.savedAt);
      for (const favorite of favorites) addCard(favorite, owner);
      view.hidden = !directEntry && !favorites.length;
      status.textContent = favorites.length ? '显示保存时的内容。' : '此设备暂无离线收藏。';
    } catch {
      if (current !== revision) return;
      view.hidden = !directEntry;
      status.textContent = '暂时无法读取本机的离线收藏。';
    }
  }

  window.addEventListener('xtyf:pwa-owner-changed', render);
  window.addEventListener('pagehide', () => {
    revision++;
    list.replaceChildren();
    status.textContent = '';
  });
  window.addEventListener('pageshow', event => { if (event.persisted) render(); });
  render();
})();
