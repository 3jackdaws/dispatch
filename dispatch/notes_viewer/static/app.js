/* Companion site: a hash-routed client for /api. No build step; marked, DOMPurify and highlight.js are vendored. The
 * sections are in a menu that slides over from the left; the app opens on the last one used (Agent the first time).
 *   #/files/[<enc folder>] the Artifacts tab's Files side: every file in that folder and the ones in it, newest first, beside a
 *                          wall of their previews (artifacts.js; on a phone the list alone)
 *   #/view/<enc file>      one file, beside that list where there is room: markdown, html (in a sandboxed frame), image, 3D model, pdf, text
 *   #/agent-files[/<enc file>]  the files the agents work on, outside the notes folder too (agent-files.js)
 *                          a file's address can end in ?line=<n>: it opens at that line
 *   #/agent                an agent's current Claude Code session only (agent.js draws it), refreshed while open, with a
 *                          text box to type to the agent and the Sub-agents panel: its sub-agents, and the dispatch work
 *                          workers. The notes agent's; on the Mac itself (body.on-mac, server.py) a picker has the rest
 *   #/agent/worker/<id>    one worker's transcript in place of the conversation, with a box for a follow-up
 *   #/voice                Dispatch: its service (start, stop, restart) and each endpoint's mute
 *   #/schedule             the Artifacts tab's other side: the timers, alarms and scheduled requests, counting down, each with a cancel button
 *   #/transcripts #/activity #/status #/settings #/settings/<group>
 *                          the desktop's tabs (desk.js), on the Mac itself only: Dispatch's records, controls and settings.
 *                          #/voice-input, #/endpoints and #/audio, from before Settings, go to their groups
 * Files and the Agent page are drawn at once from what the page keeps in memory (memory.js: pages seen before, and the
 * notes folder and the conversation preloaded when idle), then asked for again and redrawn only if they changed.
 * A page opened moves in (moves.js): route() says how, and the page's first drawing goes through enter().
 */
