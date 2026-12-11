'use strict';

(() => {
  const panel = document.querySelector('[data-promotion-mode]');
  if (!panel?.dataset.file || !panel.dataset.operator) return;
  const key = 'xtyf:promotion:' + panel.dataset.operator + ':' + panel.dataset.file;
  const mode = panel.dataset.promotionMode;
  const form = panel.querySelector('[data-promotion-input]');
  const fields = ['name', 'username', 'method', 'evidence'];
  const groups = form ? Array.from(form.querySelectorAll('[name="group_ids"]')) : [];
  const clear = () => { try { sessionStorage.removeItem(key); } catch {} };
  if (mode === 'success') clear();
  if (mode === 'preview') {
    window.addEventListener('pageshow', event => {
      if (event.persisted) location.replace(panel.querySelector('[data-preview-back]').href);
    });
  }
  if (!form) return;
  function restore() {
    form.reset();
    try {
      const draft = JSON.parse(sessionStorage.getItem(key));
      if (!draft || Date.now() >= draft.expires) { clear(); return; }
      for (const field of fields) form.elements[field].value = draft[field];
      for (const group of groups) group.checked = draft.groups.includes(group.value);
    } catch { clear(); }
  }
  function save() {
    const draft = {expires: Date.now() + 600000, groups: groups.filter(g => g.checked).map(g => g.value)};
    for (const field of fields) draft[field] = form.elements[field].value;
    try { sessionStorage.setItem(key, JSON.stringify(draft)); } catch {}
  }
  restore();
  window.addEventListener('pageshow', event => { if (event.persisted) restore(); });
  form.addEventListener('input', save);
  form.addEventListener('change', save);
  form.addEventListener('submit', save);
  panel.querySelector('[data-discard-draft]').addEventListener('click', () => { clear(); form.reset(); });
})();
