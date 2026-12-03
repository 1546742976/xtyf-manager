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
      if (isInstalled) instructions.textContent = '酒馆应用已安装。';
      else if (!secure) instructions.textContent = '请通过 HTTPS 打开酒馆以使用应用安装。';
      else if (installPrompt) instructions.textContent = '安装后可从桌面或主屏幕直接打开酒馆。';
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

  window.XTYFPWA = {mountGuildInstall, mountGuildInstallHint, standalone, appleMobile, registration: Promise.resolve(null)};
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
