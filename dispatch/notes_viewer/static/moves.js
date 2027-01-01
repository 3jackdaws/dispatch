/* Which way a page moves in, and the moving (moves.css has how and how long): another section fades in, a folder or a note
 * slides in from the right and back out again, and a note beside its list only fades. Only app.js's route() asks for one, for
 * the first drawing of the page it opens; everything drawn after that is drawn as it is. Without View Transitions the page
 * is just drawn. Loads in a page (window.moves) or in node for the tests (the deciding needs no page).
 */
(function (exports) {
  'use strict';

  const LONGEST = 1000; // ms: one that hasn't ended by then is ended, so nothing can lie over the page and take its taps
  const RESTING = 1000; // ms after the page got another size (a phone opened, closed or turned) until pages move again

  // "#/view/a%2Fb.md" -> {tab: 'files', section: 'view', path: 'a/b.md'}
  function place(hash) {
    const [, section = '', rest = ''] = /^#?\/?([^/]*)\/?(.*)$/.exec(hash || '');
    let path = rest;
    try { path = decodeURIComponent(rest); } catch (_) { /* as it is */ }
    path = path.replace(/\?line=\d+$/, '');
    if (section === 'agent-files') { // a list among the folders, and its files, whatever folders they are in
      return { tab: 'files', section: path ? 'view' : 'files', path: path ? `agent-files/${path.replace(/\//g, '\\')}` : 'agent-files' };
    }
    const tab = ['', 'files', 'view', 'search'].includes(section) ? 'files' : ['house', 'workers'].includes(section) ? 'agent' : section;
    return { tab, section: section || 'files', path: path.replace(/^\/+|\/+$/g, '') };
  }

  // The move from one page to another: null (none), 'tab', 'in', 'out', 'note' (its side alone fades) or 'in cols' and
  // 'out cols' (the list's column slides). back: it is gone back to. beside: a note is shown beside its folder's list;
  // cols: a folder too has the place for a note beside it (glass.js, two)
  function kind(from, to, { back = false, beside = false, cols = false } = {}) {
    if (!from || from === to) return null;
    const a = place(from), b = place(to);
    if (a.tab !== b.tab) return 'tab';
    if (a.tab === 'settings') return beside || !a.path === !b.path ? null : b.path ? 'in' : 'out'; // a group, and their list
    if (a.tab !== 'files' || b.section === 'search') return null; // a worker, or a search being typed
    if (a.section === 'search') return b.section === 'view' ? (beside ? 'note' : 'in') : null;
    const inside = (p, dir) => p !== dir && (!dir || p.startsWith(`${dir}/`));
    if (b.section === 'view') {
      if (beside) return 'note';
      return a.section === 'view' && back ? 'out' : 'in';
    }
    if (a.section === 'view') {
      if (!beside) return 'out';
      return 'note'; // the list stays where it is
    }
    if (!a.path.includes('/') && !b.path.includes('/')) return null; // another of the filters over the list: everything, a folder, the agents'
    const way = inside(b.path, a.path) ? 'in' : inside(a.path, b.path) ? 'out' : null;
    return way && cols ? `${way} cols` : way;
  }

  exports.kind = kind;
  if (typeof document === 'undefined') return;

  // ---- on the page

  const root = document.documentElement;
  const calm = () => matchMedia('(prefers-reduced-motion: reduce)').matches;
  let now = null; // the one running
  let sized = -Infinity; // when the page last got another size
  let swiped = false; // the browser has shown this step of the history itself (the swipe from the screen's side)

  const stop = () => { if (now) now.skipTransition(); };
  window.addEventListener('resize', () => { sized = performance.now(); stop(); });
  window.glass.onheal(stop);

  // popstate comes before the hashchange that app.js follows. A browser that can't say whether it animated the step
  // (hasUAVisualTransition) may have, on a touch screen: then no second one. Only a step in the history has our mark
  window.addEventListener('popstate', (ev) => {
    const step = !!(ev.state && ev.state.nv);
    swiped = step && ('hasUAVisualTransition' in ev ? ev.hasUAVisualTransition : matchMedia('(pointer: coarse)').matches);
  });

  // What is captured takes no taps, so the first touch ends the animation, and a tap whose press went to nothing is given
  // to what is there now
  let pressed = null;
  document.addEventListener('pointerdown', (ev) => {
    pressed = now && ev.target === root ? { x: ev.clientX, y: ev.clientY } : null;
    stop();
  }, true);
  document.addEventListener('click', (ev) => {
    const at = pressed;
    pressed = null;
    if (!at || !ev.isTrusted || ![root, document.body].includes(ev.target)) return;
    const el = document.elementFromPoint(ev.clientX, ev.clientY);
    if (el && el !== root && el !== document.body && Math.hypot(ev.clientX - at.x, ev.clientY - at.y) < 10) {
      ev.stopPropagation();
      if (el.matches('input, textarea')) el.focus();
      el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window, clientX: ev.clientX, clientY: ev.clientY }));
    }
  }, true);

  const clean = () => root.classList.remove('move', 'move-tab', 'move-in', 'move-out', 'move-note', 'move-cols');

  // Whether the step just taken is one the browser showed itself; asked once a step
  exports.shown = () => { const was = swiped; swiped = false; return was; };

  // Draws the page with draw(), moving as kind says, or at once when nothing should move (null, no support, the page
  // hidden or changing size, a repair, Reduce motion). Resolves when it is drawn, not when it has moved
  // Nothing moves now: Reduce motion, the page hidden or changing size, a repair (viewer.js asks too)
  exports.still = () => document.hidden || calm() || window.glass.healing || performance.now() - sized < RESTING;

  exports.run = (kind, draw) => {
    if (!kind || !document.startViewTransition || exports.still()) {
      stop();
      draw();
      return Promise.resolve();
    }
    clean();
    root.classList.add('move', ...kind.split(' ').map((k) => `move-${k}`));
    const t = document.startViewTransition(draw); // ends the one running
    now = t;
    const limit = setTimeout(() => t.skipTransition(), LONGEST);
    const over = () => { clearTimeout(limit); if (now === t) { now = null; clean(); } };
    t.ready.catch(() => { /* skipped: it is drawn all the same */ });
    t.finished.then(over, over);
    return t.updateCallbackDone;
  };
})(typeof module !== 'undefined' ? module.exports : (window.moves = {}));
