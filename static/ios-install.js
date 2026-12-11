"use strict";
// Safari owns installation; the site only explains its Share menu action.
document.querySelectorAll('[data-ios-install]').forEach(element => {
  const appleTouch = /iPhone|iPad|iPod/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const installed = navigator.standalone === true || matchMedia('(display-mode: standalone)').matches;
  const native = typeof window.XTYF?.invoke === 'function';
  element.hidden = !appleTouch || installed || native;
});
