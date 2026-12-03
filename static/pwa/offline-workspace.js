(() => {
  'use strict';
  const store = window.XTYFPwaLocal;
  if (!store || window.top !== window.self || location.pathname === '/static/pwa/offline.html') return;
  const byId = id => document.getElementById(id);
  const scans = byId('pwa-offline-scans');
  const drafts = byId('pwa-offline-drafts');
  const hint = byId('pwa-offline-account');
  const target = byId('pwa-scan-target');
  const summary = byId('pwa-scan-summary');
  const labels = byId('pwa-scan-labels');
  const dialog = byId('asset-scan-dialog');
  const camera = byId('asset-scan-camera');
  const form = byId('asset-scan-form');
  const raw = byId('asset-scan-raw');
  const result = byId('pwa-scan-result');
  const draftList = byId('pwa-offline-draft-list');
  const isTake = id => Number.isSafeInteger(id) && id > 0;
  const takeId = () => target.value ? Number(target.value) : null;
  const scanMode = () => takeId() ? 'count' : 'receive';
  let viewOwner;
  let activeOwner;
  let generation = 0;
  let savedTakes = [];
  let scanRows = [];

  function textElement(tag, text) {
    const element = document.createElement(tag);
    element.textContent = text;
    return element;
  }

  function showScanList() {
    const take = takeId();
    const rows = scanRows.filter(({value}) => (value.takeId ?? null) === take);
    const title = take ? '扫码盘点 #' + take : '离线扫码入库';
    byId('asset-scan-title').textContent = title;
    const resume = byId('pwa-scan-resume');
    resume.textContent = take ? '联网后打开盘点' : '联网后核对入库';
    resume.href = take ? '/assets?stocktake=' + take : '/assets?scan=receive';
    summary.textContent = rows.length ? `已暂存 ${rows.length} 个标签，联网后匹配并核对。` : '清单为空，可以开始扫码。';
    labels.replaceChildren(...rows.map(({key, value}) => {
      const li = textElement('li', value.raw);
      const remove = textElement('button', '移除');
      remove.type = 'button';
      remove.className = 'btn';
      const owner = activeOwner;
      remove.addEventListener('click', async () => {
        remove.disabled = true;
        try {
          await store.remove('asset-scans', key, owner);
          await readScans(owner);
        } catch {
          if (owner === activeOwner) summary.textContent = '移除失败，请重试。';
        } finally {
          remove.disabled = false;
        }
      });
      li.append(remove);
      return li;
    }));
    document.dispatchEvent(new CustomEvent('asset-scan-queue-updated', {
      detail: {task: scanMode(), count: rows.length, canSubmit: false},
    }));
  }

  async function readScans(owner) {
    const saved = await store.list('asset-scans', owner);
    if (!owner || owner !== activeOwner) return;
    scanRows = saved.filter(({value}) => typeof value?.raw === 'string')
      .sort((a, b) => (a.value.position || 0) - (b.value.position || 0));
    const options = new Map(savedTakes.map(value => [value.id, value.title || '盘点 #' + value.id]));
    for (const {value} of scanRows) {
      if (isTake(value.takeId) && !options.has(value.takeId)) options.set(value.takeId, '盘点 #' + value.takeId);
    }
    const selection = target.value;
    target.replaceChildren(new Option('待入库清单', ''), ...Array.from(options, ([id, title]) => new Option(title, id)));
    if (options.has(Number(selection))) target.value = selection;
    showScanList();
  }

  async function capture(value) {
    const owner = activeOwner;
    if (!owner) return {status: 'stale'};
    let state;
    try {
      state = await store.appendAssetScan(value, takeId(), owner);
      if (state === 'queued') await readScans(owner);
    } catch {
      state = 'storage';
    }
    if (owner !== activeOwner) return {status: 'stale'};
    const details = {
      queued: ['accepted', '已存入本机清单，可继续扫码。'],
      duplicate: ['duplicate', '此标签已在清单中。'],
      invalid: ['error', '标签内容为空或过长。'],
      full: ['attention', '本批清单已满，请联网核对。'],
      storage: ['error', '暂时无法保存，请检查本机存储后重试。'],
    };
    const [kind, message] = details[state];
    result.textContent = message;
    document.dispatchEvent(new CustomEvent('asset-scan-feedback', {
      detail: {kind, title: message, message: '', audible: true, task: scanMode()},
    }));
    return {status: state === 'queued' || state === 'duplicate' ? state : 'failure', message};
  }

  function closeScan() { if (dialog.open) dialog.close(); }
  // The shared camera decodes labels. This screen only stores raw scans for online review.
  window.AssetScan = {
    dialog, resolve: capture, retry: capture, showDetails: closeScan, openList: closeScan,
    get task() { return scanMode(); },
    selectInput(mode) {
      camera.hidden = mode !== 'camera';
      form.hidden = mode === 'camera';
      if (dialog.open && mode !== 'camera') raw.focus();
    },
  };
  target.addEventListener('change', showScanList);
  byId('pwa-scan-start').addEventListener('click', () => {
    if (!activeOwner) return;
    raw.value = result.textContent = '';
    dialog.showModal();
    showScanList();
    if (!form.hidden) raw.focus();
  });
  dialog.addEventListener('click', event => {
    if (event.target.closest('#pwa-scan-close, [data-scan-action="close-camera"], [data-scan-action="open-list"]')) closeScan();
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const current = raw.value;
    const {status} = await capture(current);
    if ((status === 'queued' || status === 'duplicate') && raw.value === current) raw.value = '';
    if (dialog.open && !form.hidden) raw.focus();
  });

  function draftCards(saved, internal) {
    const cards = new Map();
    for (const {key, value} of saved) {
      const id = key.replace(/:images$/, '');
      if (!value || !id) continue;
      const card = cards.get(id) || {};
      card.title = value.title || card.title;
      if (value.fields) card.fields = value.fields;
      if (Array.isArray(value.files)) card.files = value.files;
      cards.set(id, card);
    }
    return Array.from(cards, ([id, card]) => {
      const {note, progress} = card.fields || {};
      const pictures = card.files?.length || 0;
      if (!note && !progress && !pictures) return null;
      const element = document.createElement('article');
      element.className = 'offline-favorite';
      element.append(textElement('h3', card.title || (internal ? '任务 #' : '委托 #') + id));
      if (progress) element.append(textElement('p', '草稿进度 ' + progress + '%'));
      if (note) {
        const content = textElement('p', note);
        content.className = 'offline-favorite-detail';
        element.append(content);
      }
      if (pictures) element.append(textElement('p', `已暂存 ${pictures} 张图片`));
      const link = textElement('a', '联网后继续填写');
      link.className = 'btn';
      link.href = internal ? '/tasks?task=' + encodeURIComponent(id) : '/association/?view=deliveries';
      element.append(link);
      return element;
    }).filter(Boolean);
  }

  function clear() {
    activeOwner = null;
    closeScan();
    raw.value = result.textContent = '';
    scans.hidden = drafts.hidden = true;
    labels.replaceChildren();
    draftList.replaceChildren();
    target.replaceChildren(new Option('待入库清单', ''));
    scanRows = savedTakes = [];
  }

  async function load() {
    const current = ++generation;
    clear();
    hint.hidden = true;
    try {
      const account = await store.account();
      if (current !== generation) return;
      if (viewOwner === undefined) viewOwner = account?.owner ?? null;
      if (!account || viewOwner !== account.owner) {
        hint.textContent = '联网登录后，可在这里继续使用此账号的本机草稿和扫码清单。';
        hint.hidden = false;
        return;
      }
      const {owner, assets} = account;
      const [favorites, taskDrafts, deliveryDrafts] = await Promise.all([
        assets ? store.list('favorites', owner) : [],
        assets ? store.list('task-progress', owner) : [],
        store.list('tavern-delivery', owner),
      ]);
      if (current !== generation) return;
      activeOwner = owner;
      savedTakes = favorites.map(({value}) => value)
        .filter(value => value?.kind === 'stocktake' && value.open === true && isTake(value.id));
      const cards = [...draftCards(taskDrafts, true), ...draftCards(deliveryDrafts, false)];
      draftList.replaceChildren(...cards);
      drafts.hidden = !cards.length;
      if (assets) {
        await readScans(owner);
        if (current === generation) scans.hidden = false;
      }
    } catch {
      if (current !== generation) return;
      hint.textContent = '暂时无法读取本机数据，可重新打开此页重试。';
      hint.hidden = false;
    }
  }
  window.addEventListener('xtyf:pwa-owner-changed', load);
  window.addEventListener('pagehide', () => { generation++; clear(); });
  window.addEventListener('pageshow', event => { if (event.persisted) load(); });
  load();
})();
