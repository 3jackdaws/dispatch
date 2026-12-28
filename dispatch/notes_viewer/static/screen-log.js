/* A phone's screen, logged at each transition, to see what iOS does to a home-screen app on a phone that opens: launch,
 * opened, closed, turned, to the background and back, the keyboard up and down, and glass.js's repairs. Numbers and fixed names only (screen_log.py
 * refuses anything else); read with `make screen-log`. Only in an installed app on a touch screen. Nothing here runs on a
 * timer while nothing changes: an event is sampled a few times while iOS settles, then sent, and what couldn't be sent
 * waits in localStorage for the next event. A tap on or near the bars is logged too (where, what was there by a fixed name,
 * whether a click came of it), sent with the next event, or at once when no click came. The first finger after each event is
 * logged wherever it lands: how far the page is from where the screen has it. */
window.screenLog = (() => {
  'use strict';
  const KEEP = 'nv.screenLog'; // localStorage: the entries not sent yet
  const MAX = 80; // of them, the oldest go first
  const BATCH = 15;
  const AT = [300, 1200, 3000]; // ms after an event's first sample
  const CHANGES = ['resize', 'open', 'close', 'turn'];
  const URL = '/api/voice/screens';

  const root = document.documentElement;
  const glass = window.glass;
  if (!glass.installed() || !matchMedia('(hover: none) and (pointer: coarse)').matches || root.dataset.macWindow) return null;

  let queue = [];
  try { queue = JSON.parse(localStorage.getItem(KEEP) || '[]'); if (!Array.isArray(queue)) queue = []; } catch (_) { queue = []; }
  const save = () => { try { localStorage.setItem(KEEP, JSON.stringify(queue)); } catch (_) { /* until the page is closed */ } };

  const launch = [...crypto.getRandomValues(new Uint8Array(4))].map((b) => b.toString(16).padStart(2, '0')).join('');
  const num = (re) => { const m = re.exec(navigator.userAgent); return m ? parseFloat(m[1].replace('_', '.')) || 0 : 0; };
  const own = document.querySelector('script[src*="screen-log.js"]');
  const fixed = { ios: num(/OS (\d+_\d+)/), safari: num(/Version\/(\d+\.\d+)/), build: own ? Number((/v=(\d+)/.exec(own.src) || [])[1]) || 0 : 0 };

  let n = 0;
  let event = ''; // the one under way, when it began, and the state before it
  let began = 0;
  let before = '';
  let state = ''; // as last sampled
  let last = ''; // the last sample's numbers
  let timers = [];
  let feel = false; // no finger has come down since it began: where the first one does says whether the page is where it is drawn

  // a guess from the size (an open one is about as wide as it is tall, never narrower than this); the numbers say the rest
  function stateNow() {
    const w = window.innerWidth || window.outerWidth; // iOS can say 0
    const h = w === window.outerWidth ? window.outerHeight : window.innerHeight || window.outerHeight; // the keyboard can make the page shorter
    return `${Math.min(w, h) >= 560 ? 'open' : 'closed'} ${w > h ? 'landscape' : 'upright'}`;
  }

  // what a change of size was, from the states around it
  function changeOf(from, to) {
    const [fold, way] = from.split(' '), [fold2, way2] = to.split(' ');
    return !from || from === to ? 'resize' : fold !== fold2 ? (fold2 === 'open' ? 'open' : 'close') : way !== way2 ? 'turn' : 'resize';
  }

  const FIELD = 'textarea, input:not([type="checkbox"]):not([type="radio"])';
  const fieldNow = () => { const el = document.activeElement; return el && el.matches && el.matches(FIELD) ? el : null; };
  const marksNow = () => {
    const marks = Object.keys(root.dataset).filter((k) => k !== 'strip').map((k) => k.toLowerCase());
    if (root.dataset.strip) marks.push(`strip-${root.dataset.strip}`);
    const on = fieldNow();
    if (on) marks.push(on.id === 'prompt-text' ? 'in-prompt' : on.type === 'search' ? 'in-search' : 'in-other');
    if (document.body && document.body.classList.contains('kb')) marks.push('kb'); // the page is fitted to a keyboard
    return marks;
  };
  function put(entry, numbers) {
    queue.push({ launch, n: n++, t: Date.now(), after: 0, ...entry,
      numbers: { ...numbers, ...fixed, age: Math.min(99999, Math.round(performance.now())) } });
    queue = queue.slice(-MAX);
    save();
  }

  // name: an entry of its own, kept also when nothing changed; without it a later look at the event under way
  function sample(name = null) {
    const now = stateNow();
    const { fingerTop, ...numbers } = glass.readings();
    const marks = marksNow();
    const key = JSON.stringify([now, marks, numbers]);
    const was = state;
    state = now;
    if (!name && key === last) return;
    last = key;
    if (CHANGES.includes(event)) event = changeOf(before, now);
    put({ event: CHANGES.includes(name) || !name ? event : name, after: name ? 0 : Date.now() - began,
      before: name && !CHANGES.includes(name) ? was : before, state: now, marks }, { ...numbers, fingerTop });
  }

  function begin(name) {
    timers.forEach(clearTimeout);
    event = name;
    began = Date.now();
    before = state;
    sample(name);
    feel = true;
    timers = AT.map((ms) => setTimeout(safe(sample), ms));
    timers.push(setTimeout(send, AT.at(-1) + 200));
  }

  let sending = false;
  async function send(leaving = false) {
    if (sending) return;
    sending = true;
    try {
      while (queue.length) {
        const batch = queue.slice(0, BATCH);
        const res = await fetch(URL, { method: 'POST', credentials: 'same-origin', keepalive: leaving,
          headers: { 'Content-Type': 'application/json', 'X-Notes-Viewer': '1' }, body: JSON.stringify({ entries: batch }) });
        if (!res.ok && ![400, 413].includes(res.status)) break; // later; one it will never take is dropped
        queue = queue.filter((e) => !batch.includes(e));
        save();
      }
    } catch (_) { /* no network: with the next event */ }
    sending = false;
  }

  // ---- taps on or near the bars
  const KINDS = [['back', '#back, .side-head .icon-btn'], ['tab', '#tabbar a, #tabbar button'], ['action', '.actions *'], ['topbar', '.topbar, .side-head'],
    ['tabbar', '#tabbar'], ['composer', '.micbar'], ['scrim', '#scrim'], ['menu', '#menu'], ['panel', '.agent-panel'], ['toast', '.undo'], ['list', '.fcol'],
    ['page', '#app'], ['body', 'body'], ['root', 'html']];
  const kindOf = (el) => (el && el.closest ? (KINDS.find(([, q]) => el.closest(q)) || ['other'])[0] : 'none');
  const NEAR = 24; // px around a bar
  const shows = (el) => el.getClientRects().length > 0;
  const has = (el, x, y, by) => { const r = el.getBoundingClientRect(); return x >= r.left - by && x <= r.right + by && y >= r.top - by && y <= r.bottom + by; };
  const px = (v) => Math.max(-9999, Math.min(9999, Math.round(v) || 0));
  function first(f) {
    feel = false;
    put({ event: 'finger', after: Math.min(999999, Date.now() - began), before: '', state: stateNow(), marks: marksNow() },
      { ...glass.readings(), offX: px(f.screenX - f.clientX), offY: px(f.screenY - f.clientY) });
    setTimeout(send, 1000);
  }
  let tap = null;
  function tapped(clicked, cancelled = false) {
    const t = tap;
    if (!t) return;
    tap = null;
    clearTimeout(t.timer);
    const { fingerTop, ...numbers } = glass.readings();
    put({ event: 'tap', before: '', state: stateNow(), marks: marksNow(), tap: t.kinds },
      { ...numbers, fingerTop, ...t.numbers, click: clicked ? 1 : 0, cancelled: cancelled ? 1 : 0, went: location.hash !== t.hash ? 1 : 0 });
    if (!clicked || queue.length >= BATCH) send();
  }
  function touched(ev) {
    tapped(false); // the one before had no click
    const f = ev.touches[0], x = f.clientX, y = f.clientY;
    if (ev.touches.length > 1 || document.querySelector('dialog[open]') || ![...document.querySelectorAll('.topbar, .side-head, #tabbar')].some((el) => shows(el) && has(el, x, y, NEAR))) return;
    // want: the button that is drawn there; target: what the touch went to; hit: what a tap test finds there
    const want = [...document.querySelectorAll('#back, .side-head .icon-btn, #tabbar a, #tabbar button, .topbar .actions button')].find((el) => shows(el) && has(el, x, y, 0));
    tap = { hash: location.hash, kinds: { want: want ? kindOf(want) : 'none', target: kindOf(ev.target), hit: kindOf(document.elementFromPoint(x, y)) },
      numbers: { tapX: px(x), tapY: px(y), offX: px(f.screenX - x), offY: px(f.screenY - y), tapInnerH: px(window.innerHeight) } };
  }
  const ended = (cancelled) => { if (tap) tap.timer = setTimeout(safe(() => tapped(false, cancelled)), 700); };

  const safe = (f) => (...a) => { try { f(...a); } catch (_) { /* the log is never in the page's way */ } };
  window.addEventListener('resize', safe(() => {
    const typing = document.activeElement && document.activeElement.matches && document.activeElement.matches('input, textarea');
    if (typing && window.innerWidth === resized) return; // Android's keyboard
    resized = window.innerWidth;
    // the sizes a phone goes through while it is opened or turned are one event's
    if (CHANGES.includes(event) && Date.now() - began < AT[1]) sample(); else begin('resize');
  }));
  let resized = window.innerWidth;
  // ---- the keyboard: a text box got or lost the focus, or what is in sight changed its height while one has it
  let seen = 0;
  const keys = (name) => { if (event === name && Date.now() - began < AT[1]) sample(); else begin(name); };
  const vv = window.visualViewport;
  document.addEventListener('focusin', safe(() => { if (fieldNow()) { seen = vv ? vv.height : 0; keys('keys-up'); } }));
  document.addEventListener('focusout', safe((ev) => { if (ev.target.matches(FIELD)) setTimeout(safe(() => { if (!fieldNow()) keys('keys-down'); }), 0); }));
  if (vv) {
    vv.addEventListener('resize', safe(() => {
      const was = seen;
      seen = vv.height;
      if (fieldNow() && Math.abs(seen - was) > 40) keys(seen < was ? 'keys-up' : 'keys-down');
    }));
  }
  document.addEventListener('visibilitychange', safe(() => {
    if (document.hidden) { timers.forEach(clearTimeout); sample('background'); event = ''; send(true); } else begin('return');
  }));
  window.addEventListener('online', () => send());
  const quiet = { capture: true, passive: true };
  document.addEventListener('touchstart', safe((ev) => { if (feel) first(ev.touches[0]); touched(ev); }), quiet);
  document.addEventListener('touchmove', safe((ev) => { // a scroll, not a tap
    const f = ev.touches[0];
    if (tap && Math.hypot(f.clientX - tap.numbers.tapX, f.clientY - tap.numbers.tapY) > 12) tap = null;
  }), quiet);
  document.addEventListener('touchend', safe(() => ended(false)), quiet);
  document.addEventListener('touchcancel', safe(() => ended(true)), quiet);
  // after the click has done what it does (a page opens on hashchange, the address is new at once)
  document.addEventListener('click', () => { if (tap) setTimeout(safe(() => tapped(true)), 0); }, quiet);
  // a repair: when it starts, and what came of it
  glass.onheal(safe((what) => (what === 'heal' ? sample(what) : begin(what))));
  const [nav] = performance.getEntriesByType ? performance.getEntriesByType('navigation') : [];
  safe(begin)(nav && nav.type === 'reload' ? 'reload' : 'launch');
  return { changeOf };
})();
