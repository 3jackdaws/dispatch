/* The app's touch layout and its glass (glass.css): says where they apply, by size and touch and never by a phone's name, and
 * keeps the reader's place when the page changes size (a phone opened, closed or turned, the keyboard). app.js asks it
 * whether it is on (glass.on) and tells it when a page was drawn. Off, it does nothing. */
window.glass = (() => {
  'use strict';
  const WASH = true; // the soft colour behind the page, until the switch on the Voice page says otherwise
  const LOOK = 'nv.look'; // localStorage: {wash, solid}, as the switches were left

  const root = document.documentElement;
  const body = document.body;
  const micbar = document.querySelector('.micbar');
  const tabbar = document.getElementById('tabbar');
  const scrim = document.getElementById('scrim');
  const where = matchMedia('(max-width: 999.98px) and (hover: none) and (pointer: coarse)');
  const two = matchMedia('(min-width: 640px)'); // two columns, as glass.css has it
  const contrast = matchMedia('(prefers-contrast: more)');
  const clear = matchMedia('(prefers-reduced-transparency: reduce)'); // Safari doesn't say: hence the switch
  const isOn = () => where.matches && !root.dataset.macWindow;

  let look = { wash: WASH, solid: false };
  try { look = { ...look, ...JSON.parse(localStorage.getItem(LOOK) || '{}') }; } catch (_) { /* as they are */ }

  const flag = (name, on) => (on ? root.setAttribute(name, '') : root.removeAttribute(name));
  const layer = (cls) => { const el = document.createElement('div'); el.className = cls; el.hidden = true; el.setAttribute('aria-hidden', 'true'); body.prepend(el); return el; };
  const scene = layer('scene');
  const edge = layer('edge'); // what the page fades into under the title
  const probe = layer('probe');
  probe.style.cssText = 'position:absolute;visibility:hidden;height:0;padding:env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left)';

  const whole = layer('whole'); // as tall as the largest page iOS has for the app (screen is the outer display's size on a phone that opens)
  whole.style.cssText = 'position:fixed;top:0;left:0;width:0;height:100vh;height:100lvh;visibility:hidden;pointer-events:none';

  const installed = () => navigator.standalone === true || matchMedia('(display-mode: standalone)').matches || matchMedia('(display-mode: fullscreen)').matches;
  // what the page is short of that largest page
  const lost = () => (installed() ? (whole.offsetHeight || 0) - window.innerHeight : 0);
  // how much of the screen's height a home-screen app is missing (iOS gives screen as if upright)
  function missing() {
    const { width: w, height: h } = screen;
    return installed() ? (window.innerWidth > window.innerHeight ? Math.min(w, h) : Math.max(w, h)) - window.innerHeight : 0;
  }

  // how tall 100 of a unit (vh, svh, dvh) is
  function tall(unit) { const d = document.createElement('i'); d.style.cssText = `position:absolute;visibility:hidden;height:100${unit}`; body.append(d); const y = Math.round(d.getBoundingClientRect().height * 10) / 10 || 0; d.remove(); return y; }

  // what the phone says about its screen, for the Voice page: what goes wrong on one can only be read there
  function numbers() {
    const cs = getComputedStyle(probe), vv = window.visualViewport || {}, px = (v) => Math.round(parseFloat(v) * 10) / 10 || 0;
    const b = body.getBoundingClientRect();
    return [`installed ${installed() ? 'yes' : 'no'}${navigator.standalone === undefined ? '' : ` (standalone ${navigator.standalone})`}`,
      `screen ${screen.width} x ${screen.height}`, `inner ${window.innerWidth} x ${window.innerHeight}`,
      `visual ${px(vv.width)} x ${px(vv.height)}, top ${px(vv.offsetTop)}`, `vh ${tall('vh')}, lvh ${tall('lvh')}, dvh ${tall('dvh')}, svh ${tall('svh')}`,
      `layout ${root.clientWidth} x ${root.clientHeight}, scrolled ${px(window.scrollY)}, put right ${healed} times`,
      `page ${px(b.width)} x ${px(b.height)}, top ${px(b.top)}`,
      `insets top ${px(cs.paddingTop)}, right ${px(cs.paddingRight)}, bottom ${px(cs.paddingBottom)}, left ${px(cs.paddingLeft)}`,
      `marks ${Object.keys(root.dataset).join(' ')}`, (navigator.userAgent.match(/OS [\d_]+|Version\/[\d.]+/g) || []).join(', ')].join('\n');
  }

  // the same as numbers only, to send to the Mac (POST /api/voice/screen, and screen-log.js at each transition)
  let off = null, offAt = 0; // how far down the screen the page starts, as a finger's two positions have it, and when
  document.addEventListener('touchstart', (ev) => { const f = ev.touches && ev.touches[0]; if (f) { off = Math.round(f.screenY - f.clientY); offAt = Date.now(); } }, { passive: true, capture: true });
  function readings() {
    const cs = getComputedStyle(probe), vv = window.visualViewport || {}, n = (v) => Math.round(parseFloat(v)) || 0;
    return { installed: installed() ? 1 : 0, turned: n(screen.orientation && screen.orientation.angle), screenW: screen.width, screenH: screen.height, innerW: window.innerWidth, innerH: window.innerHeight,
      visualW: n(vv.width), visualH: n(vv.height), visualTop: n(vv.offsetTop), pageTop: n(vv.pageTop), scrollY: n(window.scrollY), layoutW: root.clientWidth, layoutH: root.clientHeight, largeH: whole.offsetHeight || 0,
      bodyTop: n(body.getBoundingClientRect().top), bodyH: n(body.getBoundingClientRect().height), insetTop: n(cs.paddingTop), insetRight: n(cs.paddingRight), insetBottom: n(cs.paddingBottom), insetLeft: n(cs.paddingLeft),
      fingerTop: off === null ? -999 : off, repairs: healed, outerW: n(window.outerWidth), outerH: n(window.outerHeight), availW: n(screen.availWidth), availH: n(screen.availHeight), dpr: window.devicePixelRatio || 0,
      vh: tall('vh'), svh: tall('svh'), dvh: tall('dvh'), lost: n(lost()), missing: n(missing()), adrift: adrift() ? 1 : 0, short: root.hasAttribute('data-short') ? 1 : 0 };
  }

  function mark() {
    const on = isOn();
    flag('data-glass', on);
    flag('data-wash', on && look.wash);
    flag('data-solid', on && (look.solid || clear.matches || !(CSS.supports('backdrop-filter', 'blur(1px)') || CSS.supports('-webkit-backdrop-filter', 'blur(1px)'))));
    flag('data-more', on && contrast.matches);
    // Safari leaves a strip beside the page on some phones, and fills it with the page's plain colour
    flag('data-inset', on && !installed() && ![screen.width, screen.height].includes(window.innerWidth));
    scene.hidden = edge.hidden = probe.hidden = whole.hidden = !on;
    // a strip is a wide inset at one side only
    const cs = getComputedStyle(probe), some = (gap) => gap >= 20 && gap <= 100;
    if (!on) flag('data-adrift', false);
    // iOS's strip over an open phone's page, held upright (heal below)
    flag('data-high', on && two.matches && (parseFloat(cs.paddingTop) || 0) >= 70);
    flag('data-short', on && !adrift() && (some(lost()) || (some(missing()) && (parseFloat(cs.paddingTop) || 0) >= 40)));
    const l = parseFloat(cs.paddingLeft) || 0, r = parseFloat(cs.paddingRight) || 0;
    const strip = !on ? '' : r >= 60 && l < 20 ? 'right' : l >= 60 && r < 20 ? 'left' : '';
    if (strip) root.dataset.strip = strip; else delete root.dataset.strip;
    if (!on) { sheet(false); body.classList.remove('tabs-open', 'tight'); }
  }

  // ---- a home-screen app that iOS laid out wrong. On an iPhone that opens, turned from upright to its side, iOS can go on
  // keeping the upright status bar's 82 px free: the page starts that much inside the screen (scrollY and pageTop -82), with an
  // empty band there, and taps land beside what they hit. Writing the viewport tag anew makes iOS lay it out again.
  // https://bugs.webkit.org/show_bug.cgi?id=322083
  // The writing has a price: the page is 84 px narrower for a third of a second, and iOS can be left with a page 0 high, which
  // takes no taps (seen three times after a repair on a phone that was closed or being closed: make screen-log, Dec 27 2026
  // 20:44, 22:25, 22:31). So it is done only on an open phone at rest, and only when the page is seen to be off its place.
  // A root (documentElement) 82 px short of the page says nothing: it is always so upright, and after most turns to the side,
  // where the page stood at 0 and fingers hit what is drawn under them (the same log, 21:48:14 and 22:11:38, before a repair).
  const sized = () => window.innerWidth > 0 && window.innerHeight > 0;
  const unfolded = () => Math.min(window.outerWidth || 0, window.outerHeight || 0) >= 560;
  const outer = () => `${window.outerWidth || 0}x${window.outerHeight || 0}`; // the phone's own state: the page's strips don't change it
  const adrift = () => installed() && sized() && ((window.visualViewport && window.visualViewport.pageTop < -1) || window.scrollY < -1);
  const tag = document.querySelector('meta[name="viewport"]');
  // Android's page gets shorter with the keyboard, as asked for here. iOS (the one that knows navigator.standalone) isn't
  // asked: since Safari 27.3 it does it too, and once the keyboard is gone can leave the page short, over an empty bar
  // (make screen-log, Dec 27 2026: 517 of 951 with the keyboard, 23:41:27; still 871 without it, 23:41:21)
  if (tag && navigator.standalone === undefined) tag.content += ', interactive-widget=resizes-content';
  const HEAL = 'nv.repair'; // localStorage: 'no' on a device where it didn't help
  const STUCK = 'nv.stuck'; // sessionStorage: when the page was last loaded again for having no height
  const REST = 1200; // ms without a change of size: iOS is about a second about one
  let healed = 0, may = false, looking = 0; // once a launch and once a change, as the page moves when it is done
  let busy = false; // the tag is being written
  let fold = outer(), size = `${window.innerWidth}x${window.innerHeight}`;
  let helps = true;
  const hears = []; // screen-log.js, moves.js: a repair began ('heal'), and how it went
  const told = (what) => hears.forEach((f) => f(what));
  try { helps = localStorage.getItem(HEAL) !== 'no'; } catch (_) { /* tried again next time */ }
  // a finger is not where the page has it: one that came down at rest, as the page may be anywhere while the phone turns
  let sizedAt = Date.now(), mended = false; // the last change of size; a repair is done and no finger has tried it yet
  const beside = () => navigator.standalone === true && off !== null && offAt - sizedAt >= REST && Math.abs(off) >= 60 && Math.abs(off) <= 100;
  const useless = () => { told('heal-failed'); helps = false; try { localStorage.setItem(HEAL, 'no'); } catch (_) { /* for now only */ } };
  function heal() {
    if (down && adrift()) { check(); return; } // a page pulled down past its top is off its place too, until it is let go
    flag('data-adrift', isOn() && adrift()); // here, not in mark(): while the phone turns it is so for a moment
    if (!tag || !may || busy || !isOn() || document.hidden) return;
    if (!sized()) { stuck(); return; }
    if (!helps || !unfolded() || !(adrift() || beside())) return;
    if (document.activeElement?.matches?.('input, textarea')) return; // the keyboard moves the page too
    may = false; busy = true; healed += 1; off = null;
    told('heal');
    const as = tag.content, was = outer();
    tag.content = as.replace('viewport-fit=cover', 'viewport-fit=auto');
    setTimeout(() => {
      tag.content = as;
      setTimeout(() => {
        busy = false;
        mark(); settle();
        flag('data-adrift', isOn() && adrift());
        if (outer() !== was || !sized()) { // opened, closed or turned meanwhile: this says nothing, look again at rest
          fold = outer(); check(); told('heal-turned'); return;
        }
        if (adrift()) { useless(); return; }
        mended = true;
        told('heal-ok');
      }, REST);
    }, 50);
  }
  // iOS has the page at no height, though it is on screen: it takes no taps, and writing the tag again doesn't help (it was
  // tried: the log). Loaded again, once a minute at most
  let clicks = 0;
  function stuck() {
    told('stuck');
    const n = clicks;
    setTimeout(() => {
      if (sized() || document.hidden || busy || clicks !== n) return; // a click came: it takes taps after all
      try {
        if (Date.now() - Number(sessionStorage.getItem(STUCK) || 0) < 60_000) return;
        sessionStorage.setItem(STUCK, String(Date.now()));
      } catch (_) { return; }
      location.reload();
    }, 800);
  }
  // Until iOS has given it a height again, a tap finds nothing on the page, but its click still comes, to the root: it is
  // given to what is drawn there, what floats first
  const TAKES = 'button, a[href], input, textarea, select, summary, label, [role="button"], [role="option"]';
  const FLOATS = 'dialog[open], .undo, .more-menu, .agent-panel, .tabbar, .micbar, .topbar, .side-head';
  document.addEventListener('click', (ev) => {
    if (!ev.isTrusted || sized() || !isOn() || ![root, body].includes(ev.target)) return;
    const here = [...document.querySelectorAll(TAKES)].filter((el) => {
      const r = el.getBoundingClientRect(), s = getComputedStyle(el);
      return r.width && ev.clientX >= r.left && ev.clientX <= r.right && ev.clientY >= r.top && ev.clientY <= r.bottom
        && !el.disabled && s.visibility !== 'hidden' && s.pointerEvents !== 'none';
    });
    // what is drawn on top (an open sheet is over the tabs), then the innermost, or the later
    const over = (e) => { const f = e.closest(FLOATS); return !f ? -1 : f.matches('dialog') ? 1e9 : parseInt(getComputedStyle(f).zIndex, 10) || 0; };
    const el = here.sort((a, b) => over(a) - over(b)).pop();
    if (!el) return;
    if (el.matches('input, textarea, select')) el.focus();
    el.click();
  }, true);
  let down = 0; // fingers on the screen
  function check() { may = true; clearTimeout(looking); looking = setTimeout(heal, REST); }
  if (installed()) {
    window.addEventListener('resize', () => {
      const now = `${window.innerWidth}x${window.innerHeight}`;
      if (busy || (now === size && outer() === fold)) return; // the writing's own changes, or none
      size = now; fold = outer(); off = null; sizedAt = Date.now(); mended = false;
      check(); // again from the last change
    });
    document.addEventListener('visibilitychange', () => { if (!document.hidden && may) check(); });
    document.addEventListener('click', () => { clicks += 1; }, true);
    ['touchstart', 'touchend', 'touchcancel'].forEach((n) => document.addEventListener(n, (ev) => { down = ev.touches ? ev.touches.length : 0; }, { capture: true, passive: true }));
    document.addEventListener('touchstart', () => {
      if (!helps || busy) return;
      if (beside()) { if (mended) useless(); else check(); } // still beside after a repair: it doesn't help here
      mended = false;
    }, { passive: true });
    check();
  }

  // ---- what floats at the bottom of each column, so its last line can be scrolled clear of it
  let docked = '';
  function dock() {
    if (!isOn()) return;
    const H = body.clientHeight;
    const over = (el) => (el && getComputedStyle(el).display !== 'none' && el.offsetHeight ? H - el.getBoundingClientRect().top : 10);
    const tabs = root.dataset.strip ? 16 : over(tabbar), mic = over(micbar);
    const pair = two.matches && !!document.querySelector('.app > :is(.split, .agent-page)');
    const own = pair ? Math.max(16, mic) : Math.max(tabs, mic);
    if (docked === `${own} ${tabs}`) return;
    docked = `${own} ${tabs}`;
    root.style.setProperty('--dock', `${own}px`);
    root.style.setProperty('--dock-a', `${tabs}px`);
    if (!hold) restore(); // a conversation read to its end stays there
  }

  // ---- the reader's place: the block at the top of each column and how far into it, not a number of pixels, which means
  // another line once the text wraps anew. Only the reader's own scrolling moves it.
  const BLOCKS = '.md > *, .row, .turn, li.subagent, .card, .sitem, .ep';
  const places = new WeakMap(); // scroller -> {end, top, el, at, frac, gap}
  let hold = false, freed = 0, resting = 0;
  const scrollers = () => [...document.querySelectorAll('.app, .fcol, .preview, .agent-log, .panel-list')]
    .filter((s) => s.clientHeight && s.scrollHeight > s.clientHeight && getComputedStyle(s).overflowY === 'auto');
  const line = (s) => s.getBoundingClientRect().top + (parseFloat(getComputedStyle(s).paddingTop) || 0);
  // innermost blocks, in the order they are down the page
  const blocks = (s) => [...s.querySelectorAll(BLOCKS)].filter((el) => el.offsetHeight && !el.querySelector('.md'));

  function remember(s) {
    if (!isOn() || hold || !s.isConnected || !s.clientHeight) return;
    const list = blocks(s), y = line(s);
    let lo = 0, hi = list.length; // the first block that ends under the line
    while (lo < hi) { const mid = (lo + hi) >> 1; if (list[mid].getBoundingClientRect().bottom > y + 1) hi = mid; else lo = mid + 1; }
    const el = list[lo];
    const place = { end: s.matches('.agent-log') && s.scrollHeight - s.scrollTop - s.clientHeight < 60, top: s.scrollTop < 4, el, at: lo };
    if (el) { const r = el.getBoundingClientRect(); place.frac = Math.max(0, (y - r.top) / r.height); place.gap = Math.max(0, r.top - y); }
    places.set(s, place);
  }

  function restore() {
    for (const s of scrollers()) {
      const p = places.get(s);
      if (!p ? s.matches('.agent-log') : p.end) { s.scrollTop = s.scrollHeight; continue; }
      if (!p) continue;
      if (p.top) { s.scrollTop = 0; continue; }
      const el = p.el && p.el.isConnected ? p.el : blocks(s)[p.at]; // the page may have been drawn again since
      if (!el) continue;
      const r = el.getBoundingClientRect();
      s.scrollTop += r.top + p.frac * r.height - p.gap - line(s);
    }
  }

  // after the page got another size: hold the places until the scrolling it causes is over
  function settle() {
    if (!isOn()) return;
    hold = true;
    clearTimeout(resting);
    dock();
    restore();
    requestAnimationFrame(() => { dock(); restore(); });
    clearTimeout(freed);
    freed = setTimeout(() => { hold = false; }, 250);
  }

  document.addEventListener('scroll', (ev) => {
    if (hold || !isOn() || !(ev.target instanceof Element) || !ev.target.matches('.app, .fcol, .preview, .agent-log, .panel-list')) return;
    clearTimeout(resting);
    const s = ev.target;
    resting = setTimeout(() => remember(s), 100);
  }, { capture: true, passive: true });

  // ---- the sub-agents as a sheet (one column), the tabs folded into one button (little height)
  let opener = null; // the button that opened the sheet gets the focus back
  function sheet(open) {
    if (body.classList.contains('sheet') === open) return;
    body.classList.toggle('sheet', open);
    scrim.classList.toggle('open', open);
    if (open) { opener = document.activeElement; const head = document.querySelector('.panel-head'); if (head) head.focus({ preventScroll: true }); }
    else if (opener && opener.isConnected) opener.focus({ preventScroll: true });
  }
  scrim.addEventListener('click', () => sheet(false));
  document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') { sheet(false); body.classList.remove('tabs-open'); } });
  tabbar.addEventListener('click', (ev) => {
    if (!isOn()) return;
    const a = ev.target.closest('a');
    if (!a) return;
    if (!root.dataset.strip && getComputedStyle(tabbar).getPropertyValue('--mini').trim() === '1') { // folded: open it first
      ev.preventDefault();
      body.classList.add('tabs-open');
    } else body.classList.remove('tabs-open');
  });
  document.getElementById('app').addEventListener('pointerdown', () => body.classList.remove('tabs-open'));

  function set(name, on) {
    look[name] = on;
    try { localStorage.setItem(LOOK, JSON.stringify(look)); } catch (_) { /* for now only */ }
    mark();
  }

  mark();
  const changed = [];
  where.addEventListener('change', () => { mark(); changed.forEach((f) => f()); });
  two.addEventListener('change', () => { sheet(false); body.classList.remove('tabs-open'); });
  contrast.addEventListener('change', mark);
  clear.addEventListener('change', mark);
  window.addEventListener('resize', () => { mark(); settle(); });
  // iOS says how wide its strips are after it has resized the page, with no event of its own
  if (window.ResizeObserver) new ResizeObserver(() => { mark(); settle(); }).observe(probe, { box: 'border-box' });
  new MutationObserver(dock).observe(document.getElementById('app'), { childList: true });
  if (window.ResizeObserver) { const seen = new ResizeObserver(dock); seen.observe(micbar); seen.observe(tabbar); }

  return {
    get on() { return isOn(); },
    get two() { return isOn() && two.matches; },
    get look() { return { ...look }; },
    set, settle, sheet, dock, numbers, readings, installed,
    keep: remember, // app.js scrolled this one to where it was: that is the reader's place now
    drawn() { if (isOn()) { sheet(false); body.classList.remove('tabs-open'); dock(); } }, // another page
    onchange(f) { changed.push(f); },
    onheal(f) { hears.push(f); },
    get healing() { return busy; },
    // the most lines the text box shows: fewer when the keyboard leaves little of the page
    tallest() { return !body.classList.contains('tight') ? 132 : body.clientHeight < 270 ? 68 : 92; },
  };
})();
