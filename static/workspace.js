"use strict";
document.addEventListener('DOMContentLoaded', () => {
  const button = document.querySelector('[data-ws-menu]');
  const overlay = document.querySelector('[data-ws-close]');
  const dismiss = document.querySelector('.ws-menu-dismiss');
  const main = document.querySelector('.workspace-main');
  if (!button) return;
  // These are ordinary navigation links, so Tab and Shift+Tab retain their
  // native order. A single trigger can be expanded on the wide bar.
  const compact = window.matchMedia('(max-width: 850px)');
  let expanded;
  const closeGroup = (returnFocus = false) => {
    if (!expanded) return;
    expanded.setAttribute('aria-expanded', 'false');
    if (returnFocus) expanded.focus({preventScroll:true});
    expanded = null;
  };
  document.querySelectorAll('.ws-nav-trigger').forEach(trigger => {
    trigger.addEventListener('click', () => {
      const closing = expanded === trigger;
      closeGroup();
      if (!closing) {
        expanded = trigger;
        trigger.setAttribute('aria-expanded', 'true');
      }
    });
  });
  const closeOutside = event => {
    if (expanded && !expanded.parentElement.contains(event.target)) closeGroup();
  };
  document.addEventListener('pointerdown', closeOutside);
  document.addEventListener('focusin', closeOutside);
  const setOpen = (open) => {
    if (open === document.body.classList.contains('ws-menu-open')) return;
    document.body.classList.toggle('ws-menu-open', open);
    button.setAttribute('aria-expanded', String(open));
    button.setAttribute('aria-label', open ? '关闭主导航' : '打开主导航');
    if (main && dismiss) main.inert = open;
    if (open) (dismiss || document.querySelector('.ws-brand'))?.focus();
    else if (button.getClientRects().length) button.focus({preventScroll: true});
  };
  button.addEventListener('click', () => setOpen(!document.body.classList.contains('ws-menu-open')));
  dismiss?.addEventListener('click', () => setOpen(false));
  overlay?.addEventListener('click', () => setOpen(false));
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    if (!expanded && !document.body.classList.contains('ws-menu-open')) return;
    event.preventDefault();
    if (expanded) closeGroup(true);
    else setOpen(false);
  }, {capture: true});
  compact.addEventListener('change', () => {
    const withinNav = document.activeElement?.closest('#workspace-sidebar');
    closeGroup();
    if (!compact.matches) setOpen(false);
    if (withinNav && !document.activeElement?.getClientRects().length) {
      const next = compact.matches ? button : document.querySelector('.ws-brand');
      next?.focus({preventScroll:true});
    }
  });
  const pendingLink = document.getElementById('fundsPendingBadge');
  if (!pendingLink) return;
  const badge = pendingLink.querySelector('.nav-badge');
  let request = 0;
  const updateBadge = async () => {
    if (document.hidden) return;
    const own = ++request;
    let count = 0;
    try {
      const response = await BusinessUI.fetch('/funds/api/pending_review', {credentials: 'same-origin'});
      if (response.ok) {
        const data = await response.json();
        if (data.code === 0 && Number.isSafeInteger(data.count) && data.count > 0) count = data.count;
      }
    } catch (_) {
      // A failed read must not display an outdated count.
    }
    if (own !== request) return;
    badge.textContent = String(count);
    pendingLink.setAttribute('aria-label', '待审核资金记录，' + count + ' 条');
    if (!count && document.activeElement === pendingLink) {
      const fallback = compact.matches ? '#ws-finance a[href="/funds/"]' : '[aria-controls="ws-finance"]';
      const next = dismiss ? document.querySelector(fallback) : pendingLink.previousElementSibling;
      next?.focus({preventScroll:true});
    }
    pendingLink.hidden = !count;
  };
  window.refreshFundsBadge = updateBadge;
  updateBadge();
  setInterval(updateBadge, 30000);
  document.addEventListener('visibilitychange', updateBadge);
});
