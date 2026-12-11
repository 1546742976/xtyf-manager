'use strict';
document.querySelectorAll('form[action$="/tavern/redeem"]').forEach(form => {
  const button = form.querySelector('button');
  if (button.disabled) return;
  form.addEventListener('submit', event => {
    if (button.disabled) event.preventDefault();
    button.disabled = true;
  });
  window.addEventListener('pageshow', event => { if (event.persisted) button.disabled = false; });
});