(() => {
  'use strict';

  const AV = window.agentView; // the Agent view (agent.js): one for the phone and the Mac
  const { h } = AV;
  const glass = window.glass; // the touch layout (glass.js): both columns are drawn, and glass.css shows one or two
  const onMac = document.body.classList.contains('on-mac'); // the server says so (server.py, _local)
  const memory = window.pageMemory.create(); // memory.js
  const moves = window.moves; // moves.js
  const app = document.getElementById('app');
  const titleEl = document.getElementById('title');
  const backBtn = document.getElementById('back');
  const actionsEl = document.getElementById('actions');
  const menu = document.getElementById('menu');
  const menuBtn = document.getElementById('menu-btn');
  const tabbar = document.getElementById('tabbar');
  const macTab = document.getElementById('mac-tab');
  const scrim = document.getElementById('scrim');
  const promptForm = document.getElementById('prompt');
  const promptText = document.getElementById('prompt-text');
  const promptSend = document.getElementById('prompt-send');
  const promptNote = document.getElementById('prompt-note');
  const topSearch = document.getElementById('search-q');

  const POLL_MS = 4000;
  const wide = matchMedia('(min-width: 1000px)'); // the menu is a sidebar, and a file opens beside its folder
  const PASS_RENEW_MS = 5 * 60_000; // an HTML note's pass is renewed this long before it runs out (server.py)
  // an HTML note runs in a sandbox with no allow-same-origin (server.py, NOTE_SANDBOX): no cookie, no storage, no /api
  const NOTE_SANDBOX = 'allow-scripts allow-forms allow-modals allow-popups allow-downloads';
  const SHOW_LAST = 150; // turns rendered at once in a session; earlier ones load on request
  const TEXT_LIMIT = 2_000_000;
  const FILE_ICON = { folder: 'folder', markdown: 'note', html: 'code', image: 'image', model: 'cube', audio: 'speaker', pdf: 'file', text: 'note', binary: 'file' };
  const LAST_SECTION = 'nv.section'; // localStorage: the section the app opens on
  const SECTION_HOME = { files: '#/files/', 'agent-files': '#/files/', view: '#/files/', search: '#/files/', agent: '#/agent', house: '#/agent', workers: '#/agent', voice: '#/voice', schedule: '#/schedule' };
  const LAST_SIDE = 'nv.side'; // localStorage: the side of the Artifacts tab used last, where the tab goes
  const DESK = window.deskView.SECTIONS; // the desktop's tabs, {section: title} (desk.js)
  for (const section of Object.keys(DESK)) SECTION_HOME[section] = `#/${section}`;

  let pollTimer = null;
  let levelTimer = null; // the Voice page's level bars (followLevels)
  let renderId = 0; // guards against an old async render finishing after a newer route
  let passTimer = null; // renews the pass of the HTML note on screen
  let passExpires = 0; // unix seconds
  let passRenew = null; // renews it now, if it is close to running out (set while an HTML note is open)
  let freshen = null; // brings the folder or file on screen up to what is in memory now (set by its page)

  // ---- small helpers -------------------------------------------------------------------------------------

  const enc = (s) => encodeURIComponent(s);
  const rawUrl = (p, download) => `/api/raw?path=${enc(p)}${download ? '&download=1' : ''}`;
  const baseName = (p) => p.split('/').filter(Boolean).pop() || 'Notes';
  const parentOf = (p) => p.split('/').filter(Boolean).slice(0, -1).join('/');

  function fmtSize(n) {
    if (n == null) return '';
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / 1048576).toFixed(1)} MB`;
  }

  function fmtWhen(x) {
    const d = typeof x === 'number' ? new Date(x * 1000) : new Date(x);
    const secs = (Date.now() - d.getTime()) / 1000;
    if (secs < 60) return 'just now';
    if (secs < 3600) return `${Math.floor(secs / 60)} min ago`;
    if (secs < 86400) return `${Math.floor(secs / 3600)} h ago`;
    return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) +
      ', ' + d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
  }

  function fmtClock(x) {
    const d = new Date(x);
    const sameDay = d.toDateString() === new Date().toDateString();
    return sameDay
      ? d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
      : d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  }

  // a relative link inside a document, resolved against the document's folder
  function resolveRel(dir, rel) {
    let decoded = rel;
    try { decoded = decodeURIComponent(rel); } catch (_) { /* keep as written */ }
    const out = dir ? dir.split('/').filter(Boolean) : [];
    for (const seg of decoded.split('/')) {
      if (seg === '' || seg === '.') continue;
      if (seg === '..') out.pop();
      else out.push(seg);
    }
    return out.join('/');
  }

  const isLocalRef = (s) => s && !/^[a-z][a-z0-9+.-]*:/i.test(s) && !s.startsWith('//') && !s.startsWith('#') && !s.startsWith('/');

  // ---- api -----------------------------------------------------------------------------------------------

  async function api(url, opts = {}) {
    const ask = () => fetch(url, { credentials: 'same-origin', ...opts });
    // a new service worker taking over ends what the old one was on: a read is asked for once more
    const res = await (opts.method ? ask() : ask().catch(() => new Promise((done) => { setTimeout(done, 500); }).then(ask)));
    if (res.status === 304) return res;
    if (res.status === 401) {
      memory.clear();
      agentFiles.clear();
      artifacts.clear();
      treeRead = null;
      throw Object.assign(new Error('Not authorised on this device. Open the link that includes ?token= once.'), { lost: true, status: 401 });
    }
    if (!res.ok) {
      let msg = `Error ${res.status}`;
      let ours = false; // the companion site's own answer, not a proxy's page
      try { msg = (await res.json()).error || msg; ours = true; } catch (_) { /* not json */ }
      // lost: what was asked for isn't there (any more). Any other failure leaves a saved copy on screen
      throw Object.assign(new Error(msg), { lost: ours && [403, 404].includes(res.status), status: res.status });
    }
    return res;
  }

  // ---- asked for and put in memory (memory.js) -----------------------------------------------------------------

  // the service worker's copy, as the network didn't answer (sw.js): it may be older than the one in memory
  const fromCache = (res) => res.headers.get('X-From-Cache') === '1';

  async function askList(path) {
    const at = memory.ask();
    let res;
    try {
      res = await api(`/api/list?path=${enc(path)}`);
    } catch (e) {
      if (e.lost) memory.dropList(path);
      throw e;
    }
    const data = await res.json();
    if (!fromCache(res) || !memory.list(path)) memory.putList(path, data, at);
    return memory.list(path);
  }

  async function askText(entry) {
    const at = memory.ask();
    const res = await api(rawUrl(entry.path));
    const text = await res.text();
    if (!fromCache(res)) memory.putText(entry.path, text, entry, at);
    else if (memory.text(entry.path) === null) memory.putText(entry.path, text, null, at);
  }

  async function askTree() {
    const at = memory.ask();
    const res = await api('/api/tree', { headers: memory.treeTag ? { 'If-None-Match': memory.treeTag } : {}, cache: 'no-store' });
    if (res.status !== 304) memory.putTree(await res.json(), at, res.headers.get('ETag'), fromCache(res));
  }

  // dir: an agent's directory, null for the notes agent
  async function askConv(dir) {
    const at = memory.ask();
    const { etag, data } = memory.conv(dir || '');
    const res = await api(`/api/agent${dir ? `?dir=${enc(dir)}` : ''}`, {
      headers: { ...(etag ? { 'If-None-Match': etag } : {}), ...(!dir && parseHash().section === 'agent' ? window.pushes.header() : {}) }, cache: 'no-store' });
    if (res.status === 304 || (data && fromCache(res))) return;
    memory.putConv(dir || '', await res.text(), res.headers.get('ETag'), at);
  }

  async function askAgents() {
    memory.putAgents((await (await api('/api/agents', { cache: 'no-store' })).json()).agents || []);
  }

  async function askWorkers() {
    const at = memory.ask();
    const dir = agentDir || '';
    const rows = (await (await api(`/api/voice/workers${dirQuery()}`, { cache: 'no-store' })).json()).workers || [];
    memory.putJobs(dir, rows, at);
    return memory.jobs(dir);
  }

  // When the page is idle, what the other pages will need: the notes folder (listings and texts; a 304 when nothing in it
  // changed), and the conversation while another section is open. Once after the first page, then when the app is come
  // back to, not on a timer.
  const PRELOAD_AGAIN_MS = 15_000;
  let preloaded = 0;
  function preload() {
    if (document.hidden || Date.now() - preloaded < PRELOAD_AGAIN_MS) return;
    preloaded = Date.now();
    const quiet = () => { /* it loads when it is opened */ };
    askTree().then(() => freshen && freshen()).catch(quiet);
    if (!voiceWas) askVoice().catch(quiet);
    if (!schedWas) askSched().catch(quiet);
    if (parseHash().section === 'agent') return;
    askConv(agentDir).catch(quiet);
    askWorkers().catch(quiet);
    if (onMac) askAgents().catch(quiet);
  }
  const whenIdle = (f) => (window.requestIdleCallback ? requestIdleCallback(f, { timeout: 2000 }) : setTimeout(f, 200));

  // ---- a finger that is down: what it came down on would be gone when it lifts, and no click comes of that. So a redraw
  // that the reader didn't ask for waits until the finger is up and its click is over ------------------------------
  const FINGER_MS = 3000; // it waits this long at most
  const held = new Map(); // name -> the redraw that waits
  let finger = null; // the timer that ends the waiting
  const lifted = () => {
    clearTimeout(finger);
    finger = null;
    const all = [...held.values()];
    held.clear();
    all.forEach((f) => f());
  };
  document.addEventListener('pointerdown', (ev) => {
    if (!ev.target.closest || !ev.target.closest('#app, .topbar')) return;
    clearTimeout(finger);
    finger = setTimeout(lifted, FINGER_MS);
  }, true);
  document.addEventListener('pointerup', () => { if (finger) { clearTimeout(finger); finger = setTimeout(lifted, 350); } }, true); // the click comes after
  document.addEventListener('pointercancel', () => { if (finger) lifted(); }, true); // it scrolls
  document.addEventListener('click', () => { if (finger) { clearTimeout(finger); finger = setTimeout(lifted, 0); } }, true);
  const wait = (name, redraw) => { if (finger) held.set(name, redraw); return !!finger; };

  // ---- the place on a page: kept as it is left, and put back when it is come back to -----------------------------
  // Come back to: with Back or Forward (the history's entry is marked), the app's own back button, the folders above, or
  // the menu and the tabs. A link to a note opens it at its top.

  const SCROLLERS = ['.fcol', '.preview', '.agent-log', '.panel-list']; // and the page itself
  const places = new Map(); // hash -> {at: [[scroller, scrollTop]], end, session}
  let visiting = { hash: '', back: false }; // the page being opened
  let camefrom = ''; // the conversation a file was opened from: its back button goes there
  let returning = null; // the hash a back button or a tab goes to
  let shown = null; // {hash, session, data}: the page on screen, and the conversation as it is drawn on it
  let touched = 0; // how often the reader scrolled, tapped or typed

  for (const type of ['wheel', 'touchstart', 'pointerdown', 'keydown']) {
    document.addEventListener(type, () => { touched += 1; }, { capture: true, passive: true });
  }
  document.addEventListener('click', (ev) => {
    const a = ev.target.closest && ev.target.closest('#menu a, #tabbar a, .crumbs a, .sides a, .backto');
    if (a) returning = a.getAttribute('href');
  }, true);
  const goBack = (hash) => { returning = hash; location.hash = hash; };

  const scrolls = () => [['', app.scrollTop], ...SCROLLERS.map((s) => [s, app.querySelector(s)]).filter(([, el]) => el)
    .map(([s, el]) => [s, el.scrollTop])];

  function scrollAll(at) {
    for (const [s, y] of at) {
      const el = s ? app.querySelector(s) : app;
      if (!el || (s === '.fcol' && (!y || sameList))) continue; // a hidden list has no place, and one still there keeps its own
      el.scrollTop = y;
      glass.keep(el);
    }
  }

  // a page is about to be opened: the place on the one on screen, and whether the new one is come back to
  function leave() {
    const from = visiting.hash;
    if (shown) places.set(shown.hash, { at: scrolls(), end: nearEnd(), session: shown.session, data: shown.data });
    const marked = !!(history.state && history.state.nv);
    visiting = { hash: location.hash, back: marked || returning === location.hash };
    if (from !== visiting.hash) window.viewer.shut(); // a picture open over the page that goes
    returning = null;
    if (/^#\/agent(\/|$)/.test(from)) camefrom = from;
    else if (from !== visiting.hash) camefrom = '';
    move = moves.shown() ? null
      : moves.kind(from, visiting.hash, { back: visiting.back, beside: glass.on ? glass.two : wide.matches, cols: glass.on ? glass.two : wide.matches });
    if (!marked) history.replaceState({ ...history.state, nv: 1 }, '');
  }

  // the first drawing of the page route() opens, moving in as route() said; a later one is just drawn. full: it fills the
  // page (an HTML note, a PDF). Resolves when it is drawn, or when another page was opened meanwhile and it isn't
  let move = null;
  function enter(draw, full = false) {
    const id = renderId;
    // to or from a page with no list beside it, there is no side of its own to fade
    const how = /note|cols/.test(move || '') && (full || app.classList.contains('full')) ? 'tab' : move;
    move = null;
    return moves.run(how, () => {
      if (id !== renderId) return;
      settle();
      app.classList.toggle('full', full);
      draw();
    });
  }

  // A conversation come back to: where it was left, or false when that was at its end and it has gone on since. data: what is
  // drawn now, or something that is the same as long as it is
  let putBack = -1; // how often the reader had touched the page when a place was last put back
  function backInTalk(session, data) {
    const was = visiting.back && places.get(visiting.hash);
    if (!was || was.session !== session || (was.end && was.data !== data)) return false;
    scrollAll(was.at);
    const n = putBack = touched, id = renderId;
    const once = () => { if (n === touched && id === renderId) scrollAll(was.at); };
    requestAnimationFrame(() => requestAnimationFrame(once)); // near its end it can't go there before the message box has its room
    return true;
  }

  // a folder or a file was just drawn: at its top, or where it was left. Images above it move it as they load
  function arrived() {
    const was = visiting.back && places.get(visiting.hash);
    shown = { hash: visiting.hash };
    if (!was) { app.scrollTop = 0; return; }
    scrollAll(was.at);
    const n = touched, id = renderId;
    for (const img of app.querySelectorAll('.md img')) {
      if (!img.complete) img.addEventListener('load', () => { if (n === touched && id === renderId) scrollAll(was.at); }, { once: true });
    }
  }

  // draws the page on screen again, with its place and the folds that were open
  function redrawn(draw) {
    const at = scrolls();
    const name = (d) => { const s = d.querySelector('summary'); return s ? s.textContent.replace(/ · \d+$/, '') : ''; };
    const open = new Map([...app.querySelectorAll('details')].map((d) => [name(d), d.open]));
    draw();
    for (const d of app.querySelectorAll('details')) if (open.has(name(d))) d.open = open.get(name(d));
    scrollAll(at);
  }

  // ---- chrome: title, back button, actions, and the menu's current section ------------------------------

  // What is around the page (its title, back button and buttons, the message box) changes together with what is in it: route()
  // begins a page, and until its first drawing (settle) only the tab lights up. Changed at once, the page still on screen
  // would jump while the new one is on its way.
  let opening = null; // {was: the tab shown, mode, chrome}

  function setChrome(chrome) {
    markTab(chrome.tab || null);
    if (!opening) { dress(chrome); return; }
    opening.chrome = chrome;
    backBtn.onclick = chrome.back ? () => goBack(chrome.back) : null; // a second tap goes on from the page that comes
  }

  function settle() {
    if (!opening) return;
    const { mode, chrome } = opening;
    opening = null;
    if (mode) applyMode(...mode);
    if (chrome) dress(chrome);
    drawHud();
  }

  function markTab(tab) {
    for (const a of [...menu.querySelectorAll('a'), ...tabbar.querySelectorAll('a')]) {
      a.classList.toggle('on', a.dataset.tab === tab);
      if (a.dataset.tab === tab) a.setAttribute('aria-current', 'page');
      else a.removeAttribute('aria-current');
    }
  }

  // page: what the window is called, when that isn't the title
  function dress({ title, back = null, actions = [], tab = null, page = title }) {
    titleEl.textContent = title;
    document.title = page === 'Dispatch' ? 'Dispatch' : `${page} - Dispatch`;
    document.body.classList.toggle('artifacts', tab === 'artifacts');
    if (back) {
      backBtn.hidden = false;
      backBtn.onclick = () => goBack(back);
    } else {
      backBtn.hidden = true;
      backBtn.onclick = null;
    }
    document.body.classList.toggle('has-back', !!back); // a section's own page has the large title, as the phone's apps
    actionsEl.replaceChildren(...actions.filter(Boolean)); // an action may be null (the picker, off the Mac)
  }

  // ---- the menu: slides over from the left; a tap outside it, a swipe to the left or Escape closes it -------

  const menuOpen = () => menu.classList.contains('open');

  function openMenu() {
    if (menuOpen()) return;
    menu.classList.add('open');
    scrim.classList.add('open');
    menuBtn.setAttribute('aria-expanded', 'true');
    macTab.setAttribute('aria-expanded', 'true');
    (menu.querySelector('a.on') || menu.querySelector('a')).focus();
  }

  function closeMenu(refocus = true) {
    if (!menuOpen()) return;
    const inside = menu.contains(document.activeElement);
    menu.classList.remove('open', 'dragging');
    menu.style.transform = '';
    scrim.classList.remove('open');
    menuBtn.setAttribute('aria-expanded', 'false');
    macTab.setAttribute('aria-expanded', 'false');
    if (refocus && inside) (menuBtn.offsetParent ? menuBtn : macTab).focus();
  }

  menuBtn.addEventListener('click', () => (menuOpen() ? closeMenu() : openMenu()));
  macTab.addEventListener('click', () => (menuOpen() ? closeMenu() : openMenu())); // the tab bar's, for the Mac's tabs
  scrim.addEventListener('click', () => closeMenu());
  // a link closes it, also one to the section already shown (no hashchange then)
  menu.addEventListener('click', (ev) => { if (ev.target.closest('a')) closeMenu(); });
  document.addEventListener('keydown', (ev) => {
    if (!menuOpen()) return;
    if (ev.key === 'Escape') {
      ev.preventDefault();
      closeMenu();
    } else if (ev.key === 'Tab') { // focus stays in the menu while it is open
      const links = [...menu.querySelectorAll('a')].filter((a) => a.offsetParent !== null); // not the Mac's, elsewhere
      const at = links.indexOf(document.activeElement);
      if (ev.shiftKey && at <= 0) { ev.preventDefault(); links[links.length - 1].focus(); }
      else if (!ev.shiftKey && (at === -1 || at === links.length - 1)) { ev.preventDefault(); links[0].focus(); }
    }
  });

  // the menu follows a finger dragging it to the left, and closes if it went far enough
  let swipe = null; // {x, y, dx, sideways: null until the drag's direction is known}
  const swipeStart = (ev) => {
    if (!menuOpen() || ev.touches.length !== 1) return;
    swipe = { x: ev.touches[0].clientX, y: ev.touches[0].clientY, dx: 0, sideways: null };
  };
  const swipeMove = (ev) => {
    if (!swipe) return;
    const dx = ev.touches[0].clientX - swipe.x, dy = ev.touches[0].clientY - swipe.y;
    if (swipe.sideways === null && Math.hypot(dx, dy) > 8) swipe.sideways = Math.abs(dx) > Math.abs(dy);
    if (!swipe.sideways) return;
    swipe.dx = Math.min(0, dx);
    menu.classList.add('dragging');
    menu.style.transform = `translateX(${swipe.dx}px)`;
  };
  const swipeEnd = () => {
    if (!swipe) return;
    const far = swipe.sideways && swipe.dx < -Math.min(80, menu.offsetWidth / 3);
    swipe = null;
    menu.classList.remove('dragging');
    menu.style.transform = '';
    if (far) closeMenu();
  };
  for (const el of [menu, scrim]) {
    el.addEventListener('touchstart', swipeStart, { passive: true });
    el.addEventListener('touchmove', swipeMove, { passive: true });
    el.addEventListener('touchend', swipeEnd);
    el.addEventListener('touchcancel', swipeEnd);
  }

  // the section the app opens on next time (the home-screen icon opens / with no hash)
  function rememberSection(section) {
    try { localStorage.setItem(LAST_SECTION, SECTION_HOME[section] || SECTION_HOME.files); } catch (_) { /* private mode */ }
  }

  function lastSection() {
    let s = null;
    try { s = localStorage.getItem(LAST_SECTION); } catch (_) { /* private mode */ }
    if (s && window.deskView.movedTo(s.slice(2))) s = '#/settings'; // kept before there was Settings
    const mine = Object.values(SECTION_HOME).includes(s) && (onMac || !DESK[s.slice(2)]);
    return mine ? s : SECTION_HOME.agent;
  }

  function showError(msg) {
    settle();
    app.classList.remove('full');
    app.replaceChildren(h('div', { class: 'center' }, h('p', null, msg)));
  }

  // what scrolls the conversation: the page, or on a wide screen the Agent page's own column (beside its panel)
  function scroller() {
    const log = app.querySelector(':scope > .agent-page > .agent-log');
    return log && getComputedStyle(log).overflowY === 'auto' ? log : app;
  }
  const nearEnd = () => { const s = scroller(); return s.scrollHeight - s.scrollTop - s.clientHeight < 160; };
  const toEnd = () => { const s = scroller(); s.scrollTop = s.scrollHeight; };

  function stopPolling() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = null;
    clearInterval(levelTimer);
    levelTimer = null;
    clearTimeout(passTimer);
    passTimer = null;
    passRenew = null;
  }

  // ---- the message box as a HUD: a status row over the text well (ready, listening or working, with the step it is
  // on and the earlier ones folded), and the words being said to the agent in the well itself, as they are heard
  const hudBar = document.getElementById('hud-bar');
  const promptLive = document.getElementById('prompt-live');
  let hud = { said: null, listen: null, work: null, ready: null, names: {}, held: false, unseen: null };
  let hudTimer = null; // ticks the working time

  function drawHud() {
    if (opening) return; // with the page (settle)
    let parts = null;
    if (hud.listen) {
      const where = hud.names[hud.listen] || hud.listen;
      parts = [levelWave(hud.listen), h('b', null, 'Listening'), where ? h('span', { class: 'sep' }) : null,
        where ? h('span', null, `${where} mic`) : null];
    } else if (hud.work && !hud.held) {
      const w = hud.work;
      parts = [h('span', { class: 'spin' }), h('b', null, `${w.name} is working`),
        w.since ? h('span', { class: 'muted' }, AV.elapsed(Date.now() - w.since)) : null];
      const line = AV.stepLine(w.calls);
      if (line) parts.push(h('span', { class: 'sep' }), line);
    } else if (hud.held) { // the agent has a question open: what is sent waits for it
      parts = [h('span', { class: 'need-dot' }), h('span', null, hud.unseen ? 'Prompts held' : 'Prompts are held until you answer')];
    } else if (hud.ready) {
      parts = [h('span', { class: 'dot ok' }), h('span', null, hud.ready)];
    }
    if (parts && hud.unseen) parts.push(h('button', { type: 'button', class: 'ask-link', onclick: hud.unseen }, 'Show question'));
    hudBar.hidden = !parts;
    if (parts) hudBar.replaceChildren(...parts);
    document.body.classList.toggle('hud-on', !!parts);
    const said = hud.said && (hud.said.text || hud.said.partial) ? hud.said : null;
    promptLive.hidden = !said;
    promptForm.classList.toggle('dictating', !!said);
    if (said) {
      promptLive.replaceChildren(said.text, said.text && said.partial ? ' ' : '',
        h('span', { class: 'partial' }, said.partial), h('span', { class: 'caret' }));
    }
    heardSend.show(said, hud.dropped);
    clearInterval(hudTimer);
    hudTimer = hud.work && hud.work.since && !hud.held ? setInterval(drawHud, 1000) : null;
  }

  // the round button while the box shows another endpoint's words: it sends them from there (heard-send.js)
  let heardNote = ''; // what it said over the box
  const heardSend = window.heardSend.button({
    el: document.getElementById('heard-send'), form: promptForm, mic: onMac ? null : document.getElementById('phone-mic'), own: onMac ? '' : 'phone',
    name: (eid) => hud.names[eid] || eid,
    send: ({ endpoint, listen }) => voiceControl(`/api/voice/send-heard${onMac && hud.dir ? `?dir=${enc(hud.dir)}` : ''}`, { endpoint, listen }),
    note: (text, error) => {
      if (!text && promptNote.textContent !== heardNote) return; // another's line by now
      heardNote = text;
      setPromptNote(text, error);
    },
  });

  function resetHud() {
    heardSend.reset();
    contextUse.show(null);
    hud = { said: null, listen: null, work: null, ready: null, names: hud.names, held: false, unseen: null };
    drawHud();
  }

  // what's being said to the agent shown: in the message box's well where there is a text box, else as a speech
  // bubble after its conversation (as the web UI shows it). An agent wake starts it, stopping without sending drops
  // it; once sent, it becomes a pending message in the conversation
  let liveSrc = null;

  function stopLive() {
    if (liveSrc) liveSrc.close();
    liveSrc = null;
  }

  function startLive(turn, isMine, hooks) {
    stopLive();
    const bubble = turn.querySelector('.bubble');
    const live = window.heardSend.tracker(isMine, onMac ? '' : 'phone'); // what is being said now, and on which endpoints
    const dropped = (listen) => { live.drop(listen); render(); };
    const render = () => {
      const d = live.shown();
      const show = !!d;
      const inBox = document.body.classList.contains('can-type');
      hud.said = inBox && show ? d : null;
      hud.listen = live.endpoint();
      hud.dropped = dropped;
      drawHud();
      if (show && !inBox) {
        bubble.replaceChildren(d.text + (d.text && d.partial ? ' ' : ''), h('span', { class: 'partial' }, d.partial));
      }
      const nearBottom = nearEnd();
      turn.hidden = !show || inBox;
      if (show && nearBottom) toEnd();
    };
    liveSrc = new EventSource('/api/voice/events');
    liveSrc.onmessage = (m) => {
      let ev;
      try { ev = JSON.parse(m.data); } catch (_) { return; }
      if (ev.event === 'command' && isMine(ev.directory)) hooks.command(); // said to the session itself: not a prompt
      const now = live.take(ev);
      if (!now) return;
      if (now.submitted) hooks.submitted(now.submitted);
      render();
    };
    liveSrc.onerror = () => { live.clear(); render(); }; // it opens again by itself, and then says what is being said
  }

  function liveTurn() {
    return h('div', { class: 'turn user live-turn', hidden: true }, h('div', { class: 'bubble' }));
  }

  // ---- folders -------------------------------------------------------------------------------------------

  // the folders down to this one, each a link but the last, which is where you are
  function crumbs(path) {
    const parts = path.split('/').filter(Boolean);
    const here = (label) => h('b', { 'aria-current': 'page' }, label);
    const nodes = [parts.length ? h('a', { href: '#/files/' }, 'Notes') : here('Notes')];
    let acc = '';
    parts.forEach((p, i) => {
      acc = acc ? `${acc}/${p}` : p;
      nodes.push(h('span', { class: 'sep' }, AV.icon('right')),
        i === parts.length - 1 ? here(p) : h('a', { href: `#/files/${enc(acc)}` }, p));
    });
    return h('nav', { class: 'crumbs', 'aria-label': 'Folders' }, ...nodes);
  }

  // ---- the Artifacts tab (artifacts.js): a list of files beside a wall of their previews, where the one chosen opens. On a
  // phone the list alone, with today's files as previews. On a touch screen both columns are always drawn (glass.css)
  const arts = window.artifacts;
  let listed = arts.ALL; // the list that was open last: a file opens beside it
  const both = () => glass.on || wide.matches;

  // What a place holds now ({items, key}), or null while the folder hasn't been read. key: the same while it is
  let treeRead = null; // the ETag of the listings, {tag}
  function listOf(place) {
    if (place.agents ? !agentFiles.kept() : !(treeRead && memory.list(place.path))) return null;
    const agents = agentFiles.kept(), items = arts.itemsOf(place, memory.list, agents && agents.files);
    const dirs = (place.path ? memory.list(place.path).entries : (memory.list('') || { entries: [] }).entries).filter((e) => e.type === 'dir').map((e) => e.path);
    return { items, inside: !!agents && !agents.outside, key: JSON.stringify([place.href, dirs, new Date().toDateString(), items.map((e) => [e.key, e.title, e.at])]) };
  }

  // the listings of every folder, without the notes' texts: those come when the page is idle (preload)
  async function askListings() {
    const at = memory.ask(), known = treeRead && treeRead.tag && memory.list('');
    const res = await api('/api/tree?texts=0', { headers: known ? { 'If-None-Match': treeRead.tag } : {}, cache: 'no-store' });
    if (res.status === 304) return;
    const was = memory.treeTag;
    memory.putTree({ ...await res.json(), texts: {} }, at, null, fromCache(res));
    memory.treeTag = was; // the whole folder's own
    treeRead = { tag: res.headers.get('ETag') };
  }

  // Everything a place is made of, asked for again. What fails is thrown only when it leaves nothing to show
  const AGENTS_MS = 400; // the agents' files are waited for this long, then they join the list
  function askPlace(place) {
    const agents = place.agents || !place.path ? agentFiles.ask() : Promise.resolve();
    const late = new Promise((done) => { setTimeout(done, AGENTS_MS); });
    const notes = askListings().catch((e) => { if (!memory.list(place.path || '') || e.lost) throw e; });
    const first = place.agents ? Promise.all([agents, notes.catch(() => { /* only their titles */ })])
      : Promise.all([notes, place.path ? askList(place.path).catch((e) => { if (e.lost || !memory.list(place.path)) throw e; }) : null,
        Promise.race([agents.catch(() => { /* out of reach */ }), late])]);
    const rest = place.agents ? first : Promise.all([first, agents.catch(() => { /* as above */ })]);
    first.catch(() => { /* whoever waits for it says so */ });
    rest.catch(() => { /* as above */ });
    return { first, rest };
  }

  // a folder in another one has its name over the list, and a way back; the folders above are the row's own
  const isDeep = (place) => !!place.path && place.path.includes('/');
  const listChrome = (place) => (isDeep(place) ? { title: baseName(place.path), back: `#/files/${enc(parentOf(place.path))}` } : { title: 'Artifacts' });
  const lens = (cls = '') => h('a', { class: `gbtn lens ${cls}`, href: '#/search/', 'aria-label': 'Search', onclick: () => {
    // iOS brings the keyboard only for a field focused in the tap itself: this one holds it until the search page has its own
    const t = h('input', { class: 'sr', 'aria-hidden': 'true', tabindex: '-1', style: 'font-size:16px' });
    document.body.append(t);
    t.focus({ preventScroll: true });
    setTimeout(() => t.remove(), 1500);
  } }, AV.icon('search'));

  const INSIDE = 'Only files in the notes folder: the others open only on the Mac itself, as set there.';
  const nothing = (place) => h('p', { class: 'none' }, place.agents ? 'Nothing here yet. What your agents make for you to look at shows here.' : 'Nothing here yet.');
  // over the rows: the switch (one column: the top bar has it where there are two), the folders
  function listParts(place, list, open, today) {
    return [artifacts.sides('in-page'), artifacts.chips(place), isDeep(place) ? crumbs(place.path) : null,
      list && place.agents && list.inside ? h('p', { class: 'muted small lede' }, INSIDE) : null, artifacts.subfolders(place),
      !list ? h('p', { class: 'none' }, 'Loading…') : list.items.length ? artifacts.rows(place, list.items, open, today) : artifacts.subfolders(place) ? null : nothing(place)].filter(Boolean);
  }

  // Both columns: the list, with open marked in it, and right beside it. The list on screen stays as it is, where it is,
  // while it is the same one
  let sameList = false;
  function stage(place, open, right) {
    const list = listOf(place), key = list ? list.key : `${place.href} …`;
    const old = app.querySelector(':scope > .split'), col = old && old.querySelector(':scope > .fcol');
    const head = listChrome(place), from = open && !!camefrom;
    const side = h('div', { class: `side-head${head.back && !from ? ' in' : ''}` }, head.back && !from ? h('button', { type: 'button', class: 'icon-btn', 'aria-label': 'Back',
      onclick: () => goBack(head.back) }, '‹') : null, h('h1', null, head.title));
    sameList = !!col && col.dataset.key === key;
    if (sameList) {
      old.className = `split ${open ? 'at-note' : 'at-list'}`;
      old.querySelector(':scope > .side-head').replaceWith(side);
      old.querySelector(':scope > .preview').replaceWith(right);
      for (const a of col.querySelectorAll('.row.file')) {
        const on = a.dataset.key === open;
        a.classList.toggle('on', on);
        if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
      }
    } else {
      const fresh = h('aside', { class: 'fcol', 'data-dir': place.href, 'data-key': key, 'aria-label': 'Files' }, listParts(place, list, open, glass.on ? 'both' : 'rows'));
      const y = col && col.dataset.dir === place.href ? col.scrollTop : 0;
      app.replaceChildren(h('div', { class: `split ${open ? 'at-note' : 'at-list'}` }, side, fresh, right));
      fresh.scrollTop = y;
    }
    artifacts.settle(app);
    artifacts.spread();
    const on = open && app.querySelector('.fcol .row.on');
    if (on) {
      const box = app.querySelector('.fcol'), a = on.getBoundingClientRect(), b = box.getBoundingClientRect(), top = b.top + 110, end = b.bottom - 90;
      if (a.height && a.top < top) box.scrollTop -= top - a.top; else if (a.height && a.bottom > end) box.scrollTop += a.bottom - end;
    }
  }

  // The list beside an open file, brought up to date
  function refreshSide() {
    const split = app.querySelector(':scope > .split'), right = split && split.querySelector(':scope > .preview');
    if (!right || !split.classList.contains('at-note')) return;
    const col = split.querySelector(':scope > .fcol'), list = listOf(listed), on = col.querySelector('.row.on');
    if (!list || col.dataset.key === list.key) return;
    const again = () => {
      if (!col.isConnected) return;
      const y = col.scrollTop, open = openKey || (on && on.dataset.key);
      col.dataset.key = list.key;
      col.dataset.dir = listed.href;
      col.replaceChildren(...listParts(listed, list, open, glass.on ? 'both' : 'rows'));
      col.scrollTop = y;
      artifacts.settle(app);
      const row = !on && col.querySelector('.row.on');
      if (row && row.offsetHeight) row.scrollIntoView({ block: 'nearest' });
    };
    if (!wait('side', again)) again();
  }

  // A file is about to be shown. key: its item's (artifacts.js). own: the list it is in when the one open last hasn't got it
  let openKey = null;
  function beginFile(key, own, id) {
    openKey = key;
    const list = listOf(listed);
    if (!list || !list.items.some((e) => e.key === key)) listed = own;
    if (!both()) return;
    const asked = askPlace(listed), now = () => { if (id === renderId) refreshSide(); };
    asked.first.then(now, now);
    asked.rest.then(now, now);
  }
  const backTo = () => (camefrom ? { href: camefrom, label: 'Conversation' } : { href: listed.href, label: 'All previews' });

  // Puts an open file's view on the page: beside the list, or alone on a phone. page: it fills the room there is (an HTML
  // note, a PDF), and has a button for the list's too. name: said over one that doesn't say its own
  function placeFile(view, { page = false, name = '' } = {}) {
    if (!both()) { app.replaceChildren(view); return; }
    stage(listed, openKey, h('div', { class: `preview${page ? ' framed' : ''}` }, artifacts.paneBar(backTo(), { name, wider: page }), view));
  }

  // what is around an open file: on a touch screen the top bar has its name and way back for one column; for two they are
  // over the list and the file (glass.css)
  function fileChrome(title, links = []) {
    if (glass.on) return { title, back: backTo().href, tab: 'artifacts', actions: [lens('two-only'), links.length ? moreMenu(links) : null] };
    if (wide.matches) return { ...(camefrom ? { title: 'Artifacts' } : listChrome(listed)), page: title, tab: 'artifacts', actions: links };
    return { title, back: backTo().href, tab: 'artifacts', actions: links };
  }

  async function renderFiles(place, id) {
    listed = place;
    openKey = null;
    setChrome({ ...listChrome(place), tab: 'artifacts', actions: [wide.matches ? null : lens()] });
    let on = null; // the key of what is on screen
    const put = (list) => {
      const at = app.contains(document.activeElement) ? document.activeElement.getAttribute('href') : null;
      if (both()) stage(place, null, h('div', { class: 'preview wall-pane' }, list.items.length ? artifacts.wall(place, list.items) : h('p', { class: 'none' }, 'No files yet.')));
      else { app.replaceChildren(h('div', { class: 'column' }, listParts(place, list, null, 'cards'))); artifacts.settle(app); }
      const same = at && !app.contains(document.activeElement) && [...app.querySelectorAll('a')].find((a) => a.getAttribute('href') === at);
      if (same) same.focus({ preventScroll: true });
    };
    const show = async () => {
      const list = listOf(place);
      if (id !== renderId || !list || list.key === on) return;
      const first = on === null;
      on = list.key;
      if (first) { await enter(() => { put(list); arrived(); }); return; }
      const again = () => redrawn(() => put(list));
      if (!wait('list', again)) again();
    };
    const asked = askPlace(place);
    await show(); // what there is already
    try {
      await asked.first;
    } catch (e) {
      if (on === null || e.lost) throw e;
    }
    if (on === null && !listOf(place) && memory.list(place.path || '')) treeRead = { tag: null }; // only some of it can be had
    await show();
    asked.rest.then(show, () => { /* said already, or it stays as it is */ });
    if (id === renderId) freshen = show;
  }

  // ---- search: a box in the top bar on a wide screen, at the top of the notes folder on a phone; what it finds is
  // a list of rows as a folder's, each with the line it was found on (/api/search) --------------------------------
  let searchShow = null; // draws what a query finds, while the search page is open
  let searchTimer = null;

  function searchFor(q) {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      if (searchShow) {
        history.replaceState(history.state, '', `#/search/${enc(q)}`);
        shown = null; // another page's place now
        searchShow(q);
      } else if (q.trim()) location.hash = `#/search/${enc(q)}`;
    }, 200);
  }

  function searchBox(q) {
    return h('form', { class: 'search', role: 'search', onsubmit: (ev) => ev.preventDefault() },
      AV.icon('search'),
      h('input', {
        type: 'search', value: q, placeholder: 'Search notes', 'aria-label': 'Search notes', enterkeyhint: 'search',
        oninput: (ev) => searchFor(ev.target.value),
      }));
  }

  async function renderSearch(q, id) {
    setChrome({ title: 'Search', back: listed.href, tab: 'artifacts' });
    const results = h('div', { class: 'results' });
    const box = wide.matches ? null : searchBox(q); // on a wide screen, the top bar's is the box
    await enter(() => {
      app.replaceChildren(h('div', { class: 'column' }, box, results));
      if (box) box.querySelector('input').focus();
    });
    if (id !== renderId) return;
    if (document.activeElement !== topSearch) topSearch.value = q;
    let asked = 0;
    searchShow = async (text) => {
      const n = ++asked;
      if (!text.trim()) {
        results.replaceChildren(h('p', { class: 'muted small' }, 'Names, titles and what notes say.'));
        return;
      }
      const data = await (await api(`/api/search?q=${enc(text)}`)).json();
      if (id !== renderId || n !== asked) return;
      results.replaceChildren(data.results.length
        ? h('div', { class: 'list' }, data.results.map((e) => artifacts.row({ ...arts.itemsOf(arts.ALL, () => ({ entries: [{ ...e, type: 'file' }] }))[0], match: e.match })))
        : h('p', { class: 'muted small' }, `Nothing has “${text.trim()}”.`));
    };
    await searchShow(q);
  }

  // ---- one file ------------------------------------------------------------------------------------------

  // A picture: its room is left before it has loaded, when the folder's listing says how large it is; one that fails, or
  // doesn't come, is asked for again; and a tap (or Enter) opens it full screen (viewer.js), unless it is a link
  const PICTURE_AGAIN_MS = [600, 4000]; // after the first and the second failure
  const PICTURE_SLOW_MS = 45_000;

  function picture(img, path) {
    if (path != null) {
      const entry = (memory.list(parentOf(path)) || { entries: [] }).entries.find((e) => e.path === path);
      if (entry && entry.width && !img.hasAttribute('width') && !img.hasAttribute('height')) {
        img.setAttribute('width', entry.width);
        img.setAttribute('height', entry.height);
      }
      let tries = 0;
      const again = (ms) => setTimeout(() => {
        if (img.isConnected && !(img.complete && img.naturalWidth)) img.src = `${rawUrl(path)}&again=${++tries}`;
      }, ms);
      img.addEventListener('error', () => { if (tries < PICTURE_AGAIN_MS.length) again(PICTURE_AGAIN_MS[tries]); });
      const slow = setTimeout(() => { if (!tries && !img.complete) again(0); }, PICTURE_SLOW_MS);
      img.addEventListener('load', () => clearTimeout(slow));
      img.setAttribute('src', rawUrl(path));
    }
    if (img.closest('a')) return;
    img.setAttribute('data-opens', '');
    img.setAttribute('role', 'button');
    img.setAttribute('tabindex', '0');
    img.setAttribute('aria-haspopup', 'dialog');
    if (!img.alt) img.setAttribute('aria-label', 'Picture');
    const open = () => window.viewer.open(img, [...app.querySelectorAll('[data-opens]')]);
    img.addEventListener('click', open);
    img.addEventListener('keydown', (ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); open(); } });
  }

  function renderMarkdown(text, dir, opens = false) {
    const html = DOMPurify.sanitize(marked.parse(text, { gfm: true, breaks: false }));
    const inert = document.createElement('template'); // nothing in it loads: a picture's own address isn't the site's
    inert.innerHTML = html;
    const local = new Map(); // picture -> its path in the notes folder
    for (const img of inert.content.querySelectorAll('img')) {
      const src = img.getAttribute('src');
      if (!isLocalRef(src)) continue;
      local.set(img, resolveRel(dir, src.split('#')[0]));
      img.removeAttribute('src');
    }
    const body = h('div', { class: 'md' });
    const pictures = [...inert.content.querySelectorAll('img')];
    body.append(inert.content);
    for (const img of pictures) {
      if (opens) picture(img, local.get(img));
      else if (local.has(img)) img.setAttribute('src', rawUrl(local.get(img)));
    }
    for (const a of body.querySelectorAll('a[href]')) {
      const href = a.getAttribute('href');
      if (/^#(?!\/)/.test(href)) {
        a.addEventListener('click', (ev) => {
          ev.preventDefault();
          const target = document.getElementById(decodeURIComponent(href.slice(1)));
          if (target) target.scrollIntoView();
        });
      } else if (isLocalRef(href)) {
        const [p] = href.split('#');
        a.setAttribute('href', `#/view/${enc(resolveRel(dir, p))}`);
      } else agentFiles.siteLink(a);
    }
    for (const el of body.querySelectorAll('pre code')) {
      try { hljs.highlightElement(el); } catch (_) { /* leave it plain */ }
    }
    return body;
  }

  // An HTML note's pass runs out after 12 hours (server.py). A fresh one goes into the frame before then: on a timer,
  // and when the phone wakes, since timers pause in the background. If a pass has run out anyway, the frame says so.
  function watchPass(frame, path, pass, id) {
    const renew = async () => {
      if (id !== renderId || !frame.isConnected) return;
      try {
        const next = await (await api(`/api/pass?path=${enc(path)}`)).json();
        if (id !== renderId) return;
        frame.src = next.url;
        schedule(next.expires);
      } catch (_) { /* the frame shows its notice; reopening the note gets a new pass */ }
    };
    const schedule = (expires) => {
      clearTimeout(passTimer);
      passExpires = expires;
      passTimer = setTimeout(renew, Math.max(0, expires * 1000 - Date.now() - PASS_RENEW_MS));
    };
    passRenew = () => { if (passExpires * 1000 - Date.now() < PASS_RENEW_MS) renew(); };
    schedule(pass.expires);
  }

  // Raw and Download (and a note's headings) behind one button, on a touch screen
  function moreMenu(links) {
    const contents = h('button', { type: 'button', hidden: true, onclick: () => {
      const at = app.querySelector('.outline.below details');
      if (at) { at.open = true; at.scrollIntoView({ behavior: 'smooth', block: 'start' }); }
    } }, 'On this page');
    const list = h('div', { class: 'more-menu' }, contents, ...links.map((a) => { a.className = ''; return a; }));
    const btn = h('button', { type: 'button', class: 'gbtn', 'aria-label': 'More', 'aria-expanded': 'false', onclick: () => {
      contents.hidden = !app.querySelector('.outline.below details');
      btn.setAttribute('aria-expanded', String(box.classList.toggle('open')));
    } }, AV.icon('more'));
    const box = h('div', { class: 'overflow' }, btn, list);
    return box;
  }
  document.addEventListener('click', (ev) => closeMore(ev.target));
  document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') closeMore(null); });
  function closeMore(at) {
    const box = actionsEl.querySelector('.overflow.open');
    if (!box || (at && at.closest('.gbtn') && box.contains(at))) return;
    box.classList.remove('open');
    box.querySelector('.gbtn').setAttribute('aria-expanded', 'false');
  }

  const passes = new Map(); // an HTML note -> its last pass, {url, expires}, used again while it has long to run
  const livePass = (path) => {
    const pass = passes.get(path);
    return pass && pass.expires * 1000 - Date.now() > 2 * PASS_RENEW_MS ? pass : null;
  };
  const filePath = (entry) => h('div', { class: 'file-path' }, h('span', null, entry.path),
    h('span', null, [`Edited ${fmtWhen(entry.mtime)}`, entry.size != null ? fmtSize(entry.size) : null].filter(Boolean).join(' · ')));

  async function renderFile(path, id, line = 0) {
    const parent = parentOf(path);
    const name = baseName(path);
    beginFile(`n ${path}`, arts.folder(parent), id);
    let on = null; // what is on screen: {listing, entry, text}

    const find = (listing) => listing && listing.entries.find((e) => e.path === path);
    const tooLarge = (entry) => entry.size != null && entry.size > TEXT_LIMIT;
    const isText = (entry) => ['markdown', 'text'].includes(entry.kind) && !tooLarge(entry);
    const gone = () => {
      on = null;
      app.classList.remove('full');
      setChrome(fileChrome(name));
      showError('That file is not in the notes folder any more.');
    };

    // the page, from its listing, and its text or pass
    const draw = (listing, entry, text, pass) => {
      const first = !on;
      on = { listing, entry, text };
      const actions = [
        entry.kind === 'model' ? null : h('a', { class: 'btn', href: pass ? pass.url : rawUrl(path), target: '_blank', rel: 'noopener' }, 'Raw'),
        h('a', { class: 'btn', href: rawUrl(path, true) }, 'Download'),
      ].filter(Boolean);
      setChrome(fileChrome(entry.title || name, actions));
      const full = !both() && (entry.kind === 'html' || entry.kind === 'pdf');
      const put = () => { paint(listing, entry, text, pass); if (first) arrived(); if (first && line && text !== null && !visiting.back) agentFiles.toLine(text, line); };
      if (first) return enter(put, full);
      app.classList.toggle('full', full);
      put();
    };

    const paint = (listing, entry, text, pass) => {
      const show = (view) => placeFile(view);
      if (entry.kind === 'html') {
        const frame = h('iframe', { class: 'fill', src: pass.url, title: name, sandbox: NOTE_SANDBOX });
        placeFile(frame, { page: true, name: entry.title || name });
        watchPass(frame, path, pass, id);
      } else if (entry.kind === 'image') {
        const img = h('img', { class: 'image-view', alt: name });
        show(h('div', { class: 'column' }, img));
        picture(img, path);
      } else if (entry.kind === 'audio') {
        show(h('div', { class: 'column' }, filePath(entry), agentFiles.player({ ...entry, note: path })));
      } else if (entry.kind === 'model') {
        show(h('div', { class: 'column wide' }, filePath(entry), agentFiles.model({ ...entry, note: path })));
      } else if (entry.kind === 'pdf') {
        placeFile(h('iframe', { class: 'fill', src: rawUrl(path), title: name }), { page: true, name: entry.title || name });
      } else if (!isText(entry)) {
        show(h('div', { class: 'center' },
          h('p', null, entry.kind === 'binary' ? 'This file type cannot be shown here.' : 'This file is too large to show here.'),
          h('a', { class: 'btn primary', href: rawUrl(path, true) }, `Download ${fmtSize(entry.size)}`)));
      } else if (entry.kind === 'markdown') {
        // the title is in the top bar; where it is and when it changed, here
        const body = renderMarkdown(text, parent, true);
        const note = h('div', { class: 'column reader' }, filePath(entry), body);
        if (wide.matches) show(h('div', { class: 'with-outline' }, note, noteSide(body, path, id)));
        else { note.append(noteSide(body, path, id, true)); show(note); }
      } else {
        show(agentFiles.codeView(text, name));
      }
    };

    // draws the file as listing has it, or brings what is on screen up to it
    const bring = async (listing) => {
      const entry = find(listing);
      if (!entry) return gone();
      if (entry.type === 'dir') { location.hash = `#/files/${enc(path)}`; return; }
      if (isText(entry) && !memory.fresh(entry)) {
        try {
          await askText(entry);
        } catch (e) {
          if (id === renderId && e.status === 404 && e.lost) return gone();
          if (!on || e.lost) throw e;
        }
      }
      // an HTML note opens under a pass for its folder (server.py), so its relative links work in the frame and in Raw
      let pass = null;
      if (entry.kind === 'html' && !(on && on.entry.kind === 'html')) {
        pass = livePass(path) || await (await api(`/api/pass?path=${enc(path)}`)).json();
        passes.set(path, pass);
      }
      if (id !== renderId) return;
      const text = isText(entry) ? memory.text(path) : null;
      const other = entry.kind === 'model' && on && on.entry.mtime !== entry.mtime; // made again since
      if (on && !other && on.entry.kind === entry.kind && on.text === text && isText(on.entry) === isText(entry)) {
        if (on.listing === listing) return;
        on = { listing, entry, text };
        const again = () => {
          refreshSide();
          const line = app.querySelector('.file-path');
          if (line) line.replaceWith(filePath(entry));
        };
        if (!wait('list', again)) again();
      } else if (on) {
        const again = () => redrawn(() => draw(listing, entry, text, pass));
        if (!wait('note', again)) again();
      }
      else await draw(listing, entry, text, pass);
    };

    // the saved copy, when all of it is there
    const saved = memory.list(parent);
    const asked = askList(parent);
    asked.catch(() => { /* below */ });
    const was = find(saved);
    if (was && was.type === 'file' && (was.kind !== 'html' || livePass(path)) && (!isText(was) || memory.text(path) !== null)) {
      await draw(saved, was, isText(was) ? memory.text(path) : null, was.kind === 'html' ? livePass(path) : null);
    }
    let listing;
    try {
      listing = await asked;
    } catch (e) {
      if (id === renderId && on && e.status === 404 && e.lost) return gone(); // its folder is gone
      if (!on || e.lost) throw e;
    }
    if (id !== renderId) return;
    if (listing) await bring(listing);
    if (id !== renderId) return;
    freshen = () => {
      const now = memory.list(parent);
      if (id !== renderId) return;
      if (now) { refreshSide(); bring(now).catch(() => { /* it stays as it is */ }); }
      else gone();
    };
  }

  // Beside a note on a wide screen: its headings, the one being read marked, and the notes that link to it; on a phone
  // (below) under the note, the headings folded away until opened
  const backlinks = new Map(); // note -> the notes that link to it, as last read
  function noteSide(body, path, id, below = false) {
    const heads = [...body.querySelectorAll('h1, h2, h3')];
    const links = heads.map((el, i) => {
      if (!el.id) el.id = `h-${i}`;
      return h('a', {
        href: '#', class: `lv${el.tagName[1]}`,
        onclick: (ev) => { ev.preventDefault(); el.scrollIntoView({ behavior: 'smooth', block: 'start' }); },
      }, el.textContent);
    });
    const linked = h('div', { class: 'linked' });
    const side = h('aside', { class: below ? 'outline below' : 'outline' },
      links.length < 2 ? null
        : below ? h('details', null, h('summary', { class: 'ohead' }, `On this page · ${links.length}`), h('nav', null, links))
        : [h('p', { class: 'ohead' }, 'On this page'), h('nav', null, links)],
      linked);
    if (links.length > 1 && !below) {
      const seen = new Set();
      const spy = new IntersectionObserver((list) => {
        for (const e of list) (e.isIntersecting ? seen.add(e.target) : seen.delete(e.target));
        const first = heads.find((el) => seen.has(el));
        if (first) links.forEach((a, i) => a.classList.toggle('on', heads[i] === first));
      }, { root: side.closest('.preview') || null, rootMargin: '0px 0px -70% 0px' });
      heads.forEach((el) => spy.observe(el));
      requestAnimationFrame(() => links[0].classList.add('on'));
    }
    const showLinks = (notes) => linked.replaceChildren(...(notes.length ? [h('p', { class: 'ohead' }, 'Linked from'),
      ...notes.map((n) => h('a', { class: 'blink', href: `#/view/${enc(n.path)}` },
        h('b', null, n.title || n.name), h('span', null, n.match)))] : []));
    if (backlinks.has(path)) showLinks(backlinks.get(path)); // the last ones, until they are read again
    api(`/api/backlinks?path=${enc(path)}`).then((r) => r.json()).then((data) => {
      const notes = data.notes || [];
      const same = JSON.stringify(notes) === JSON.stringify(backlinks.get(path) || []);
      backlinks.set(path, notes);
      if (id === renderId && !same) showLinks(notes);
    }).catch(() => { /* no backlinks shown */ });
    return side;
  }

  // ---- agent: one agent's conversation (agent.js draws it) ---------------------------------------------------

  // The agent shown: null for the notes agent; on the Mac, the directory of another one picked (kept for next time)
  const AGENT_PICK = 'nv.agentDir';
  let agentDir = null;
  if (onMac) { try { agentDir = localStorage.getItem(AGENT_PICK) || null; } catch (_) { /* the notes agent */ } }
  const dirQuery = () => (agentDir ? `?dir=${enc(agentDir)}` : '');

  // what agent.js needs to draw a turn here: files (agent-files.js, talk) draws a reply, with the paths in it that open; a
  // worker's report links to its transcript (in the agent's conversation)
  const turnOpts = (opened, files, workerLink = (wid) => `#/agent/worker/${enc(wid)}`) =>
    ({ markdown: files.markdown, clock: fmtClock, opened, workerLink });

  // An agent's folder, with its name in Settings when that says more: "Sonnet (~/notes)"
  function agentLabel(a) {
    const folder = a.directory.replace(/ \[agent=[^\]]+\]$/, '').replace(/^\/Users\/[^/]+/, '~');
    return a.title && a.title !== folder.split('/').pop() ? `${a.title} (${folder})` : folder;
  }

  // The picker in the top bar, on the Mac when there is more than the notes agent: the agent: wake phrases' folders
  function agentPicker(list, changed) {
    if (!onMac || list.length < 2) return null;
    const here = agentDir || list.find((a) => a.notes).directory;
    return h('select', {
      class: 'pick agent-pick', 'aria-label': 'Which agent',
      onchange: (e) => {
        const a = list.find((x) => x.directory === e.target.value);
        agentDir = a && !a.notes ? a.directory : null;
        try { localStorage.setItem(AGENT_PICK, agentDir || ''); } catch (_) { /* not remembered */ }
        changed();
      },
    }, list.map((a) => h('option', { value: a.directory, selected: a.directory === here || null },
      agentLabel(a))));
  }

  // the status pill in the top bar, as the desktop's: no session yet, working… or waiting
  function agentPill(data) {
    if ((data.asks || []).some((a) => !a.worker)) return h('span', { class: 'pill agent-pill need' }, 'needs you');
    const text = !data.session ? (data.reason || 'no session yet') : data.busy ? 'working…' : 'ready';
    return h('span', { class: `pill agent-pill${data.busy ? ' bad' : data.session ? ' ok' : ''}` }, text);
  }

  // The cards for what the agent and its workers ask (static/asks.js), under the conversation, and "Show question" in the message
  // box's status row while there is one that is out of view. again: reads the page's data anew, after an answer
  function askCards(id, again) {
    const node = h('div', { class: 'chat asks' });
    const nearby = new IntersectionObserver((list) => {
      if (id !== renderId) return nearby.disconnect();
      const out = node.childElementCount > 0 && !list[list.length - 1].isIntersecting;
      hud.unseen = out ? () => node.firstElementChild.scrollIntoView({ block: 'center', behavior: 'smooth' }) : null;
      drawHud();
    }, { rootMargin: '0px 0px -120px 0px' });
    nearby.observe(node);
    const opts = {
      icon: AV.icon, gone: again, grew: (card) => card.scrollIntoView({ block: 'nearest' }),
      send: (aid, given) => voiceControl(`/api/voice/asks/${enc(aid)}${dirQuery()}`, given),
    };
    return { node, show: (asks) => { window.asks.show(node, asks, opts); if (!asks.length && hud.unseen) { hud.unseen = null; drawHud(); } } };
  }

  // What was sent to an agent and isn't in its transcript yet (agent.js, stillWaiting)
  const SENT = 'nv.sent'; // sessionStorage: {directory: {waiting, used}}
  const sentBy = new Map();
  function sentTo(dir) {
    if (sentBy.has(dir)) return sentBy.get(dir);
    let kept = {};
    try { kept = JSON.parse(sessionStorage.getItem(SENT) || '{}')[dir] || {}; } catch (_) { /* none */ }
    const s = { waiting: kept.waiting || [], used: new Map(kept.used || []) };
    s.keep = () => {
      const all = [...sentBy].filter(([, x]) => x.waiting.length).map(([d, x]) => [d, { waiting: x.waiting, used: [...x.used] }]);
      try { if (all.length) sessionStorage.setItem(SENT, JSON.stringify(Object.fromEntries(all))); else sessionStorage.removeItem(SENT); } catch (_) { /* while the page is open */ }
    };
    sentBy.set(dir, s);
    return s;
  }

  // An agent's conversation: only its current session (/api/agent; Dispatch says which it is, so no other session can be
  // opened), refreshed while open, with the Sub-agents panel (under it on a phone, beside it on a wide screen) and a
  // text box to type to the agent. The notes agent's, or on the Mac the one picked.
  async function renderAgent(id) {
    setChrome({ title: 'Agent', tab: 'agent' });
    const dir = agentDir;
    const conv = memory.conv(dir || '');
    const files = agentFiles.talk();
    const asked = askConv(dir); // beside the list of agents, as the one picked is known
    asked.catch(() => { /* refresh says so */ });
    let agents = [];
    if (onMac) {
      const listed = askAgents().catch(() => { /* the ones there were */ });
      if (!memory.agents) await listed;
      if (id !== renderId) return;
      agents = memory.agents || [];
      if (dir && memory.agents && !agents.some((a) => a.directory === dir)) { // it is no agent any more
        agentDir = null;
        return renderAgent(id);
      }
      listed.then(() => { // the list as it is now, when the saved one was used
        if (id !== renderId || !memory.agents || memory.agents === agents) return;
        agents = memory.agents;
        if (dir && !agents.some((a) => a.directory === dir)) { agentDir = null; route(); return; }
        meet();
        if (last) draw(last);
      });
    }
    const picker = () => agentPicker(agents, () => route());
    let where = '', named = null, who = 'notes'; // the agent's folder, its entry in the list, and its name
    const screen = h('div', { class: 'agent-where', hidden: true });
    const meet = () => {
      where = dir || (agents.find((a) => a.notes) || {}).directory || '';
      hud.dir = where; // whose conversation it is, for the Send button (heard-send.js)
      named = agents.find((a) => a.directory === where);
      who = where ? where.replace(/\/+$/, '').split('/').pop() : 'notes';
      if (!onMac) return;
      hud.ready = named && named.wake ? `Ready · say “${named.wake}”, or type` : 'Ready · type, or say its wake phrase';
      drawHud();
      screen.hidden = !(named && named.name);
      if (!screen.hidden) screen.replaceChildren(h('code', { title: 'Run this in a terminal to watch or take over; ctrl-a d leaves it running' }, `screen -r ${named.name}`));
    };
    meet();
    api('/api/voice/status', { cache: 'no-store' }).then((r) => r.json()).then((s) => {
      hud.names = Object.fromEntries((s.endpoints || []).map((e) => [e.id, e.name]));
    }).catch(() => { /* the endpoint's id stands for its name */ });
    const box = h('div', { class: 'chat' });
    const live = liveTurn();
    const cards = askCards(id, () => { refresh(); quickPoll(); });
    const heldBox = h('div', { class: 'chat asks' }); // under the cards: the prompts that wait for the answer
    const panel = agentPanel(id);
    // on a wide screen, a bar over the conversation: whose it is, its state, its folder and screen, and the picker
    const ctx = h('div', { class: 'agent-ctx' });
    const drawCtx = (data) => ctx.replaceChildren(...[h('b', {}, who), agentPill(data), h('span', { class: 'grow' }),
      where ? h('code', {}, where.replace(/^\/Users\/[^/]+/, '~')) : null,
      named && named.name ? h('span', { title: 'Run screen -r with this in a terminal to watch or take over' }, `screen ${named.name}`) : null,
      picker()].filter(Boolean));
    const page = h('div', { class: 'agent-page' }, h('div', { class: 'agent-log' }, ctx, screen, box, cards.node, heldBox, live), panel.node);
    let placed = false; // it goes on the page with its conversation, not before
    const put = () => {
      placed = true;
      return enter(() => {
        shown = null; // until the conversation is drawn
        app.replaceChildren(page);
        show();
      });
    };
    let last = null; // the conversation as it is drawn
    conv.showing = conv.showing || SHOW_LAST;

    // A prompt sent to the notes agent shows in its conversation at once, as pending: a typed one when it is sent, a
    // spoken one when it is submitted. draw drops it once the transcript has it (a user turn after the ones there were
    // when it was sent), or after a while if the transcript never does.
    const sent = sentTo(dir || ''); // kept while another page is shown, and when the page is loaded again
    const addPending = (text) => {
      const p = AV.sentNow(text, last, Date.now());
      sent.waiting.push(p);
      sent.keep();
      if (last) draw(last);
      return p;
    };
    const dropPending = (p) => {
      sent.waiting = sent.waiting.filter((x) => x !== p);
      sent.keep();
      if (last) draw(last);
    };
    // the ones data has are done with -> whether there were any
    const settleSent = (data) => {
      const n = sent.waiting.length;
      if (!n) return false;
      sent.waiting = AV.stillWaiting(sent.waiting, sent.used, data, Date.now());
      sent.keep();
      return sent.waiting.length !== n;
    };
    const onSubmitted = (text) => {
      addPending(text);
      toEnd();
      quickPoll();
    };

    // after a prompt, the conversation is read each second for a while (not every POLL_MS), so the transcript's turn
    // and the reply show at once
    let quickTimer = null;
    let quickUntil = 0;
    const quickPoll = () => {
      quickUntil = Date.now() + 15_000;
      if (quickTimer) return;
      quickTimer = setInterval(() => {
        if (id !== renderId || Date.now() > quickUntil) {
          clearInterval(quickTimer);
          quickTimer = null;
          return;
        }
        refresh();
      }, 1000);
    };

    // the bubble for what's being dictated to the agent shown
    startLive(live, (dir) => (where ? AV.sameDir(dir, where) : /(^|\/)notes\/?$/.test(dir)), {
      submitted: onSubmitted,
      command: () => { refresh(); quickPoll(); }, // a session command moved on: its plate shows at once
    });

    const draw = (data) => {
      if (id !== renderId) return;
      const { opened } = conv;
      if (wide.matches) drawCtx(data);
      contextUse.show(data.context);
      setChrome({ title: 'Agent', tab: 'agent', actions: wide.matches ? [] : [picker(), agentPill(data), glass.on ? panel.button : null] });
      const turns = data.turns;
      settleSent(data);
      const start = Math.max(0, turns.length - conv.showing);
      const nodes = [];
      const since = start > 0 && turns[start].time ? Date.parse(turns[start].time) / 1000 : 0;
      const commands = (data.commands || []).filter((c) => c.at >= since);
      if (start > 0) {
        nodes.push(h('button', { class: 'btn more', onclick: () => { conv.showing += SHOW_LAST; draw(last); } },
          `Show ${Math.min(start, SHOW_LAST)} earlier`));
      }
      for (const x of AV.withCommands(turns.slice(start), commands)) {
        nodes.push(x.command ? AV.commandNode(x.command, turnOpts(opened, files), hud.names[x.command.endpoint] || '')
          : AV.turnNode(x.turn, turnOpts(opened, files)));
      }
      const asks = data.asks || [];
      hud.held = asks.some((a) => !a.worker);
      cards.show(asks);
      heldBox.replaceChildren(...(hud.held ? AV.heldNodes(data.held || [], sent.waiting) : []));
      if (!hud.held) for (const p of sent.waiting) nodes.push(h('div', { class: 'turn user pending' }, h('div', { class: 'bubble' }, p.text)));
      if (data.busy && !hud.held) nodes.push(h('div', { class: 'working' }, h('span', { class: 'spin' }), 'Working…'));
      // the message box's status row: how long since the last prompt, and the steps since
      const lastUser = turns.map((t) => t.role === 'user' && !t.report).lastIndexOf(true);
      hud.work = data.busy ? {
        name: who,
        since: lastUser >= 0 && turns[lastUser].time ? Date.parse(turns[lastUser].time) : null,
        calls: turns.slice(lastUser + 1).flatMap((t) => (t.role === 'assistant' && t.calls) || []),
      } : null;
      drawHud();
      if (!turns.length && !sent.waiting.length && !commands.length) {
        nodes.push(h('p', { class: 'muted empty' }, 'Nothing yet: say the agent\'s wake phrase, a request, then the submit word, or type below.'));
      }
      agentFiles.redraw(box, nodes);
      panel.subagents(data.subagents || []);
    };

    // the same conversation, with other paths in it that open
    const again = () => {
      if (wait('conversation', again)) return;
      const nearBottom = nearEnd();
      draw(last);
      if (nearBottom) toEnd();
    };

    // the conversation in memory, if it isn't the one on screen
    const show = () => {
      const { data } = conv;
      if (data && data === last && settleSent(data)) { if (!wait('conversation', () => draw(last))) draw(last); return; } // one never came
      if (!data || data === last || (last && wait('conversation', show))) return;
      const from = last;
      const nearBottom = nearEnd();
      draw(data);
      last = data;
      shown = { hash: visiting.hash, session: data.session, data };
      if (from) {
        if (nearBottom || from.session !== data.session) toEnd(); // a new session: start at its end
        return;
      }
      // at its end, or where it was left if it is come back to
      if (!backInTalk(data.session, data)) toEnd();
    };

    const refresh = async (asking = null) => { // asking: the answer already on its way
      if (!asking && document.hidden) return;
      try {
        await (asking || askConv(dir));
      } catch (e) { // a saved copy stays, unless this device isn't let in any more
        if (id === renderId && (!last || e.status === 401)) { last = null; shown = null; placed = false; showError(e.message); }
        return;
      }
      if (id !== renderId) return;
      const others = await files.update(conv.data); // the paths in it that open, before it is drawn
      if (id !== renderId) return;
      if (others && last && last === conv.data) again();
      if (placed) show();
      else await put(); // the first answer, or one after it failed
    };

    let begun = false;
    const start = () => { // what the page does while it is open
      if (begun) return;
      begun = true;
      pollTimer = setInterval(() => {
        refresh();
        panel.workers();
      }, POLL_MS);
      levelTimer = followLevels(id); // the status row's level bars, while it listens
      setupPrompt(id, where, quickPoll, (text) => {
        // shown as it is sent; the returned function takes it back if the send fails
        const p = addPending(text);
        toEnd();
        return () => dropPending(p);
      }, panel.show);
    };

    if (conv.data) await put(); // the saved copy
    if (id !== renderId) return;
    if (last) start();
    await refresh(asked);
    if (id === renderId) start();
  }

  // ---- the text box: typed to the notes agent as if it came by voice from the phone (POST /api/voice/prompt) ----
  // It goes to the agent's current session, the one on screen; Dispatch picks the agent and checks the phone endpoint
  // may use it. The reply shows in the conversation, and is heard on the phone as a voice prompt's is. On the Mac it goes
  // as Dispatch's own page sent it (POST /api/voice/desk-prompt, from the Mac's endpoint), to the agent shown.

  let promptFor = null; // {id, sent, pending, url, workers}: the conversation on screen, the notes agent's or a worker's
  let sending = false;

  function setPromptNote(nodes, error = false) {
    const kids = [].concat(nodes || []);
    promptNote.replaceChildren(...kids);
    promptNote.hidden = !kids.length;
    promptNote.classList.toggle('error', error);
  }

  // the round button in the pill is the microphone until there is text (has-text hides it), then the send arrow
  function syncPrompt() {
    const text = promptText.value.trim();
    promptText.readOnly = sending;
    promptForm.classList.toggle('has-text', !!text);
    promptSend.disabled = sending || promptText.disabled || !text;
    promptSend.setAttribute('aria-label', sending ? 'Sending' : 'Send');
    promptSend.setAttribute('aria-busy', String(sending));
  }

  function fitPrompt() {
    promptText.style.height = 'auto';
    promptText.style.height = `${Math.min(promptText.scrollHeight + 2, glass.tallest())}px`;
  }

  // a half-typed message outlives the page (iOS may drop it when the phone is opened, closed or left alone)
  const DRAFT = 'nv.draft'; // sessionStorage
  const keepDraft = () => { try { sessionStorage.setItem(DRAFT, promptText.value); } catch (_) { /* only while it is open */ } };
  try { if (glass.on && !promptText.value) promptText.value = sessionStorage.getItem(DRAFT) || ''; } catch (_) { /* none */ }

  let promptInfo = null; // whether the text box can send, as last answered: it is set by that until it is asked again

  // the menu of commands that a "/" opens there (slash-menu.js), in an agent's conversation only
  const slash = window.slashMenu.attach(promptForm, promptText, (url) => api(url, { cache: 'no-store' }).then((r) => r.json()));
  const contextUse = window.slashMenu.contextUse(document.getElementById('context-use'));

  // workers: shows the workers, for /workers
  async function setupPrompt(id, directory, sent, pending, workers) {
    promptFor = { id, sent, pending, workers };
    slash.on(onMac ? `/api/voice/slash?dir=${enc(directory)}` : '/api/voice/slash');
    if (onMac) { // Dispatch checks the agent and the Mac's endpoint when it is sent
      promptFor.url = '/api/voice/desk-prompt';
      promptFor.body = (text) => ({ directory, text });
      promptText.disabled = false;
      promptText.placeholder = 'Type to the agent, then Enter';
      setPromptNote(null);
      syncPrompt();
      return;
    }
    const apply = (info) => {
      promptText.disabled = !info.allowed;
      promptText.placeholder = info.allowed ? 'Type to the agent' : `Can't type: ${info.reason || 'Dispatch is not answering'}`;
      syncPrompt();
    };
    setPromptNote(null);
    if (promptInfo) apply(promptInfo);
    let info;
    try {
      const res = await fetch('/api/voice/prompt', { credentials: 'same-origin', cache: 'no-store' });
      info = await res.json().catch(() => ({}));
      if (res.status === 401) info = { reason: 'Not authorised on this device.' };
      promptInfo = res.ok ? info : null;
    } catch (_) {
      info = { reason: 'The companion site is not answering.' };
    }
    if (id === renderId) apply(info);
  }

  promptText.addEventListener('input', () => { fitPrompt(); syncPrompt(); keepDraft(); });
  promptText.addEventListener('keydown', (ev) => {
    // Enter sends, Shift+Enter is a new line (not while an input method is composing)
    if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) {
      ev.preventDefault();
      promptForm.requestSubmit();
    }
  });
  promptForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const text = promptText.value.trim();
    if (!text || sending || !promptFor || promptText.disabled) return;
    const at = promptFor;
    sending = true;
    if (!at.note) setPromptNote(null);
    syncPrompt();
    const unpend = at.pending ? at.pending(text) : () => {}; // shown in the conversation at once, taken back if not sent
    try {
      const done = await voiceControl(at.url || '/api/voice/prompt', at.body ? at.body(text) : { text });
      // a command ("clear context", "/timer 5m"): its plate shows, not a prompt; or one sent in other letters ("/Greet")
      if (done.command || done.open || (done.send && done.send !== text)) unpend();
      if (done.open === 'workers' && at.id === renderId && at.workers) at.workers();
      promptText.value = '';
      keepDraft();
      fitPrompt();
      if (at.id === renderId) at.sent();
    } catch (e) {
      unpend();
      if (at.id === renderId) setPromptNote(`Not sent: ${e.message}`, true);
    }
    sending = false;
    syncPrompt();
  });

  // Keyboard-safe: while a text box has the keyboard, the page is the part of the screen above it (iOS leaves the page
  // under the keyboard), so the box stays in view; the conversation keeps its bottom in view if it was there.
  const FIELD = 'textarea, input[type="search"], input[type="text"], input:not([type])';
  let unused = 0;
  let fitted = ''; // the width and height last fitted, in the touch layout
  let again = 0;
  function fitViewport() {
    const vv = window.visualViewport;
    if (!vv) return;
    if (window.innerWidth !== fitViewport.width) { // the same words take other lines (a phone opened or closed)
      fitViewport.width = window.innerWidth;
      if (promptText.value) requestAnimationFrame(fitPrompt);
    }
    const s = document.body.style;
    const atBottom = nearEnd();
    const typing = !!document.activeElement && document.activeElement.matches(FIELD);
    const root = document.documentElement.clientHeight, inner = window.innerHeight;
    // what of the page is out of sight. iOS counts innerHeight only to the document's end: a page it moved up has less
    const hidden = Math.max(inner, root) - vv.height * (vv.scale || 1);
    // a home-screen app's visual viewport can be a status bar short with no keyboard: that much is not one
    if (!typing) unused = glass.installed() ? Math.min(100, Math.max(0, inner - vv.height)) : 0;
    const bar = glass.installed() && inner - root > 20 && Math.abs(hidden - (inner - root)) < 4;
    const kb = typing && !bar && hidden > unused + 40;
    if (kb) {
      s.top = `${vv.offsetTop}px`;
      s.bottom = 'auto';
      s.height = `${vv.height}px`;
    } else {
      s.top = s.bottom = s.height = '';
    }
    document.body.classList.toggle('kb', kb); // the tab bar is under the keyboard: the composer sits on it instead
    clearTimeout(again);
    if (kb) again = setTimeout(fitViewport, 500); // iOS doesn't always say that the keyboard went
    if (glass.on) {
      document.body.classList.toggle('tight', document.activeElement === promptText && vv.height < 420); // Android's page shrinks itself
      const size = `${window.innerWidth} ${vv.height}`;
      if (size === fitted) return; // only the page moved
      fitted = size;
      if (promptText.value) fitPrompt();
      glass.settle();
    } else if (atBottom && document.body.matches('.in-session, .to-worker')) toEnd(); // a short list isn't read from its end
  }
  // the keyboard came or went, or the app is back: looked at now and when iOS has settled. What it moved the page up for the
  // keyboard, it can leave so (https://bugs.webkit.org/show_bug.cgi?id=329518)
  let resting = 0;
  function refit() {
    setTimeout(fitViewport, 50);
    clearTimeout(resting);
    resting = setTimeout(() => {
      fitViewport();
      const vv = window.visualViewport;
      if (vv && glass.installed() && (vv.scale || 1) < 1.01 && !(document.activeElement && document.activeElement.matches(FIELD))
        && (window.scrollY > 1 || vv.offsetTop > 1)) window.scrollTo(0, 0);
    }, 600);
  }
  if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', fitViewport);
    window.visualViewport.addEventListener('scroll', fitViewport);
  }
  window.addEventListener('resize', refit);
  window.addEventListener('pageshow', refit);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refit(); });
  document.addEventListener('focusin', refit);
  document.addEventListener('focusout', refit);
  // the composer floats over the page: the page leaves its height free at the bottom (app.css, --dock-h)
  const micbar = document.querySelector('.micbar');
  fitViewport.width = window.innerWidth;
  if (window.ResizeObserver) {
    new ResizeObserver(() => {
      const atEnd = !glass.on && document.body.matches('.in-session, .to-worker') && putBack !== touched && nearEnd();
      document.body.style.setProperty('--dock-h', `${micbar.offsetHeight}px`);
      if (atEnd) toEnd(); // the last lines stay clear of it, also when its height is known only after they are drawn
    }).observe(micbar);
  }

  // ---- the Sub-agents panel, and a worker's transcript --------------------------------------------------------
  // The session's sub-agents, then the dispatch work workers reporting to the agent (/api/voice/workers), each a card
  // (agent.js entryCard). A worker's card opens its transcript in place of the conversation, which a follow-up can be
  // typed to while its session is up; a sub-agent's card opens its report.

  const WORKER_POLL_MS = 2000; // a worker's transcript while it is open
  const runKey = (e) => e.id || `${e.description}|${e.started}`; // a sub-agent's or a worker's own
  const PANEL_OPEN = 'nv.agentPanel'; // localStorage: the Sub-agents panel was left open

  // The panel docked under the conversation (beside it on a wide screen, where it is always open): its head
  // (Sub-agents, and how many run) opens and closes the cards.
  // subagents(list) takes the session's, from /api/agent; workers() reads the workers again.
  function agentPanel(id) {
    let open = false;
    try { open = localStorage.getItem(PANEL_OPEN) === '1'; } catch (_) { /* closed */ }
    const count = h('span', { class: 'pill' });
    const list = h('ol', { class: 'panel-list' });
    const head = h('button', { type: 'button', class: 'panel-head', 'aria-expanded': String(open) },
      h('span', { class: 'panel-title' }, 'Sub-agents'), count, h('span', { class: 'panel-chev', 'aria-hidden': 'true' }, '▴'));
    if (glass.on) head.append(h('span', { class: 'panel-x', 'aria-hidden': 'true' }, '×')); // there a sheet, or a column
    // what opens the sheet: how many run, in the top bar
    const button = h('button', { type: 'button', class: 'gbtn word subs', onclick: () => glass.sheet(true) });
    const node = h('aside', { class: `agent-panel${open ? ' open' : ''}` }, head, list);
    let runs = [];
    let jobs = [];
    let shown = '';
    const dir = agentDir || '';
    const { expanded } = memory.conv(dir); // the sub-agents whose report is open
    let allRuns = [], allJobs = memory.jobs(dir); // with the ones taken off the list on a phone (dismiss.js)
    const draw = () => {
      if (shown && wait('panel', draw)) return;
      runs = allRuns; jobs = allJobs;
      if (glass.on) {
        if (dismissing.holds([...runs, ...jobs].filter((e) => e.status === 'running').map(runKey))) return; // a row is under a finger
        runs = runs.filter((r) => !dismissing.hides('subagent', { id: runKey(r) }, r.status === 'running'));
        jobs = jobs.filter((w) => !dismissing.hides('worker', w, w.status === 'running'));
      }
      const key = JSON.stringify([runs, jobs, [...expanded]]) + Math.floor(Date.now() / 60_000); // the ages move on too
      if (key === shown) return;
      shown = key;
      const running = AV.runningCount(runs, jobs);
      count.textContent = running ? `${running} running` : runs.length + jobs.length ? 'none running' : 'none';
      count.className = `pill${running ? ' running' : ''}`;
      const all = runs.length + jobs.length;
      const needs = jobs.some((w) => w.needs);
      button.replaceChildren(...[AV.icon('worker'), running ? `${running} running` : String(all), needs ? h('span', { class: 'need-dot' }) : null].filter(Boolean));
      button.setAttribute('aria-label', `Sub-agents: ${count.textContent}${needs ? ', one needs you' : ''}`);
      const cards = [
        ...runs.map((r) => {
          const key = r.id || r.description;
          const report = expanded.has(key)
            ? h('div', { class: 'sub-report' }, r.report ? renderMarkdown(r.report, '') : h('p', { class: 'meta' }, r.status === 'running' ? 'Still running.' : 'No report.'))
            : null;
          const f = AV.subagentFacts(r);
          const card = AV.entryCard(f, (e) => {
            if (e && e.target.closest && e.target.closest('.sub-report')) return;
            if (expanded.has(key)) expanded.delete(key); else expanded.add(key);
            draw();
          }, report);
          if (glass.on && !f.running) canGo(card, f, { kind: 'subagent', id: runKey(r), verb: 'Hide', said: 'Hidden' });
          return card;
        }),
        ...jobs.map(workerCard),
      ];
      list.replaceChildren(...(cards.length ? cards
        : [h('li', { class: 'empty' }, 'None yet: the sub-agents Claude Code starts in this session show here, and the workers dispatch work starts for it.')]));
    };
    head.onclick = () => {
      if (glass.on) return glass.sheet(false);
      open = !open;
      node.classList.toggle('open', open);
      head.setAttribute('aria-expanded', String(open));
      try { localStorage.setItem(PANEL_OPEN, open ? '1' : '0'); } catch (_) { /* not remembered */ }
    };
    // The touch layout: a finished one goes with a swipe or its X, and an Undo (dismiss.js)
    const canGo = (card, f, { kind, id: ref, verb, said, send }) => {
      const go = () => {
        if (kind === 'worker' && location.hash === `#/agent/worker/${enc(ref)}`) location.hash = '#/agent'; // its page goes too
        dismissing.start({ kind, id: ref, title: f.title, verb: said, send });
      };
      dismissing.row(card, ref, verb, go);
      card.querySelector('.top').append(h('button', {
        type: 'button', class: 'dismiss', 'aria-label': `${verb} ${f.title}`,
        onkeydown: (e) => e.stopPropagation(), onclick: (e) => { e.stopPropagation(); go(); },
      }, '×'));
    };
    // A worker's card; on the Mac, one that is no longer working has an X that dismisses it (takes it off the list)
    const workerCard = (w) => {
      const f = AV.workerFacts(w);
      const card = AV.entryCard(f, () => { location.hash = `#/agent/worker/${enc(w.id)}`; });
      if (glass.on && location.hash === `#/agent/worker/${enc(w.id)}`) card.classList.add('on');
      if (glass.on && f.dismissable) {
        const up = ['idle', 'cancelled'].includes(w.status); // its session is open, and closes with it
        canGo(card, f, { kind: 'worker', id: w.id, verb: up ? 'Close' : 'Dismiss', said: up ? 'Closed' : 'Dismissed',
          send: (leaving) => api(`/api/voice/workers/${enc(w.id)}/dismiss${dirQuery()}`, { method: 'POST', headers: CONTROL_HEADERS, body: '{}', keepalive: leaving })
            .then(() => memory.dropJob(dir, w.id)) });
      } else if (onMac && f.dismissable) {
        card.querySelector('.top').append(h('button', {
          type: 'button', class: 'dismiss', title: 'Dismiss: take it off the list', 'aria-label': `Dismiss ${f.title}`,
          onkeydown: (e) => e.stopPropagation(), // Enter on the X isn't Enter on the card
          onclick: async (e) => {
            e.stopPropagation();
            const res = await fetch(`/api/desk/v1/workers/${enc(w.id)}/dismiss`, { method: 'POST', headers: CONTROL_HEADERS, body: '{}' });
            if (res.ok) memory.dropJob(dir, w.id);
            else alert((await res.json().catch(() => ({}))).error || `HTTP ${res.status}`);
            workers();
          },
        }, '×'));
      }
      return card;
    };
    const workers = async () => {
      if (document.hidden) return;
      try { await askWorkers(); } catch (_) { return; }
      if (id !== renderId) return;
      allJobs = memory.jobs(dir);
      draw();
    };
    if (glass.on) dismissing.ondraw(() => { if (id === renderId) draw(); });
    draw();
    workers();
    // /workers: the sheet, or the panel, opened; where it is always there, the focus goes to it
    const show = () => {
      if (glass.on && !glass.two) glass.sheet(true);
      else if (!glass.on && !open) head.click();
      head.focus({ preventScroll: true });
      node.classList.add('asked');
      setTimeout(() => node.classList.remove('asked'), 1200);
    };
    return { node, button, workers, show, subagents: (list) => { allRuns = list; draw(); } };
  }

  // A worker's transcript in place of the conversation (the desktop's viewer): "Worker: title · status" at the top,
  // back to the conversation, and the text box to the worker while it takes a follow-up.
  const workerOpened = new Map(); // a worker -> the tool runs and Bash calls open in its transcript, kept as it is redrawn or come back to
  async function renderWorker(wid, id) {
    const files = agentFiles.talk({ worker: wid });
    const back = h('button', { type: 'button', class: 'btn', onclick: () => goBack('#/agent') }, '← Conversation');
    const head = h('div', { class: 'worker-head' });
    const box = h('div', { class: 'chat' });
    const cards = askCards(id, () => refresh(true));
    let panel = null; // in the touch layout, the sub-agents stay beside it when there is room
    if (glass.on) {
      panel = agentPanel(id);
      setChrome({ title: 'Worker', back: '#/agent', tab: 'agent' });
      await enter(() => app.replaceChildren(h('div', { class: 'agent-page' }, h('div', { class: 'agent-log' }, head, box, cards.node), panel.node)));
      const { data: talk } = memory.conv(agentDir || '');
      if (talk) panel.subagents(talk.subagents || []);
      askConv(agentDir).then(() => {
        const { data } = memory.conv(agentDir || '');
        if (id === renderId && data) panel.subagents(data.subagents || []);
      }).catch(() => { /* the workers only */ });
    } else {
      setChrome({ title: 'Agent', tab: 'agent', actions: [back] });
      await enter(() => app.replaceChildren(head, box, cards.node));
    }
    if (id !== renderId) return;
    let drawn = '';
    let first = true;
    let pending = []; // follow-ups sent, shown until the transcript has them
    const matched = new Map(), talk = (w) => (w ? { session: wid, turns: w.messages, busy: w.busy } : null);
    let last = null;
    if (!workerOpened.has(wid)) workerOpened.set(wid, new Set());
    const opened = workerOpened.get(wid);
    const draw = (w) => {
      const f = AV.workerFacts(w);
      head.replaceChildren(...[
        h('div', { class: 'viewhead' }, h('span', { class: `dot ${f.dot}`, title: w.status }),
          h('span', { class: 'clip' }, `Worker: ${f.title} · ${w.status}`)),
        h('div', { class: 'meta' }, f.meta),
        f.doing && !w.busy ? h('div', { class: `doing${f.dot === 'bad' ? ' bad' : ''}` }, f.doing) : null].filter(Boolean));
      const nodes = AV.workerTurns(w.messages, turnOpts(opened, files));
      if (!w.messages.length) nodes.push(h('p', { class: 'muted' }, 'Nothing yet.'));
      for (const p of pending) nodes.push(h('div', { class: 'turn user pending' }, h('div', { class: 'bubble' }, p.text)));
      cards.show(w.asks || []);
      if (w.busy && !(w.asks || []).length) nodes.push(h('div', { class: 'working' }, h('span', { class: 'spin' }), w.doing ? `Working: ${w.doing}` : 'Working…'));
      agentFiles.redraw(box, nodes);
      // as the desktop's box: it goes to the worker, and a closed or failed one takes nothing
      promptText.disabled = !w.can_tell;
      promptText.placeholder = w.can_tell ? 'A follow-up' : `Can't send: ${w.reason || 'it takes no follow-ups'}`;
      if (!promptNote.classList.contains('error')) setPromptNote(w.can_tell ? 'To the worker:' : null);
      syncPrompt();
    };
    const refresh = async (force) => {
      if (document.hidden && !force) return;
      let w;
      try {
        w = await (await api(`/api/voice/workers/${enc(wid)}${dirQuery()}`, { cache: 'no-store', headers: window.pushes.header() })).json();
      } catch (e) {
        if (id === renderId && !last) throw e;
        return;
      }
      if (id !== renderId) return;
      pending = AV.stillWaiting(pending, matched, talk(w), Date.now());
      const key = JSON.stringify(w) + pending.length;
      if (key === drawn && !force) return;
      if (key !== drawn) await files.update(w);
      if (id !== renderId) return;
      if (last && !force && wait('worker', () => refresh(false))) return;
      drawn = key;
      last = w;
      const nearBottom = nearEnd();
      draw(w);
      if (!(first && backInTalk(wid, key)) && (first || nearBottom)) toEnd(); // come back to: from a file it named, say
      first = false;
      shown = { hash: visiting.hash, session: wid, data: key };
    };
    promptFor = {
      id, url: `/api/voice/workers/${enc(wid)}/tell${dirQuery()}`, note: true,
      sent: () => refresh(true),
      pending: (text) => {
        const p = AV.sentNow(text, talk(last), Date.now());
        pending.push(p);
        if (last) draw(last);
        toEnd();
        return () => { pending = pending.filter((x) => x !== p); if (last) draw(last); };
      },
    };
    setPromptNote(null);
    await refresh(true);
    if (id !== renderId) return;
    stopPolling();
    pollTimer = setInterval(() => { refresh(false); if (panel) panel.workers(); }, WORKER_POLL_MS);
  }

  // ---- voice: Dispatch's service, and each audio endpoint's mute -----------------------------------

  const VOICE_POLL_MS = 5000;
  const LEVEL_MS = 150; // the level bars: how often they follow the microphones
  const CONTROL_HEADERS = { 'Content-Type': 'application/json', 'X-Notes-Viewer': '1' };
  const DONE = {
    start: 'Started. It can take a few seconds to answer.',
    stop: 'Stopped.',
    restart: 'Restarted. It can take a few seconds to answer.',
  };

  // a control call (POST, with the header the server requires); the error text is shown on the page
  async function voiceControl(url, body) {
    return (await api(url, { method: 'POST', headers: CONTROL_HEADERS, body: JSON.stringify(body || {}) })).json();
  }

  // Dispatch's service: a tile, its name and what it's doing, a pill, then the buttons
  function serviceCard(data, busy, act) {
    const svc = data.service;
    const [word, tone] = svc.answering ? ['answering', 'ok'] : svc.loaded ? ['not answering', 'warn'] : ['stopped', 'off'];
    const facts = [svc.answering ? 'Running' : svc.loaded ? 'Loaded' : 'Stopped',
      data.voice && svc.answering ? `voice input ${data.voice.state}` : null, svc.pid ? `pid ${svc.pid}` : null]
      .filter(Boolean).join(' · ');
    const btn = (name, label, ico, disabled, extra = {}) => h('button', {
      class: `btn${name === 'stop' ? ' danger' : ''}`, disabled: disabled || busy || null, onclick: () => act(name), ...extra,
    }, AV.icon(ico), label);
    return h('div', { class: 'card svc' },
      h('div', { class: 'ep-top' },
        h('span', { class: `tile big ${tone}` }, AV.icon('mic')),
        h('div', { class: 'ep-name' }, h('b', null, 'Dispatch voice'), h('span', null, facts)),
        h('span', { class: `pill ${tone}` }, word)),
      data.error ? h('div', { class: 'meta' }, data.error) : null,
      h('div', { class: 'btns' },
        svc.answering ? null : btn('start', 'Start', 'play', false),
        btn('restart', 'Restart', 'restart', !svc.loaded),
        btn('stop', 'Stop', 'stop', !svc.loaded, {
          onclick: () => {
            if (confirm('Stop Dispatch? Speech, voice input and every endpoint stay off until you start it again.')) {
              act('stop');
            }
          },
        })));
  }

  // what an endpoint is: this Mac's own audio devices, a phone (this app's page), or a satellite elsewhere
  const EP_KIND = { local: ['mac', 'This Mac'], web: ['phone', 'Phone · this app\'s page'] };

  // an endpoint as one row: its tile, name and state, and the mute switch; a device's message under it only when
  // something is wrong with its microphone or speaker (they are chosen on the Mac, in Settings, Endpoints)
  function endpointRow(ep, on, change) {
    const muted = !ep.enabled;
    const state = ep.voice ? ep.voice.state : 'not listening';
    const [cls, word, tone] = muted ? ['muted', 'muted', 'bad'] : !ep.running ? ['offline', 'offline', 'off']
      : ['listening', 'hearing', 'recording'].includes(state) ? ['listening', state, 'ok'] : ['idle', state, 'running'];
    const [ico, what] = EP_KIND[ep.kind] || ['home', ep.kind];
    const problems = ['input', 'output'].map((side) => {
      const st = ep.state && ep.state[side];
      return st && st.state !== 'ok' && st.state !== 'idle' && st.message;
    }).filter(Boolean);
    return h('div', { class: `ep ${cls}` },
      h('div', { class: 'ep-top' },
        h('span', { class: 'tile' }, AV.icon(ico)),
        h('div', { class: 'ep-name' }, h('b', null, ep.name), h('span', null, what)),
        cls === 'listening' ? levelWave(ep.id) : null,
        h('span', { class: `pill ${tone}` }, word),
        h('label', { class: 'switch', title: muted ? 'Unmute' : 'Mute' },
          h('span', { class: 'sr' }, `${ep.name} muted`),
          h('input', {
            type: 'checkbox',
            role: 'switch',
            checked: muted || null,
            disabled: !on || null,
            onchange: (ev) => change(ep.id, { enabled: !ev.target.checked }),
          }),
          h('span', { class: 'track' }))),
      problems.length ? h('div', { class: 'meta ep-msg' }, problems.join(' · ')) : null);
  }

  // the HUD's level bars, moving on their own (the page doesn't follow an endpoint's level)
  const wave = () => h('span', { class: 'wave', 'aria-hidden': 'true' }, h('i'), h('i'), h('i'), h('i'), h('i'));

  // a microphone's level (RMS) as 0..1 on a -52..-16 dB scale, as the HUD's meter (dispatch/static/chat.js meterLevel)
  const meterLevel = (rms) => (rms > 0 ? Math.min(1, Math.max(0, (20 * Math.log10(rms) + 52) / 36)) : 0);

  // ---- schedule: a row per timer, alarm or scheduled request, counting down here between polls (each row's due time
  // is the moment of the poll plus what the service reported was left, so the phone's own clock doesn't matter) -----
  function leftText(sec) {
    sec = Math.max(0, Math.round(sec));
    const d = Math.floor(sec / 86400), hr = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
    if (d) return `${d}d ${hr}h`;
    if (hr) return `${hr}h ${String(m).padStart(2, '0')}m`;
    return `${m}:${String(s).padStart(2, '0')}`;
  }

  // A timer, alarm or scheduled request as a calm row: what it is, where and for whom, and the time left with the time it is
  // due under it. Grouped by day; one due within a few minutes has its time in colour (SCHED_SOON), as the countdown ticks too
  const SCHED_KIND = { timer: ['Timer', 'clock'], alarm: ['Alarm', 'alarm'], action: ['Scheduled request', 'bolt'] };
  const SCHED_SOON = 180; // s
  function dueText(due, now = Date.now()) {
    const d = new Date(due), time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    return d.toDateString() === new Date(now).toDateString() ? time
      : `${d.toLocaleDateString([], { weekday: 'short' })} ${time}`;
  }
  // "Today", "Tomorrow", else "Friday, January 8"
  function dueDay(due, now = Date.now()) {
    const days = Math.round((new Date(due).setHours(0, 0, 0, 0) - new Date(now).setHours(0, 0, 0, 0)) / 86400_000);
    return days <= 0 ? 'Today' : days === 1 ? 'Tomorrow' : new Date(due).toLocaleDateString(undefined, { weekday: 'long', month: 'long', day: 'numeric' });
  }
  // A scheduled request says its title and a line or two of what it asks; all of a long one is behind a dropdown
  const schedOpened = new Set(); // the entries whose full request is open, kept as the list is redrawn
  function scheduleRow(e, on, cancel) {
    const asks = e.kind === 'action' && e.prompt ? AV.requestFacts(e.prompt, e.label) : null;
    const [kind, ico] = SCHED_KIND[e.kind] || [e.kind, 'clock'];
    const what = (asks ? asks.title : e.label) || kind;
    const left = (e.due - Date.now()) / 1000;
    const facts = [e.endpoint_name || e.endpoint, e.action === 'prompt' ? `to ${e.target}` : null,
      e.every ? `repeats ${e.every}` : null].filter(Boolean).join(' · ');
    return h('div', { class: `sitem ${e.kind}${left < SCHED_SOON ? ' soon' : ''}` },
      h('span', { class: 'stile', title: kind }, AV.icon(ico), h('span', { class: 'sr' }, kind)),
      h('div', { class: 's-main' },
        h('div', { class: 'stitle' }, what),
        facts ? h('div', { class: 'meta' }, facts) : null,
        asks && asks.about ? h('div', { class: 'meta s-about' }, asks.about) : null),
      h('div', { class: 'sright' },
        h('span', { class: 'sched-left', 'aria-live': 'off', 'data-due': String(e.due) }, leftText(left)),
        h('span', { class: 's-due' }, new Date(e.due).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }))),
      h('button', { type: 'button', class: 's-cancel', title: 'Cancel', 'aria-label': `Cancel ${what}`, disabled: !on || null, onclick: () => cancel(e.id, what) }, '×'),
      asks && asks.more ? h('details', { class: 's-more', open: schedOpened.has(e.id),
        ontoggle: (ev) => { if (ev.target.open) schedOpened.add(e.id); else schedOpened.delete(e.id); } },
      h('summary', null, 'Full request', AV.icon('down')), h('div', { class: 's-full' }, e.prompt)) : null);
  }
  function scheduleView(sched, note, cancel) {
    const on = !sched.error, days = new Map();
    for (const e of [...sched.entries].sort((a, b) => a.due - b.due)) days.set(dueDay(e.due), [...(days.get(dueDay(e.due)) || []), e]);
    return h('div', { class: 'column sched' }, artifacts.sides('in-page'),
      note ? h('p', { class: 'note small', role: 'alert' }, note) : null,
      [...days].map(([day, all]) => [h('h2', { class: 'day' }, day), h('div', { class: 'list' }, all.map((e) => scheduleRow(e, on, cancel)))]).flat(),
      days.size ? null : h('p', { class: 'none' }, sched.error || 'Nothing scheduled. Set timers, alarms and requests by voice.'));
  }

  let schedWas = null; // as last read, to draw at once
  async function askSched() {
    const sched = await (await api('/api/voice/schedule', { cache: 'no-store' })).json();
    const now = Date.now();
    // what is left changes at every poll, so it is left out; a due time moves only if the entry did
    const entries = (sched.entries || []).map(({ left, ...e }) => ({ ...e, due: Math.round((now + left * 1000) / 1000) * 1000 }));
    schedWas = { entries, error: sched.error || null };
    if (!schedWas.error) artifacts.timers(entries);
    return schedWas;
  }

  async function renderSchedule(id) {
    setChrome({ title: 'Artifacts', page: 'Schedule', tab: 'artifacts', actions: [wide.matches ? null : lens()] });
    let shown = null; // the schedule's JSON as last drawn, so an unchanged poll doesn't redraw the page
    let last = null;
    let note = ''; // what the last cancel answered, if it failed

    let drawn = false;
    const put = () => app.replaceChildren(scheduleView(last, note, cancel));
    const draw = () => {
      if (!last) return null;
      if (drawn) return wait('page', put) || put();
      drawn = true;
      return enter(put);
    };

    const load = async (force = false) => {
      if (document.hidden && !force) return;
      let data;
      try { data = await askSched(); } catch (e) { data = { entries: [], error: e.message }; }
      if (id !== renderId) return;
      const key = JSON.stringify(data);
      if (!force && key === shown) return;
      shown = key;
      last = data;
      await draw();
    };

    const cancel = async (eid, what) => {
      if (!confirm(`Cancel ${what}?`)) return;
      note = '';
      try {
        await voiceControl('/api/voice/schedule/cancel', { id: eid });
      } catch (e) {
        note = e.message;
      }
      if (id === renderId) await load(true);
    };

    if (schedWas && !schedWas.error) { // but what has rung since
      last = { ...schedWas, entries: schedWas.entries.filter((e) => e.due > Date.now()) };
      shown = JSON.stringify(last);
      await draw();
    }
    await load(!last);
    if (id !== renderId) return;
    stopPolling();
    pollTimer = setInterval(() => load(false), VOICE_POLL_MS);
    const tick = setInterval(() => { // the countdowns, until the page shows something else
      if (id !== renderId) return clearInterval(tick);
      for (const el of app.querySelectorAll('.sched-left')) {
        const left = (Number(el.dataset.due) - Date.now()) / 1000;
        el.textContent = leftText(left);
        el.closest('.sitem').classList.toggle('soon', left < SCHED_SOON);
      }
    }, 1000);
  }

  // ---- voice: the service and the endpoints ---------------------------------------------------------------

  // level bars that follow one endpoint's microphone: its last five levels, newest last (renderVoice fills them)
  const levelWave = (eid) => h('span', { class: 'wave lv', 'data-ep': eid, 'aria-hidden': 'true' },
    h('i'), h('i'), h('i'), h('i'), h('i'));

  // what is being said, as it is heard: the words in a well, under it whether Dispatch is listening, to which agent and
  // on which endpoint's microphone, with that microphone's level (the Voice page's top, as the HUD shows it)
  function liveWell() {
    const glyph = h('span', { class: 'glyph' }, AV.icon('mic'));
    const words = h('div', { class: 'words ph' });
    const bar = h('div', { class: 'cbar' });
    const el = h('div', { class: 'live', 'aria-live': 'polite' }, h('div', { class: 'cwell' }, glyph, words), bar);
    let said = null; // {text, partial} while listening
    let st = { state: '', agent: '', endpoint: '' };
    let names = {}; // endpoint id -> name
    let offline = false;
    const draw = () => {
      const listening = st.state === 'listening' && !offline;
      el.classList.toggle('listening', listening);
      if (listening && said && (said.text || said.partial)) {
        words.className = 'words';
        words.replaceChildren(said.text, said.text && said.partial ? ' ' : '', h('span', { class: 'partial' }, said.partial),
          h('span', { class: 'caret' }));
      } else {
        words.className = 'words ph';
        words.textContent = offline ? 'Dispatch is not answering.' : listening ? 'Listening…'
          : 'Say a wake word, and the words show here as they are heard.';
      }
      const who = st.agent ? st.agent.replace(/\/+$/, '').split('/').pop() : '';
      const where = names[st.endpoint];
      const parts = [h('b', null, offline ? 'Offline' : listening ? 'Listening' : st.state === 'off' ? 'Off' : 'Waiting for a wake word')];
      if (listening && who) parts.push(h('span', { class: 'sep' }), h('span', null, `to ${who}`));
      if (listening && where) parts.push(h('span', { class: 'sep' }), h('span', null, `${where} mic`));
      if (listening && st.endpoint) parts.push(levelWave(st.endpoint));
      bar.replaceChildren(...parts);
    };
    draw();
    return {
      el,
      names(eps) { names = Object.fromEntries(eps.map((e) => [e.id, e.name])); draw(); },
      event(ev) {
        if (ev.event === 'voice') {
          offline = false;
          st = { state: ev.state || '', agent: ev.agent || '', endpoint: ev.endpoint || '' };
          if (st.state !== 'listening') said = null;
        } else if (ev.event === 'transcript') {
          said = { text: ev.text || '', partial: ev.partial || '' };
        } else if (ev.event === 'submitted' || ev.event === 'error') {
          said = null;
        } else if (ev.event === 'offline') {
          offline = true;
          said = null;
        } else return;
        draw();
      },
    };
  }

  // every level wave on the page, from /api/voice/levels: a level older than a second is a closed microphone, flat
  function followLevels(id) {
    const hist = {}; // endpoint id -> its last five levels, 0..1
    let busy = false;
    const tick = async () => {
      const waves = document.querySelectorAll('.wave.lv');
      if (busy || document.hidden || !waves.length) return;
      busy = true;
      try {
        const data = await (await api('/api/voice/levels', { cache: 'no-store' })).json();
        if (id !== renderId) return;
        for (const [eid, lv] of Object.entries(data.levels || {})) {
          const fresh = lv.age != null && lv.age < 1;
          const v = fresh ? meterLevel(lv.rms || 0) : 0;
          hist[eid] = [...(hist[eid] || [0, 0, 0, 0, 0]).slice(1), v];
        }
      } catch (_) { /* the bars stay as they are */ }
      busy = false;
      for (const w of document.querySelectorAll('.wave.lv')) {
        const levels = hist[w.dataset.ep] || [0, 0, 0, 0, 0];
        [...w.children].forEach((bar, i) => { bar.style.height = `${4 + Math.round(levels[i] * 14)}px`; });
      }
    };
    return setInterval(tick, LEVEL_MS);
  }

  // How everything is, at a glance, beside the controls where there are two columns (GET /api/voice/summary): what is wrong
  // first, with its reason, then the rest. Its rows are there before their words are, and are filled in where they stand.
  const SUM_MS = 5000;
  let sumWas = null; // as last read, to draw at once
  let sumAsk = null; // asks again now, while the Voice page is open
  const SUM_ROWS = [['voice', 'Voice service'], ['watchdog', 'Watchdog'], ['notes', 'Companion site'], ['home', 'Home Assistant'], ['models', 'Speech models']];
  const LOAD_ROWS = [['memory', 'Memory'], ['cpu', 'CPU'], ['gpu', 'GPU']];
  function summaryCard(id) {
    const tile = h('span', { class: 'tile big' }), head = h('b'), under = h('span');
    const rows = h('div', { class: 'sumrows' });
    const el = h('section', { class: 'card summary', 'aria-label': 'Status' },
      h('div', { class: 'ep-top' }, tile, h('div', { class: 'ep-name' }, head, under)), rows);
    const rank = (r) => ({ down: 0, warn: 1 }[r.status] ?? 2);
    const row = (r) => h('div', { class: `sumrow${rank(r) < 2 ? ' trouble' : ''}` },
      h('span', { class: `dot ${{ ok: 'ok', warn: 'warn', down: 'bad' }[r.status] || ''}` }), h('b', null, r.name),
      h('span', { class: 'say' }, r.say || ''), 'value' in r ? h('span', { class: 'num' }, r.value ?? '–') : null);
    let drawn = '';
    const draw = (lost = false) => {
      const { checks, load } = sumWas || {};
      const all = [...(checks || SUM_ROWS.map(([key, name]) => ({ key, name, status: 'off', say: '' }))),
        ...(load || LOAD_ROWS.map(([key, name]) => ({ key, name, status: 'off', value: null })))]
        .map((r, i) => [r, i]).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).map(([r]) => r);
      const key = JSON.stringify([all, lost]);
      if (key === drawn) return;
      drawn = key;
      const count = { down: all.filter((r) => r.status === 'down').length, warn: all.filter((r) => r.status === 'warn').length };
      const tone = lost || !checks ? '' : count.down ? 'bad' : count.warn ? 'warn' : 'ok';
      tile.className = `tile big ${tone}`;
      tile.replaceChildren(AV.icon(tone === 'ok' || !tone ? 'check' : 'alert'));
      head.textContent = lost ? 'No answer' : !checks ? 'Checking…' : window.deskView.statusHeadline(count);
      under.textContent = lost ? 'These are from before' : 'Dispatch on the Mac';
      rows.replaceChildren(...all.map(row));
    };
    const ask = async () => {
      clearTimeout(sumTimer);
      if (id !== renderId || !el.isConnected) return;
      if (document.hidden || !glass.two) return; // asked again when it is seen
      let early = true;
      try {
        const got = await (await api('/api/voice/summary', { cache: 'no-store' })).json();
        sumWas = { checks: got.checks || (sumWas && sumWas.checks), load: got.load || (sumWas && sumWas.load) };
        early = !got.checks || !got.load || got.load.some((r) => r.value === null);
        if (id === renderId) draw();
      } catch (_) { early = false; if (id === renderId) draw(true); }
      if (id === renderId) { clearTimeout(sumTimer); sumTimer = setTimeout(ask, early ? 1200 : SUM_MS); }
    };
    draw();
    sumAsk = ask;
    return { el, ask };
  }
  let sumTimer = null;
  matchMedia('(min-width: 640px)').addEventListener('change', () => { if (sumAsk) sumAsk(); }); // the phone was opened
  document.addEventListener('visibilitychange', () => { if (!document.hidden && sumAsk) sumAsk(); });

  function voiceView(data, busy, note, act, change, live, sum, notify) {
    const on = data.service.answering;
    const service = [on && live ? live.el : null, serviceCard(data, busy, act), note ? h('p', { class: 'note small' }, note) : null];
    const endpoints = [
      h('h2', { class: 'section' }, 'Endpoints'),
      h('p', { class: 'muted small lede' }, on
        ? 'Muted closes the endpoint\'s microphone and refuses what it hears. It says "Muted" on its speaker, and "Unmuted" when it is back.'
        : 'Dispatch is not answering. Start it to change these.'),
      data.endpoints.length
        ? h('div', { class: 'list eps' }, data.endpoints.map((ep) => endpointRow(ep, on, change)))
        : h('p', { class: 'muted' }, 'No endpoints.')];
    return glass.on ? h('div', { class: 'column halves' }, sum.el, h('div', { class: 'controls' }, service, notify, lookCard(), endpoints))
      : h('div', { class: 'column' }, service, notify, endpoints);
  }

  async function sendScreen(button) {
    button.disabled = true;
    try { await voiceControl('/api/voice/screen', glass.readings()); button.textContent = 'Sent'; } catch (e) { button.textContent = `Not sent: ${e.message}`; }
    button.disabled = false;
  }

  // how the touch layout looks, on this device (glass.js keeps it)
  function lookCard() {
    const row = (name, label, on) => h('label', { class: 'switch' }, label,
      h('input', { type: 'checkbox', role: 'switch', checked: on || null, onchange: (ev) => glass.set(name, ev.target.checked) }),
      h('span', { class: 'track' }));
    return h('div', { class: 'card look' }, h('div', { class: 'card-head' }, 'Look on this device'),
      row('wash', 'Colour behind the page', glass.look.wash), row('solid', 'Solid bars, no glass', glass.look.solid),
      h('details', { ontoggle: (ev) => { ev.target.lastChild.textContent = glass.numbers(); } },
        h('summary', null, 'Screen numbers'),
        h('button', { class: 'btn', type: 'button', onclick: (ev) => sendScreen(ev.target) }, 'Send to the Mac'), h('pre')));
  }

  // The companion site's switch, on a phone: only off, as this page can't be reached then (the Mac's is in its Settings)
  const SITE_ASK = 'Switch the companion site off? This phone can then not open it, and can\'t switch it on again: that is only '
    + 'possible on the Mac. The iPhone Shortcut and the Android app stop too, and notifications still come but don\'t open.';
  function siteCard() {
    const box = h('input', { type: 'checkbox', role: 'switch', checked: true });
    const said = h('div', { class: 'meta' }, 'Off, only the Mac can open it, and only the Mac can switch it on again.');
    box.addEventListener('change', async () => {
      if (box.checked) return;
      if (!confirm(SITE_ASK)) { box.checked = true; return; }
      box.disabled = true;
      try {
        await voiceControl('/api/voice/site', { on: false });
        said.textContent = 'The companion site is switched off. Switch it on again on the Mac: Settings, Companion and phone.';
      } catch (e) { box.checked = true; box.disabled = false; said.textContent = `Not switched off: ${e.message}`; }
    });
    return h('div', { class: 'card look site' }, h('div', { class: 'card-head' }, 'Companion site'),
      h('label', { class: 'switch' }, 'Open to phones and the home network', box, h('span', { class: 'track' })), said);
  }

  let voiceWas = null; // the status as last read, to draw at once
  const askVoice = async () => { voiceWas = await (await api('/api/voice/status', { cache: 'no-store' })).json(); return voiceWas; };

  async function renderVoice(id) {
    setChrome({ title: 'Voice', tab: 'voice' });
    let last = null; // the status as it was last drawn
    let shown = null; // its JSON, so an unchanged poll doesn't redraw the page
    let note = ''; // what the last action said
    let busy = false; // a service action is in flight
    // what is heard has no place on a touch screen's page: it looks like the message box, which isn't here
    const live = glass.on ? null : liveWell();
    const sum = glass.on ? summaryCard(id) : null;
    const notify = onMac ? null : h('div', null, window.pushes.card(), siteCard()); // Dispatch's own window has neither: the Mac speaks, and its switch is in Settings

    let drawn = false;
    const put = () => app.replaceChildren(voiceView(last, busy, note, act, change, live, sum, notify));
    const draw = () => {
      if (!last) return null;
      if (live) live.names(last.endpoints);
      if (drawn) return wait('page', put) || put();
      drawn = true;
      return enter(put);
    };

    const load = async (force = false) => {
      if (document.hidden && !force) return;
      try {
        const data = await askVoice();
        if (id !== renderId) return;
        const key = JSON.stringify(data);
        const picking = document.activeElement && document.activeElement.tagName === 'SELECT';
        if (!force && (key === shown || picking)) return; // don't close an open device list under the finger
        shown = key;
        last = data;
        await draw();
      } catch (e) {
        if (id === renderId) showError(e.message);
      }
    };

    const act = async (name) => {
      if (busy) return;
      busy = true;
      note = '';
      draw();
      try {
        const r = await voiceControl(`/api/voice/service/${name}`);
        note = r.ok ? DONE[name] : `Could not ${name} it: ${r.output || 'see the companion site\'s log'}`;
      } catch (e) {
        note = e.message;
      }
      busy = false;
      if (id === renderId) await load(true);
    };

    const change = async (eid, body) => {
      note = '';
      try {
        await voiceControl(`/api/voice/endpoints/${enc(eid)}`, body);
      } catch (e) {
        note = e.message;
      }
      if (id === renderId) await load(true); // the page shows what the service now has, even after an error
    };

    if (voiceWas) {
      last = voiceWas;
      shown = JSON.stringify(last);
      await draw();
      if (sum) sum.ask();
    }
    await load(!last);
    if (id !== renderId) return;
    if (sum && !sumTimer) sum.ask();
    stopPolling();
    pollTimer = setInterval(() => load(false), VOICE_POLL_MS);
    levelTimer = followLevels(id);
    stopLive();
    if (!live) return;
    liveSrc = new EventSource('/api/voice/events'); // closed with the page (route, stopLive)
    liveSrc.onmessage = (m) => {
      try { live.event(JSON.parse(m.data)); } catch (_) { /* not an event */ }
    };
  }

  // ---- the files the agents work on: links in a conversation, and the Artifacts tab's "From agents" (agent-files.js) -----------
  const agentFiles = window.agentFiles.create({ api, h, icon: AV.icon, dirQuery, fmtSize, fmtWhen, setChrome, enter, arrived, both, beginFile, placeFile, fileChrome,
    app, sandbox: NOTE_SANDBOX, onMac, isBack: () => visiting.back, current: (id) => id === renderId });

  // ---- the Artifacts tab's list, previews and switch (artifacts.js) ------------------------------------------------------
  const artifacts = arts.create({ api, h, icon: AV.icon, icons: FILE_ICON, glass, fmtSize, agentFiles, leftText, dueText, list: (path) => memory.list(path),
    textOf: (e) => (memory.fresh({ path: e.note, mtime: e.mtime, size: e.size }) ? memory.text(e.note) : null) });
  const topSides = artifacts.sides('top-sides'); // the switch where there are two columns: in the top bar, always there
  titleEl.after(topSides);
  const artifactLinks = document.querySelectorAll('a[data-tab="artifacts"]');

  function ontoSide(side) {
    artifacts.opened(side, side === 'files' ? location.hash : null);
    for (const a of artifactLinks) a.setAttribute('href', SECTION_HOME[side]);
    try { localStorage.setItem(LAST_SIDE, side); } catch (_) { /* private mode */ }
  }
  let sideWas = 'files';
  try { sideWas = localStorage.getItem(LAST_SIDE) === 'schedule' ? 'schedule' : 'files'; } catch (_) { /* private mode */ }
  for (const a of artifactLinks) a.setAttribute('href', SECTION_HOME[sideWas]);

  // the next timer in the switch: it counts here, and is asked for again now and then, and when it has rung
  const NEXT_MS = 15_000;
  let nextAsked = 0;
  setInterval(() => {
    if (document.hidden || !document.body.classList.contains('artifacts')) return;
    artifacts.tick();
    const rung = schedWas && schedWas.entries.some((e) => e.due < Date.now() && e.due > nextAsked);
    if (Date.now() - nextAsked < (rung ? 2000 : NEXT_MS)) return;
    nextAsked = Date.now();
    if (parseHash().section !== 'schedule') askSched().catch(() => { /* out of reach: it counts on */ }); // that page asks by itself
  }, 1000);

  // ---- router --------------------------------------------------------------------------------------------

  function parseHash() {
    const raw = location.hash.replace(/^#\/?/, '');
    const at = /\?line=(\d{1,7})$/.exec(raw); // a file's line
    const slash = raw.indexOf('/');
    const section = slash === -1 ? raw : raw.slice(0, slash);
    const rest = slash === -1 ? '' : raw.slice(slash + 1, at ? at.index : undefined);
    let arg = '';
    try { arg = decodeURIComponent(rest); } catch (_) { arg = rest; }
    return { section: section || 'files', arg, line: at ? Number(at[1]) : 0 };
  }

  // the phone's microphone (phone.js) is only there while an agent's conversation is open, and the text box while the
  // notes agent's is, or a worker's (then without the microphone: speech goes to the agent, never to a worker)
  function sessionMode(...mode) {
    if (opening) opening.mode = mode; else applyMode(...mode);
  }

  function applyMode(inSession, canType, toWorker = false) {
    document.body.classList.toggle('can-type', canType);
    document.body.classList.toggle('to-worker', toWorker);
    if (!canType) promptFor = null;
    if (!canType || toWorker) slash.off();
    if (document.body.classList.contains('in-session') !== inSession) {
      document.body.classList.toggle('in-session', inSession);
      window.dispatchEvent(new CustomEvent('dispatch:session', { detail: inSession }));
    }
  }

  // A page that takes long to come from another section leaves its place to a word, so a tap is seen to have done something
  const SLOW_MS = 500;
  function begin(id) {
    const mine = opening = { was: (tabbar.querySelector('a.on') || { dataset: {} }).dataset.tab };
    setTimeout(() => {
      if (id !== renderId || opening !== mine || !mine.chrome || mine.chrome.tab === mine.was) return;
      shown = null; // the place on the page before is kept already (leave)
      enter(() => app.replaceChildren(h('div', { class: 'center' }, h('p', { class: 'muted' }, 'Loading…'))));
    }, SLOW_MS);
  }

  async function route() {
    leave();
    const id = ++renderId;
    held.clear();
    clearTimeout(sumTimer);
    sumTimer = sumAsk = null;
    glass.drawn();
    begin(id);
    stopPolling();
    freshen = null;
    stopLive();
    resetHud();
    window.deskView.stop();
    searchShow = null;
    closeMenu();
    const { section, line } = parseHash();
    let { arg } = parseHash();
    if (['files', 'view', 'agent-files', 'schedule'].includes(section)) ontoSide(section === 'schedule' ? 'schedule' : 'files');
    const now = window.deskView.movedTo(section); // a tab from before Settings
    if (now) {
      history.replaceState(null, '', now);
      return route();
    }
    rememberSection(section);
    if (!['files', 'view', 'agent', 'agent-files'].includes(section) || (section === 'agent' && arg)) shown = null; // its place isn't kept
    try {
      if (section === 'house' || section === 'workers' || (section === 'agent' && arg && !arg.startsWith('worker/'))) {
        // an old link (a past session, the session list, the house agent's sessions, the workers' list): there is only
        // the agent's current session now, and a worker opens from it
        const wid = section === 'workers' && arg ? arg : null;
        history.replaceState(null, '', wid ? `#/agent/worker/${enc(wid)}` : '#/agent');
        return route();
      }
      if (section === 'agent' && arg) {
        sessionMode(false, true, true);
        await renderWorker(arg.slice('worker/'.length), id);
      } else if (section === 'agent') {
        sessionMode(true, true);
        await renderAgent(id);
      } else if (section === 'schedule') {
        sessionMode(false, false);
        await renderSchedule(id);
      } else if (section === 'voice') {
        sessionMode(false, false);
        await renderVoice(id);
      } else if (DESK[section]) {
        sessionMode(false, false);
        // a group of the settings: a page of its own in a narrow window, beside their list in a wide one
        const group = section === 'settings' && !wide.matches && Object.hasOwn(window.deskView.GROUPS, arg) ? window.deskView.GROUPS[arg] : null;
        setChrome({ title: group ? group.title : DESK[section], tab: section, back: group ? '#/settings' : null });
        if (!onMac) {
          throw new Error(section === 'settings' ? 'Dispatch\'s settings are only on the Mac itself. This device\'s own are on the Voice page.'
            : 'This is only on the Mac itself.');
        }
        await enter(() => window.deskView.mount(section, app, arg, wide.matches));
      } else if (section === 'search') {
        sessionMode(false, false);
        await renderSearch(arg, id);
      } else if (section === 'view') {
        sessionMode(false, false);
        await renderFile(arg, id, line);
      } else if (section === 'agent-files') {
        sessionMode(false, false);
        await (arg ? agentFiles.render(arg, line, id) : renderFiles(arts.AGENTS, id));
      } else {
        sessionMode(false, false);
        await renderFiles(arts.folder(arg.split('/').filter(Boolean).join('/')), id);
      }
    } catch (e) {
      if (id === renderId) {
        const tab = section === 'agent' ? 'agent' : section === 'voice' || DESK[section] ? section : 'artifacts';
        setChrome({ title: 'Dispatch', tab, back: tab === 'agent' && arg ? '#/agent' : null });
        app.classList.remove('full');
        shown = null;
        showError(e.message);
      }
    }
  }

  // ---- the sidebar's foot (a wide screen only): whether Dispatch is answering and on how many endpoints, and the
  // workers running, which the Agent section's badge counts too ----------------------------------------------------
  const SIDE_POLL_MS = 15000;
  const menuFoot = document.getElementById('menu-foot');
  const agentBadge = document.getElementById('agent-badge');

  async function sideFoot() {
    if (!wide.matches || document.hidden) return;
    const [status, workers] = await Promise.all([
      askVoice().catch(() => null),
      askWorkers().catch(() => null),
    ]);
    const lines = [];
    if (status) {
      const svc = status.service;
      const live = status.endpoints.filter((ep) => ep.enabled && ep.running).length;
      const [word, tone] = svc.answering ? ['Answering', 'ok'] : svc.loaded ? ['Not answering', 'warn'] : ['Stopped', 'off'];
      lines.push(h('a', { href: '#/voice' }, h('span', { class: `dot ${tone}` }),
        svc.answering ? `${word} · ${live} endpoint${live === 1 ? '' : 's'}` : word));
    }
    const running = workers ? workers.filter((w) => w.status === 'running') : [];
    if (running.length) {
      lines.push(h('a', { href: '#/agent' }, h('span', { class: 'spin' }),
        running.length === 1 ? `${running[0].label || 'a worker'} is working` : `${running.length} workers running`));
    }
    agentBadge.textContent = running.length || '';
    agentBadge.hidden = !running.length;
    agentBadge.classList.toggle('need', running.some((w) => w.needs));
    menuFoot.replaceChildren(...lines);
    menuFoot.hidden = !lines.length;
  }
  sideFoot();
  setInterval(sideFoot, SIDE_POLL_MS);
  wide.addEventListener('change', sideFoot);

  topSearch.addEventListener('input', () => searchFor(topSearch.value));
  topSearch.form.addEventListener('submit', (ev) => { ev.preventDefault(); searchFor(topSearch.value); });
  document.addEventListener('keydown', (ev) => { // ⌘K (Ctrl+K): the search box, on a wide screen
    if (ev.key.toLowerCase() === 'k' && (ev.metaKey || ev.ctrlKey) && wide.matches) {
      ev.preventDefault();
      topSearch.focus();
      topSearch.select();
    } else if (ev.key === 'Escape' && document.activeElement === topSearch) topSearch.blur();
  });

  window.addEventListener('hashchange', route);
  wide.addEventListener('change', () => { if (/^#\/(files|view|search|agent-files|schedule|settings)(\/|$)/.test(location.hash)) route(); }); // beside their list, or not
  glass.onchange(route); // into the touch layout or out of it (a tablet turned)
  document.addEventListener('visibilitychange', () => {
    sideFoot();
    if (!document.hidden && /^#\/agent(\/|$)/.test(location.hash)) {
      route();
    }
    if (!document.hidden && passRenew) passRenew();
    preload();
  });
  window.addEventListener('focus', preload); // a window left on screen while another one was used
  if (!location.hash || location.hash === '#') {
    history.replaceState(null, '', lastSection());
  }
  route().then(() => whenIdle(preload));

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js').catch(() => { /* needs https or localhost; the app works without it */ });
    navigator.serviceWorker.addEventListener('message', (ev) => { // a notification was tapped (sw.js)
      const page = ev.data && ev.data.open;
      if (typeof page === 'string' && page.startsWith('#/')) location.hash = page;
    });
  }
})();
