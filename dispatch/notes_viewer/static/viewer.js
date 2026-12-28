/* A picture of a note full screen: tapped, it grows out of the page over everything on a dark ground, fitted to the screen.
 * Pinch, a double tap or the wheel zoom, a drag moves a zoomed one, a swipe sideways shows the note's next one. It closes
 * with its X, a swipe down, a tap on the ground, Escape, and Back: it has an entry of its own in the history (the same
 * address, so app.js's route() hears nothing of it). It is a modal <dialog>, so the page under it isn't touched and there is
 * nothing to put back but the picture it came from. Loads in a page (window.viewer) or in node for the tests (the
 * arithmetic needs no page).
 */
(function (exports) {
  'use strict';

  // ---- the arithmetic. A picture at rest is {w, h, x, y} on the stage; the view is {s, x, y}: scale, and its corner

  // As large as fits the stage, in its middle; a small picture at most twice its size
  function fit(natural, stage) {
    const k = Math.min(stage.w / natural.w, stage.h / natural.h, 2);
    const w = natural.w * k, h = natural.h * k;
    return { w, h, x: stage.x + (stage.w - w) / 2, y: stage.y + (stage.h - h) / 2 };
  }

  // The most it zooms: to twice its own pixels, and always some
  const most = (natural, rest) => Math.min(12, Math.max(3, 2 * natural.w / rest.w));

  // The view kept on the screen (all of it, W x H): an edge doesn't come further in than the screen's, a side that fits is
  // where it is at rest
  function clamp(v, rest, screen) {
    const s = Math.max(1, v.s);
    const side = (at, size, from, room) => {
      const grown = size * s;
      if (grown <= room) return s === 1 ? from : Math.min(Math.max(at, 0), room - grown);
      return Math.min(0, Math.max(room - grown, at));
    };
    return s === 1 ? { s, x: rest.x, y: rest.y }
      : { s, x: side(v.x, rest.w, rest.x, screen.w), y: side(v.y, rest.h, rest.y, screen.h) };
  }

  // The view scaled to s with the point (px, py) staying under the finger
  const zoomAt = (v, s, px, py) => ({ s, x: px - (px - v.x) * s / v.s, y: py - (py - v.y) * s / v.s });

  // What letting go of a picture at rest does, from how far (px) and how fast (px/ms) it was dragged
  function letGo(dx, dy, vx, vy, more) {
    if (Math.abs(dy) > Math.abs(dx)) return dy > 110 || (dy > 30 && vy > 0.5) ? 'close' : null;
    const far = Math.abs(dx) > 90 || (Math.abs(dx) > 30 && Math.abs(vx) > 0.5 && Math.sign(vx) === Math.sign(dx));
    return far && more ? (dx < 0 ? 'next' : 'prev') : null;
  }

  Object.assign(exports, { fit, most, clamp, zoomAt, letGo });
  if (typeof document === 'undefined') return;

  // ---- on the page

  const OPEN_MS = 220; // it grows and shrinks this long, and slides to the next one
  const EASE = 'cubic-bezier(0.25, 0.8, 0.3, 1)';
  const EDGE = 24; // a drag from the screen's side is the phone's own (back)
  const el = (tag, cls, props = {}) => Object.assign(document.createElement(tag), { className: cls }, props);
  const button = (cls, name, path) => {
    const b = el('button', cls, { type: 'button', innerHTML: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${path}"/></svg>` });
    b.setAttribute('aria-label', name);
    return b;
  };

  let now = null; // {box, img, from, list, natural, rest, view, ...}: the one open
  let leaving = 0; // steps back in the history that are ours

  const zoomed = () => now.view.s > 1.01;
  const still = () => window.moves.still();

  function measure() {
    const all = now.box.getBoundingClientRect(), on = now.stage.getBoundingClientRect();
    now.screen = { w: all.width || window.outerWidth, h: all.height || window.outerHeight }; // iOS can have no size for a moment
    const stage = on.width > 0 && on.height > 0 ? { x: on.left - all.left, y: on.top - all.top, w: on.width, h: on.height }
      : { x: 0, y: 0, ...now.screen };
    const { img, from } = now;
    now.natural = { w: img.naturalWidth || from.naturalWidth || from.width || 300, h: img.naturalHeight || from.naturalHeight || from.height || 300 };
    now.rest = fit(now.natural, stage);
    img.style.width = `${now.rest.w}px`;
    img.style.height = `${now.rest.h}px`;
  }

  const at = (v) => `translate(${v.x}px, ${v.y}px) scale(${v.s})`;

  function show(v, ground = 1) {
    now.view = v;
    now.img.style.transform = at(v);
    now.ground.style.opacity = ground;
    now.box.classList.toggle('zoomed', v.s > 1.01);
  }

  // moves from the view it is at to another, or is there at once
  function glide(v, ground = 1, ms = OPEN_MS) {
    const { img, ground: g } = now;
    const was = getComputedStyle(img).transform, dark = getComputedStyle(g).opacity;
    now.anims.forEach((a) => a.cancel());
    show(v, ground);
    if (still()) { now.anims = []; return Promise.resolve(); }
    now.anims = [img.animate([{ transform: was }, { transform: at(v) }], { duration: ms, easing: EASE }),
      g.animate([{ opacity: dark }, { opacity: ground }], { duration: ms, easing: 'linear' })];
    return Promise.all(now.anims.map((a) => a.finished)).catch(() => { /* another movement took its place */ });
  }

  // where the picture is on the page, as a view; null when it isn't on the screen
  function home() {
    const { from, rest, box } = now;
    const r = from.isConnected && from.getBoundingClientRect(), b = box.getBoundingClientRect();
    if (!r || !r.width || r.bottom < b.top || r.top > b.bottom) return null;
    return { s: r.width / rest.w, x: r.left - b.left, y: r.top - b.top };
  }

  // the picture on the page is left out while it is shown over it
  function lift(img, up) { img.style.visibility = up ? 'hidden' : ''; }

  function dress() { // the picture shown, from now.from
    const { box, img, from, list } = now;
    img.src = from.currentSrc || from.src; // loaded already: the browser has it
    img.alt = from.alt;
    box.setAttribute('aria-label', from.alt || 'Picture');
    const i = list.indexOf(from);
    now.count.textContent = `${i + 1} of ${list.length}`;
    now.count.hidden = list.length < 2;
    now.prev.hidden = i <= 0;
    now.next.hidden = i < 0 || i >= list.length - 1;
    const on = document.activeElement; // an arrow that went away had it
    if (box.open && (on.hidden || !box.contains(on))) box.focus({ preventScroll: true });
  }

  function open(from, list = [from]) {
    if (now) return;
    const box = el('dialog', 'viewer', { tabIndex: -1 }), ground = el('div', 'ground'), stage = el('div', 'stage'), img = el('img', 'shown', { draggable: false });
    const x = button('x', 'Close the picture', 'M6 6l12 12M18 6 6 18');
    const prev = button('prev', 'Previous picture', 'm15 6-6 6 6 6'), next = button('next', 'Next picture', 'm9 6 6 6-6 6');
    const count = el('p', 'count');
    box.append(ground, stage, img, count, prev, next, x);
    now = { box, ground, stage, img, count, prev, next, from, list, anims: [], view: { s: 1, x: 0, y: 0 }, down: new Map() };
    dress();
    x.onclick = () => close();
    prev.onclick = () => step(-1);
    next.onclick = () => step(1);
    box.addEventListener('cancel', (ev) => { ev.preventDefault(); close(); }); // Escape, Android's back
    box.addEventListener('keydown', keys);
    box.addEventListener('click', (ev) => { // on the ground: where it was pressed, as a held pointer's click is the dialog's
      if ((ev.target === box || ev.target === ground) && !now.dragged && !(now.first && now.first.target === img)) close();
    });
    for (const [type, f] of Object.entries({ pointerdown: down, pointermove: move, pointerup: up, pointercancel: up })) box.addEventListener(type, f);
    box.addEventListener('wheel', wheel, { passive: false });
    for (const type of ['touchmove', 'gesturestart', 'gesturechange', 'gestureend']) box.addEventListener(type, pinchOnMac, { passive: false }); // the page itself doesn't zoom
    document.body.append(box);
    box.showModal();
    box.focus({ preventScroll: true });
    now.watch = new ResizeObserver(refit); // opened, closed or turned while it is open
    now.watch.observe(stage);
    now.watch.observe(box);
    history.pushState({ ...history.state, nv: 1, viewer: 1 }, '');
    measure();
    const start = home();
    show({ s: 1, x: now.rest.x, y: now.rest.y });
    img.addEventListener('load', refit); // it had not loaded yet
    if (start && !still()) {
      lift(from, true);
      show(start, 0);
      glide({ s: 1, x: now.rest.x, y: now.rest.y });
    }
  }

  function refit() {
    if (!now || now.closing) return;
    const before = JSON.stringify([now.rest, now.screen]), was = { ...now.view };
    measure();
    if (JSON.stringify([now.rest, now.screen]) === before) return;
    now.anims.forEach((a) => a.cancel());
    now.anims = [];
    show(was.s > 1.01 ? clamp(was, now.rest, now.screen)
      : { s: 1, x: now.rest.x, y: now.rest.y });
  }

  // How it goes: by its own (X, swipe, tap, Escape) the history is stepped back; by Back that is done already
  async function close({ stepped = false, move = true } = {}) {
    if (!now || now.closing) return;
    const mine = now;
    mine.closing = true;
    if (!stepped) { leaving += 1; history.back(); }
    mine.box.style.pointerEvents = 'none';
    if (!mine.from.isConnected) { // the note was drawn again meanwhile: the same picture there
      lift(mine.from, false);
      mine.from = [...document.querySelectorAll('#app [data-opens]')].find((i) => i.src.split('&again')[0] === mine.from.src.split('&again')[0]) || mine.from;
    }
    if (mine.from.isConnected && !home()) mine.from.scrollIntoView({ block: 'nearest' }); // the page was turned or folded meanwhile
    if (move && !still()) {
      const to = home();
      if (to) lift(mine.from, true);
      await Promise.race([glide(to || { ...mine.view, y: mine.view.y + 40 }, 0), new Promise((done) => { setTimeout(done, OPEN_MS + 150); })]);
    }
    finish(mine);
  }

  function finish(mine) {
    if (mine.done) return;
    mine.done = true;
    for (const img of [...mine.list, mine.from]) lift(img, false);
    mine.watch.disconnect();
    mine.box.close();
    mine.box.remove();
    if (now === mine) now = null;
    if (mine.from.isConnected) {
      mine.from.classList.toggle('quiet', !mine.keyed); // no ring round it after a tap (WebKit draws one)
      mine.from.focus({ preventScroll: true });
      mine.from.addEventListener('blur', () => mine.from.classList.remove('quiet'), { once: true });
    }
  }

  // Another page is shown: gone at once
  function shut() {
    if (!now) return;
    now.closing = true;
    finish(now);
  }

  // The one before (-1) or after (1): it slides in from that side
  function step(way) {
    const { list, from } = now;
    const to = list[list.indexOf(from) + way];
    if (!to || !list.includes(from)) return glide({ s: 1, x: now.rest.x, y: now.rest.y });
    lift(from, false);
    now.from = to;
    now.anims.forEach((a) => a.cancel());
    now.anims = [];
    dress();
    to.scrollIntoView({ block: 'nearest' }); // so closing goes back to it
    measure();
    if (!still()) show({ s: 1, x: now.rest.x + way * now.screen.w, y: now.rest.y });
    return glide({ s: 1, x: now.rest.x, y: now.rest.y });
  }

  // ---- fingers, the mouse and the keys

  const middle = () => {
    const p = [...now.down.values()];
    return p.length < 2 ? { x: p[0].x, y: p[0].y, gap: 0 }
      : { x: (p[0].x + p[1].x) / 2, y: (p[0].y + p[1].y) / 2, gap: Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y) };
  };
  const hold = () => { now.grip = { ...middle(), view: { ...now.view } }; };

  function down(ev) {
    if (now.closing || ev.target.closest('button') || (ev.pointerType === 'mouse' && ev.button)) return;
    if (now.down.size >= 2) return;
    if (!now.down.size) {
      now.dragged = false;
      now.first = { x: ev.clientX, y: ev.clientY, edge: ev.pointerType === 'touch' && (ev.clientX < EDGE || ev.clientX > now.screen.w - EDGE), target: ev.target };
      now.trail = [];
    }
    if (now.anims.length) { // taken hold of while it moves
      const m = new DOMMatrix(getComputedStyle(now.img).transform);
      now.anims.forEach((a) => a.cancel());
      now.anims = [];
      show({ s: m.a, x: m.e, y: m.f });
    }
    now.down.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    if (now.down.size === 2) now.dragged = true;
    try { now.box.setPointerCapture(ev.pointerId); } catch (_) { /* gone already */ }
    hold();
  }

  function move(ev) {
    if (!now.down.has(ev.pointerId) || now.closing) return;
    now.down.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    const m = middle(), { grip } = now;
    const dx = m.x - grip.x, dy = m.y - grip.y;
    if (!now.dragged && Math.hypot(dx, dy) < 8) return;
    if (!now.dragged) { now.dragged = true; hold(); return; }
    if (now.down.size === 2 && grip.gap) {
      const top = most(now.natural, now.rest), s = Math.min(top * 1.2, Math.max(0.7, grip.view.s * m.gap / grip.gap));
      const v = zoomAt(grip.view, s, grip.x, grip.y);
      show({ s, x: v.x + dx, y: v.y + dy });
      return;
    }
    if (grip.view.s > 1.01) { show(clamp({ s: grip.view.s, x: grip.view.x + dx, y: grip.view.y + dy }, now.rest, now.screen)); return; }
    now.trail = [...now.trail, { x: m.x, y: m.y, t: ev.timeStamp }].slice(-6);
    if (now.first.edge) return;
    const upright = Math.abs(dy) > Math.abs(dx);
    show({ s: 1, x: now.rest.x + (upright && dy < 0 ? 0 : dx), y: now.rest.y + (upright && dy > 0 ? dy : 0) },
      upright && dy > 0 ? Math.max(0.25, 1 - dy / 420) : 1);
  }

  let tapped = null; // the last tap on the picture, for a second one
  function up(ev) {
    if (!now.down.has(ev.pointerId)) return;
    const m = middle(), { grip, first } = now;
    now.down.delete(ev.pointerId);
    if (now.closing) return;
    if (now.down.size) { hold(); return; } // one finger of two: it goes on with the other
    const cancelled = ev.type === 'pointercancel';
    if (!now.dragged) {
      if (cancelled || first.target !== now.img) return; // the ground: its click closes
      const again = tapped && ev.timeStamp - tapped.t < 320 && Math.hypot(ev.clientX - tapped.x, ev.clientY - tapped.y) < 36;
      tapped = again ? null : { t: ev.timeStamp, x: ev.clientX, y: ev.clientY };
      if (again) toggle(ev.clientX, ev.clientY);
      return;
    }
    const { s } = now.view;
    if (s > 1.01 || s < 0.99) {
      const top = most(now.natural, now.rest);
      const v = s > top ? zoomAt(now.view, top, m.x, m.y) : now.view;
      glide(clamp(v, now.rest, now.screen));
      return;
    }
    const a = now.trail[0], b = now.trail.at(-1), t = a && b ? b.t - a.t : 0, late = b ? ev.timeStamp - b.t : 0;
    const speed = (d) => (t > 0 && late < 80 ? d / t : 0);
    const what = cancelled || first.edge || !a ? null
      : letGo(m.x - grip.x, m.y - grip.y, speed(b.x - a.x), speed(b.y - a.y), now.list.length > 1);
    if (what === 'close') close();
    else if (what) step(what === 'next' ? 1 : -1);
    else glide({ s: 1, x: now.rest.x, y: now.rest.y });
  }

  function toggle(x, y) {
    if (zoomed()) glide({ s: 1, x: now.rest.x, y: now.rest.y });
    else glide(clamp(zoomAt(now.view, Math.min(most(now.natural, now.rest), 2.5), x, y), now.rest, now.screen));
  }

  function scaleBy(k, x, y) {
    now.anims.forEach((a) => a.cancel());
    now.anims = [];
    const s = Math.min(most(now.natural, now.rest), Math.max(1, now.view.s * k));
    show(clamp(zoomAt(now.view, s, x, y), now.rest, now.screen));
  }

  function wheel(ev) { // a mouse's wheel and a trackpad's pinch zoom; two fingers on one move a zoomed picture
    ev.preventDefault();
    if (now.closing) return;
    if (ev.ctrlKey || (ev.deltaMode || Math.abs(ev.deltaY) >= 100) && !ev.deltaX) scaleBy(Math.exp(-Math.max(-50, Math.min(50, ev.deltaY)) / (ev.ctrlKey ? 60 : 200)), ev.clientX, ev.clientY);
    else if (zoomed()) show(clamp({ s: now.view.s, x: now.view.x - ev.deltaX, y: now.view.y - ev.deltaY }, now.rest, now.screen));
  }

  let pinched = 1;
  function pinchOnMac(ev) { // Safari's own events for a trackpad's pinch; on a phone the fingers above are it
    if (ev.type === 'touchmove' && now.first && now.first.edge && ev.touches.length < 2) return; // the phone's swipe back
    if (ev.cancelable) ev.preventDefault();
    if (!ev.type.startsWith('gesture') || now.down.size || now.closing) return;
    if (ev.type === 'gesturechange') scaleBy(ev.scale / pinched, ev.clientX, ev.clientY);
    pinched = ev.type === 'gesturechange' ? ev.scale : 1;
  }

  function keys(ev) {
    if (now.closing) return;
    const { screen: s } = now;
    now.keyed = true;
    const does = { Escape: () => close(), ArrowLeft: () => step(-1), ArrowRight: () => step(1), '+': () => scaleBy(1.4, s.w / 2, s.h / 2),
      '=': () => scaleBy(1.4, s.w / 2, s.h / 2), '-': () => scaleBy(1 / 1.4, s.w / 2, s.h / 2), 0: () => glide({ s: 1, x: now.rest.x, y: now.rest.y }) }[ev.key];
    ev.stopPropagation();
    if (does && !ev.metaKey && !ev.ctrlKey && !ev.altKey) { ev.preventDefault(); does(); } else if (ev.key === 'Tab') { // it stays among its buttons
      const all = [...now.box.querySelectorAll('button')].filter((b) => !b.hidden && getComputedStyle(b).pointerEvents !== 'none');
      const at = all.indexOf(document.activeElement), i = at < 0 && ev.shiftKey ? 0 : at;
      ev.preventDefault();
      all[(i + (ev.shiftKey ? all.length - 1 : 1)) % all.length].focus();
    }
  }

  // the focus fell to the page (a press outside the window does it): the keys are still the picture's
  document.addEventListener('keydown', (ev) => { if (now && !now.box.contains(ev.target)) keys(ev); }, true);

  // Back (the phone's swipe shows it itself: no second movement). An entry of ours with nothing open (Forward, or the page
  // was loaded again) is stepped off
  const off = () => { leaving += 1; history.back(); };
  window.addEventListener('popstate', (ev) => {
    const ours = !!(ev.state && ev.state.viewer);
    if (leaving) { leaving -= 1; return; }
    if (now && !ours) close({ stepped: true, move: !ev.hasUAVisualTransition });
    else if (!now && ours) off();
  });
  if (history.state && history.state.viewer) off();

  Object.assign(exports, { open, shut, get shown() { return now; } });
})(typeof module !== 'undefined' ? module.exports : (window.viewer = {}));
