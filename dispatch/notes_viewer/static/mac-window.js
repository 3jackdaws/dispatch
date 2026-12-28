/* The page in Dispatch.app's own window (dispatch/window_glass.py marks it: <html data-mac-window>); nothing anywhere
 * else. It tells the app where the docked menu is, so the native glass sits behind it, and lets the empty parts of the
 * page's top move the window. mac-window.css has the look. */
(function () {
  'use strict';
  const root = document.documentElement;
  const app = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.macwindow;
  if (!root.dataset.macWindow || !app) return;
  const menu = document.getElementById('menu');

  // what the page fades into under the toolbar's buttons
  const edge = document.createElement('div');
  edge.className = 'mac-edge';
  edge.setAttribute('aria-hidden', 'true');
  document.body.prepend(edge);

  let told = null;
  function tell() {
    let glass = null;
    const style = getComputedStyle(menu);
    // docked as the stylesheet has it (--mac-docked): a media query's own answer can be a resize behind the layout
    if (style.getPropertyValue('--mac-docked').trim() === '1' && root.dataset.macWindow === 'glass') {
      const r = menu.getBoundingClientRect();
      glass = { x: r.left, y: r.top, width: r.width, height: r.height, radius: parseFloat(style.borderTopLeftRadius) || 0 };
    }
    const key = JSON.stringify(glass);
    if (key === told) return;
    told = key;
    app.postMessage({ glass });
  }
  window.addEventListener('macwindow', tell);
  window.addEventListener('resize', tell);
  new ResizeObserver(tell).observe(menu);
  tell();

  const CONTROLS = 'a, button, input, select, textarea, label, summary, [role="button"]';
  document.addEventListener('mousedown', (ev) => {
    if (ev.button !== 0 || ev.ctrlKey || ev.target.closest(CONTROLS)) return;
    const top = ev.target.closest('.topbar') || (ev.target.closest('.menu') && ev.clientY < 90);
    if (!top) return;
    ev.preventDefault(); // no text selection while it moves
    if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
    app.postMessage({ drag: true });
  });
})();
