/* Installation uses the browser's session and UI. No native bridge or auth store. */
(() => {
  'use strict';

  function mountNotice(notice) {
    document.body.append(notice);
    // The tavern replaces its body when moving between rooms.
    new MutationObserver(() => {
      if (!notice.isConnected) document.body.append(notice);
    }).observe(document.documentElement, {childList: true});
  }

  function connectUpdates(registration, say, reopenAllWindows) {
    const serviceWorker = navigator.serviceWorker;
    let controller = serviceWorker.controller;
    let needsReload = false;
    let updating = false;
    let requested = null;
    let requestedRevision;
    let activationTimeout;
    let notice;
    let message;
    let action;
    let later;

    function show(text) {
      if (!notice) {
        notice = document.createElement('aside');
        notice.className = 'pwa-update-notice';
        notice.setAttribute('aria-label', '应用更新');
        message = document.createElement('p');
        message.setAttribute('role', 'status');
        action = document.createElement('button');
        action.type = 'button';
        action.className = 'pwa-update-action';
        action.textContent = '立即更新';
        action.addEventListener('click', applyUpdate);
        later = document.createElement('button');
        later.type = 'button';
        later.textContent = '稍后';
        later.addEventListener('click', () => { notice.hidden = true; });
        notice.append(message, action, later);
        mountNotice(notice);
      }
      message.textContent = text;
      action.disabled = updating || !navigator.onLine;
      later.disabled = updating;
      notice.hidden = false;
    }

    function ready() {
      const text = '更新已准备好。保存手头工作后可重新打开当前页。';
      say(text);
      show(navigator.onLine ? text : '恢复网络后可更新应用。');
    }

    function reset(text) {
      clearTimeout(activationTimeout);
      requested = null;
      updating = false;
      show(text);
    }

    async function applyUpdate() {
      if (updating || !navigator.onLine || (!registration.waiting && !needsReload)) return;
      updating = true;
      show('正在保存本机草稿并更新…');
      try {
        await window.XTYFDrafts?.flush();
        await window.XTYFPwaLocal?.flush();
        if (window.AssetScan?.hasUnsavedScans) {
          reset('扫码清单暂未保存。请先核对提交，再更新应用。');
          return;
        }
      } catch (_) {
        reset('本机草稿暂未保存。请保存手头工作后重试。');
        return;
      }
      if (!navigator.onLine) {
        reset('恢复网络后可更新应用。');
        return;
      }
      if ([...document.forms].some(form => editedForms.has(form) && !form.hasAttribute('data-pwa-draft')) &&
          !window.confirm('当前页有编辑过的内容。请先保存表单，或确认更新并重新打开当前页。')) {
        updating = false;
        ready();
        return;
      }
      requested = registration.waiting;
      if (!requested) {
        if (needsReload) location.reload();
        else reset('更新正在准备，请稍后重试。');
        return;
      }
      try {
        requestedRevision = formRevision;
        requested.postMessage({type: 'xtyf:pwa-activate-update'});
        activationTimeout = setTimeout(() => {
          reopenAllWindows();
          reset('更新未完成。可重试，或在保存后关闭本站窗口再打开。');
        }, 15000);
      } catch (_) {
        reset('更新暂时不可用，请重试。');
      }
    }

    serviceWorker.addEventListener('controllerchange', () => {
      const next = serviceWorker.controller;
      if (controller && next && controller !== next) {
        needsReload = true;
        if (requested && !navigator.onLine) reset('恢复网络后可重新打开新版。');
        else if (requested && requestedRevision !== formRevision) reset('新版已启用。请先保存刚才的编辑，再重新打开。');
        else if (requested) {
          clearTimeout(activationTimeout);
          location.reload();
        } else if (!updating) ready();
      }
      controller = next;
    });
    const connection = () => { if (notice && !notice.hidden && !updating) ready(); };
    window.addEventListener('online', connection);
    window.addEventListener('offline', connection);
    if (registration.waiting && controller) ready();
    const watchInstall = () => {
      const worker = registration.installing;
      worker?.addEventListener('statechange', () => {
        if (worker.state === 'installed' && controller && !updating) ready();
      });
    };
    watchInstall();
    registration.addEventListener('updatefound', watchInstall);
  }

  if (window.XTYFClient || window.__TAURI_INTERNALS__ || location.protocol === 'tauri:') return;
  const editedForms = new WeakSet();
  let formRevision = 0;
  function trackEdit(event) {
    const field = event.target;
    if (field.form && field.matches('textarea, select, input:not([type="hidden"]):not([type="search"])')) {
      editedForms.add(field.form);
      formRevision++;
    }
  }
  document.addEventListener('input', trackEdit);
  document.addEventListener('change', trackEdit);
  document.addEventListener('reset', event => editedForms.delete(event.target));

  const button = document.getElementById('pwa-install');
  const status = document.getElementById('pwa-status');
  const say = text => { if (status) status.textContent = text; };
  const appMode = window.matchMedia('(display-mode: standalone)');
  const standalone = () => appMode.matches || navigator.standalone === true;
  const secure = window.isSecureContext && 'serviceWorker' in navigator;
  const appleMobile = /iPhone|iPad|iPod/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const guildInstalls = new Set();
  let installedHere = false;
  let dismissed = false;
  try { dismissed = sessionStorage.getItem('xtyf.guild.install-dismissed') === '1'; } catch {}

  function updateInstallButtons() {
    if (button) button.hidden = !installPrompt || standalone();
    for (const render of guildInstalls) render();
  }
  let installPrompt = null;
  const installed = () => {
    installPrompt = null;
    installedHere = true;
    updateInstallButtons();
    say('已在独立窗口运行或已完成安装；也可继续在浏览器使用。');
  };
  if (standalone()) installed();
  window.addEventListener('beforeinstallprompt', event => {
    if ((!button && !location.pathname.startsWith('/association/')) || standalone() || installedHere) return;
    event.preventDefault();
    installPrompt = event;
    updateInstallButtons();
    say('此浏览器支持安装。安装后仍需联网处理业务。');
  });
  window.addEventListener('appinstalled', installed);
  appMode.addEventListener('change', updateInstallButtons);

  async function askInstall(announce) {
    if (!installPrompt) return;
    const prompt = installPrompt;
    installPrompt = null;
    updateInstallButtons();
    try {
      await prompt.prompt();
      const choice = await prompt.userChoice;
      if (choice.outcome === 'accepted') installed();
      announce(choice.outcome === 'accepted' ? '已接受安装请求，请以浏览器的安装结果为准。' : '已取消安装，可继续在浏览器使用。');
    } catch (_) { announce('浏览器未完成安装，请使用浏览器菜单，或继续在网页使用。'); }
  }
  button?.addEventListener('click', () => askInstall(say));

  function watchGuildInstall(render, signal) {
    guildInstalls.add(render);
    signal.addEventListener('abort', () => guildInstalls.delete(render), {once: true});
    render();
  }

  function mountGuildInstall(panel, signal) {
    const action = panel.querySelector('[data-install-action]');
    const instructions = panel.querySelector('[data-install-status]');
    watchGuildInstall(() => {
      const isInstalled = standalone() || installedHere;
      action.hidden = !secure || isInstalled || !installPrompt;
      if (isInstalled) instructions.textContent = '巡天御风管理系统已安装。重新登录时请选择「外部酒馆」。';
      else if (!secure) instructions.textContent = '请通过 HTTPS 打开酒馆以使用应用安装。';
      else if (installPrompt) instructions.textContent = '安装后从桌面打开「巡天御风管理系统」，酒馆账号请选择「外部酒馆」登录。';
      else if (appleMobile) instructions.textContent = '在 Safari 的分享菜单里选择「添加到主屏幕」。';
      else instructions.textContent = '若浏览器支持安装，可在菜单中选择「安装应用」或「添加到主屏幕」。';
    }, signal);
    action.addEventListener('click', () => askInstall(text => {
      if (!signal.aborted) instructions.textContent = text;
    }), {signal});
  }

  function mountGuildInstallHint(panel, signal) {
    const fallback = appleMobile || /Android|Chrome|Edg\//.test(navigator.userAgent);
    let eligible = false;
    const render = () => {
      panel.hidden = !eligible || !secure || standalone() || installedHere || dismissed || (!installPrompt && !fallback);
    };
    watchGuildInstall(render, signal);
    panel.querySelector('[data-install-dismiss]').addEventListener('click', () => {
      dismissed = true;
      try { sessionStorage.setItem('xtyf.guild.install-dismissed', '1'); } catch {}
      updateInstallButtons();
      panel.closest('dialog').querySelector('h2').focus({preventScroll: true});
    }, {signal});
    return show => { eligible = show; render(); };
  }

  function mountPushSettings(panel, signal) {
    const toggle = panel.querySelector('[data-push-toggle]');
    const test = panel.querySelector('[data-push-test]');
    const message = panel.querySelector('[data-push-status]');
    const testStatus = panel.querySelector('[data-push-test-status]');
    const androidEdge = /Android/.test(navigator.userAgent) && /EdgA\//.test(navigator.userAgent);
    const browserAlternative = androidEdge ? ' 可用 Chrome 或 Firefox 打开同一网站来开启通知。' : '';
    const placeholderMessage = '当前浏览器返回了无效的推送地址，无法接收通知。' + browserAlternative;
    const isPlaceholder = candidate => candidate?.endpoint?.startsWith('https://permanently-removed.invalid/');
    let settings, manager, subscription, csrf, observedWorker;
    let busy = false, testTimer;

    async function pushRequest(data) {
      const response = await fetch('/association/api/push', {
        ...(data && {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
          body: JSON.stringify(data)}),
        credentials: 'same-origin',
        signal,
      });
      const payload = await response.json().catch(() => null);
      if (!response.ok || !payload) {
        const error = new Error(payload?.error || `通知服务器返回异常（HTTP ${response.status}）。`);
        error.status = response.status;
        throw error;
      }
      csrf = response.headers.get('X-CSRF-Token') || csrf;
      return payload;
    }

    function render() {
      const permitted = window.Notification?.permission !== 'denied';
      toggle.hidden = !settings?.endpoint && (!settings?.public_key || !manager || !permitted);
      toggle.textContent = settings?.endpoint ? '关闭此设备通知' : '开启此设备通知';
      test.hidden = !settings?.endpoint || !permitted || subscription?.endpoint !== settings.endpoint;
      toggle.disabled = test.disabled = busy;
    }

    function scheduleTestRefresh() {
      testTimer = setTimeout(() => {
        if (!panel.open || signal?.aborted) return;
        if (busy) scheduleTestRefresh();
        else run(refresh);
      }, 3000);
    }

    function showTestDelivery(delivery) {
      clearTimeout(testTimer);
      testStatus.hidden = !delivery;
      if (!delivery) return;
      const {state, code} = delivery;
      const reason = code === 0 ? '服务器未收到推送服务的响应' : `推送服务返回 HTTP ${code}`;
      const messages = {
        queued: '测试通知已排队，正在等待发送…',
        retrying: `${reason}，服务器将重试…`,
        accepted: '推送服务已接收测试通知，请查看设备通知中心。',
        failed: code === 404 || code === 410 ? '此设备的推送订阅已失效，请重新开启应用通知。' : `${reason}，测试通知发送失败。`,
        expired: code === null ? '测试通知在送达推送服务前已超时。' : `测试通知已超时。上次尝试时，${reason}。`,
      };
      testStatus.textContent = messages[state];
      if (state === 'queued' || state === 'retrying') scheduleTestRefresh();
    }

    async function refresh() {
      manager = null;
      subscription = null;
      settings = await pushRequest();
      if (signal?.aborted) return;
      showTestDelivery(settings.test_delivery);
      if (!settings.public_key) {
        message.textContent = '服务器尚未启用应用通知。';
        return;
      }
      if (appleMobile && !standalone()) {
        message.textContent = '先添加到主屏幕，再从主屏幕打开应用来开启通知。';
        return;
      }
      if (!secure) {
        message.textContent = '请使用支持 Service Worker 的浏览器，并通过 HTTPS 打开网站。';
        return;
      }
      if (!('PushManager' in window) || !('Notification' in window)) {
        message.textContent = '当前浏览器不支持消息推送。';
        return;
      }
      const registration = await window.XTYFPWA.registration;
      if (signal?.aborted) return;
      if (registration?.waiting) {
        message.textContent = '应用有新版待启用。请先保存工作，再应用更新或关闭本站所有窗口后重新打开。';
        return;
      }
      if (registration?.active?.state !== 'activated') {
        const worker = registration?.installing || registration?.active;
        if (!worker || worker.state === 'redundant') {
          message.textContent = '通知服务安装失败，请刷新页面重试。';
          return;
        }
        message.textContent = '通知服务正在准备…';
        if (worker !== observedWorker) {
          observedWorker = worker;
          worker.addEventListener('statechange', () => {
            if (panel.open && ['activated', 'redundant'].includes(worker.state)) run(refresh);
          }, {signal});
        }
        return;
      }
      manager = registration.pushManager;
      subscription = await manager.getSubscription();
      if (Notification.permission === 'denied') {
        message.textContent = '浏览器已屏蔽通知，可在站点权限里调整。';
      } else if (isPlaceholder(subscription)) {
        message.textContent = placeholderMessage;
      } else if (settings.endpoint && subscription?.endpoint !== settings.endpoint) {
        message.textContent = '原有通知订阅已失效，请关闭后重新开启。';
      } else {
        message.textContent = settings.endpoint ? '已开启此设备的应用通知。' : '开启后可在设备上收到任务、审核和兑换等提醒。';
      }
    }

    async function run(operation, failure = '无法读取通知设置，请检查网络后重试。') {
      if (busy || signal?.aborted) return;
      busy = true;
      render();
      try { await operation(); }
      catch (error) {
        if (!signal?.aborted) message.textContent = error.status ? error.message : failure;
      } finally { busy = false; render(); }
    }

    panel.addEventListener('toggle', () => {
      if (panel.open) run(refresh);
      else clearTimeout(testTimer);
    }, {signal});
    signal?.addEventListener('abort', () => clearTimeout(testTimer), {once: true});
    toggle.addEventListener('click', () => run(async () => {
      if (settings.endpoint) {
        await pushRequest({action: 'disable'});
        settings.endpoint = null;
        await subscription?.unsubscribe().catch(() => {});
        await refresh();
        return;
      }
      const key = settings.public_key;
      const applicationServerKey = Uint8Array.from(atob(key.replace(/-/g, '+').replace(/_/g, '/')),
        char => char.charCodeAt(0));
      message.textContent = '正在请求浏览器订阅通知…';
      let deviceSubscription;
      try {
        if (subscription) {
          const oldKey = new Uint8Array(subscription.options.applicationServerKey);
          if (isPlaceholder(subscription) || [404, 410].includes(settings.test_delivery?.code) ||
              oldKey.length !== applicationServerKey.length ||
              oldKey.some((value, index) => value !== applicationServerKey[index])) {
            await subscription.unsubscribe();
            subscription = null;
          }
        }
        // subscribe() requests the browser permission directly from this user gesture.
        subscription ??= await manager.subscribe({userVisibleOnly: true, applicationServerKey});
        if (isPlaceholder(subscription)) {
          message.textContent = placeholderMessage;
          return;
        }
        deviceSubscription = subscription.toJSON();
      } catch (problem) {
        if (problem.name === 'NotAllowedError') {
          message.textContent = '请在浏览器的站点设置和设备的应用设置中允许通知，然后重试。';
        } else {
          const code = problem instanceof DOMException ? `（${problem.name}）` : '';
          message.textContent = `浏览器未能建立通知订阅${code}。` + browserAlternative;
        }
        return;
      }
      message.textContent = '正在保存此设备的通知订阅…';
      await pushRequest({action: 'enable', public_key: key, ...deviceSubscription});
      await refresh();
    }, '无法保存通知设置，请检查网络和登录状态后重试。'), {signal});
    test.addEventListener('click', () => run(async () => {
      const result = await pushRequest({action: 'test'});
      showTestDelivery(result.test_delivery);
    }, '无法提交测试通知，请检查网络后重试。'), {signal});
    if (panel.open) run(refresh);
  }

  let notice;
  const connection = () => {
    if (!notice && !navigator.onLine) {
      notice = document.createElement('p');
      notice.className = 'pwa-network-notice';
      notice.setAttribute('role', 'alert');
      notice.textContent = '当前离线，业务操作需联网。已显示的信息可能不再准确；未提交的输入仍保留，请恢复网络后核对再提交。';
      mountNotice(notice);
    }
    if (notice) notice.hidden = navigator.onLine;
  };
  window.addEventListener('online', connection);
  window.addEventListener('offline', connection);
  connection();

  window.XTYFPWA = {mountGuildInstall, mountGuildInstallHint, mountPushSettings, standalone, appleMobile, registration: Promise.resolve(null)};
  const accountPush = document.querySelector('[data-account-push]');
  if (accountPush) mountPushSettings(accountPush);
  if (!secure) {
    say('当前环境不支持安装；请使用受信任的 HTTPS 地址及支持的浏览器。仍可直接使用网页。');
    return;
  }
  window.XTYFPWA.registration = navigator.serviceWorker.register('/sw.js', {scope: '/', updateViaCache: 'none'}).then(registration => {
    const updateReady = () => say('更新已准备好。保存工作并关闭所有本站窗口后重新打开，即可使用新版。');
    connectUpdates(registration, say, updateReady);
    let lastCheck = Date.now();
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && navigator.onLine && Date.now() - lastCheck > 3600000) {
        lastCheck = Date.now();
        registration.update().catch(() => {});
      }
    });
    return registration;
  }).catch(() => {
    say('安装资源暂不可用，可继续在浏览器使用；请联网重试或联系管理员。');
    return null;
  });
})();
