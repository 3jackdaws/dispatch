/* Notes viewer: a hash-routed client for /api. No build step; marked, DOMPurify and highlight.js are vendored. The
 * sections are in a menu that slides over from the left; the app opens on the last one used (Agent the first time).
 *   #/files/<enc folder>   folder listing (newest first)
 *   #/view/<enc file>      one file: markdown, html (full screen, in a sandboxed frame), image, pdf, text
 *   #/agent                an agent's current Claude Code session only (agent.js draws it), refreshed while open, with a
 *                          text box to type to the agent and the Sub-agents panel: its sub-agents, and the dispatch work
 *                          workers. The notes agent's; on the Mac itself (body.on-mac, server.py) a picker has the rest
 *   #/agent/worker/<id>    one worker's transcript in place of the conversation, with a box for a follow-up
 *   #/voice                Dispatch: its service (start, stop, restart) and each endpoint's mute and devices
 *   #/schedule             the timers, alarms and scheduled requests, counting down, each with a cancel button
 *   #/voice-input #/audio #/transcripts #/activity #/status
 *                          the desktop's tabs (desk.js), on the Mac itself only: Dispatch's settings and controls
 */
(() => {
  'use strict';

  const AV = window.agentView; // the Agent view (agent.js): one for the phone and the Mac
  const { h } = AV;
  const onMac = document.body.classList.contains('on-mac'); // the server says so (server.py, _local)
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
  const FILE_ICON = { folder: 'folder', markdown: 'note', html: 'code', image: 'image', pdf: 'file', text: 'note', binary: 'file' };
  const KIND_LABEL = { folder: 'Folder', markdown: 'Markdown', html: 'HTML', image: 'Image', pdf: 'PDF', text: 'Text', binary: 'File' };
  const LAST_SECTION = 'nv.section'; // localStorage: the section the app opens on
  const SECTION_HOME = { files: '#/files/', view: '#/files/', search: '#/files/', agent: '#/agent', house: '#/agent', workers: '#/agent', voice: '#/voice', schedule: '#/schedule' };
  const DESK = window.deskView.SECTIONS; // the desktop's tabs, {section: title} (desk.js)
  for (const section of Object.keys(DESK)) SECTION_HOME[section] = `#/${section}`;

  let pollTimer = null;
  let levelTimer = null; // the Voice page's level bars (followLevels)
  let renderId = 0; // guards against an old async render finishing after a newer route
  let passTimer = null; // renews the pass of the HTML note on screen
  let passExpires = 0; // unix seconds
  let passRenew = null; // renews it now, if it is close to running out (set while an HTML note is open)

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
    const res = await fetch(url, { credentials: 'same-origin', ...opts });
    if (res.status === 304) return res;
    if (res.status === 401) {
      throw new Error('Not authorised on this device. Open the link that includes ?token= once.');
    }
    if (!res.ok) {
      let msg = `Error ${res.status}`;
      try { msg = (await res.json()).error || msg; } catch (_) { /* not json */ }
      throw new Error(msg);
    }
    return res;
  }

  // ---- chrome: title, back button, actions, and the menu's current section ------------------------------

  function setChrome({ title, back = null, actions = [], tab = null }) {
    titleEl.textContent = title;
    document.title = title === 'Dispatch' ? 'Dispatch' : `${title} - Dispatch`;
    if (back) {
      backBtn.hidden = false;
      backBtn.onclick = () => { location.hash = back; };
    } else {
      backBtn.hidden = true;
      backBtn.onclick = null;
    }
    document.body.classList.toggle('has-back', !!back); // a section's own page has the large title, as the phone's apps
    actionsEl.replaceChildren(...actions.filter(Boolean)); // an action may be null (the picker, off the Mac)
    for (const a of [...menu.querySelectorAll('a'), ...tabbar.querySelectorAll('a')]) {
      a.classList.toggle('on', a.dataset.tab === tab);
      if (a.dataset.tab === tab) a.setAttribute('aria-current', 'page');
      else a.removeAttribute('aria-current');
    }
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
    const mine = Object.values(SECTION_HOME).includes(s) && (onMac || !DESK[s.slice(2)]);
    return mine ? s : SECTION_HOME.agent;
  }

  function showError(msg) {
    app.replaceChildren(h('div', { class: 'center' }, h('p', null, msg)));
  }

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
  let hud = { said: null, listen: null, work: null, ready: null, names: {} };
  let hudTimer = null; // ticks the working time

  function drawHud() {
    let parts = null;
    if (hud.listen) {
      const where = hud.names[hud.listen] || hud.listen;
      parts = [levelWave(hud.listen), h('b', null, 'Listening'), where ? h('span', { class: 'sep' }) : null,
        where ? h('span', null, `${where} mic`) : null];
    } else if (hud.work) {
      const w = hud.work;
      parts = [h('span', { class: 'spin' }), h('b', null, `${w.name} is working`),
        w.since ? h('span', { class: 'muted' }, AV.elapsed(Date.now() - w.since)) : null];
      const line = AV.stepLine(w.calls);
      if (line) parts.push(h('span', { class: 'sep' }), line);
    } else if (hud.ready) {
      parts = [h('span', { class: 'dot ok' }), h('span', null, hud.ready)];
    }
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
    clearInterval(hudTimer);
    hudTimer = hud.work && hud.work.since ? setInterval(drawHud, 1000) : null;
  }

  function resetHud() {
    hud = { said: null, listen: null, work: null, ready: null, names: hud.names };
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
    let d = null; // {text, partial, endpoint}: what is being said now, and on which endpoint
    const render = () => {
      const show = !!(d && (d.text || d.partial));
      const inBox = document.body.classList.contains('can-type');
      hud.said = inBox && show ? d : null;
      hud.listen = d ? d.endpoint || null : null;
      drawHud();
      if (show && !inBox) {
        bubble.replaceChildren(d.text + (d.text && d.partial ? ' ' : ''), h('span', { class: 'partial' }, d.partial));
      }
      const nearBottom = app.scrollHeight - app.scrollTop - app.clientHeight < 160;
      turn.hidden = !show || inBox;
      if (show && nearBottom) app.scrollTop = app.scrollHeight;
    };
    liveSrc = new EventSource('/api/voice/events');
    liveSrc.onmessage = (m) => {
      let ev;
      try { ev = JSON.parse(m.data); } catch (_) { return; }
      if (ev.event === 'voice') {
        if (ev.state === 'listening' && ev.agent && isMine(ev.agent)) {
          if (!d) d = { text: '', partial: '', endpoint: ev.endpoint || '' };
        } else d = null;
      } else if (ev.event === 'transcript') {
        if (!d) return;
        d = { ...d, text: ev.text || '', partial: ev.partial || '' };
      } else if (ev.event === 'submitted') {
        if (!d) return;
        const text = ev.text || d.text;
        d = null;
        if (text) hooks.submitted(text);
      } else if (ev.event === 'error' || ev.event === 'offline') {
        if (!d) return;
        d = null;
      } else return;
      render();
    };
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

  async function renderFolder(path, id) {
    setChrome({
      title: path ? baseName(path) : 'Dispatch',
      back: path ? `#/files/${enc(parentOf(path))}` : null,
      tab: 'files',
    });
    const data = await (await api(`/api/list?path=${enc(path)}`)).json();
    if (id !== renderId) return;
    app.replaceChildren(h('div', { class: 'column' }, path || wide.matches ? null : searchBox(''), crumbs(path),
      folderList(data.entries)));
    app.scrollTop = 0;
  }

  // ---- search: a box in the top bar on a wide screen, at the top of the notes folder on a phone; what it finds is
  // a list of rows as a folder's, each with the line it was found on (/api/search) --------------------------------
  let searchShow = null; // draws what a query finds, while the search page is open
  let searchTimer = null;

  function searchFor(q) {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      if (searchShow) {
        history.replaceState(null, '', `#/search/${enc(q)}`);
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
    setChrome({ title: 'Search', back: '#/files/', tab: 'files' });
    const results = h('div', { class: 'results' });
    const box = wide.matches ? null : searchBox(q); // on a wide screen, the top bar's is the box
    app.replaceChildren(h('div', { class: 'column' }, box, results));
    if (box) box.querySelector('input').focus();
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
        ? folderList(data.results, null, true)
        : h('p', { class: 'muted small' }, `Nothing has “${text.trim()}”.`));
    };
    await searchShow(q);
  }

  // a folder's entries as one well, a row each; the file open beside it (on a wide screen) is marked
  function folderList(entries, open = null, found = false) {
    const rows = entries.map((e) => h('a', {
      class: `row${e.path === open ? ' on' : ''}`,
      href: e.type === 'dir' ? `#/files/${enc(e.path)}` : `#/view/${enc(e.path)}`,
      'aria-current': e.path === open ? 'page' : null,
    },
      h('span', { class: `ftile ${e.kind}`, title: KIND_LABEL[e.kind] || 'File' }, AV.icon(FILE_ICON[e.kind] || 'file')),
      h('span', { class: 'main' },
        // a note by its title (its front matter's, or its first heading), its file name under it
        h('div', { class: 'name' }, e.title || e.name),
        h('div', { class: 'meta' },
          [found ? e.path : e.title ? e.name : KIND_LABEL[e.kind] || 'File', e.size != null ? fmtSize(e.size) : null,
            fmtWhen(e.mtime)].filter(Boolean).join(' · ')),
        e.match ? h('div', { class: 'found' }, e.match) : null), // a search's, or a link's, line
      h('span', { class: 'chev' }, '›')));
    return rows.length ? h('div', { class: 'list' }, rows) : h('p', { class: 'muted' }, 'Nothing here yet.');
  }

  // On a wide screen a file opens beside its folder's list, as a preview; on a phone it has the page to itself.
  // HTML and PDF fill the page either way.
  function besideFolder(parent, entries, path, view) {
    if (!wide.matches) return view;
    const list = h('aside', { class: 'fcol' }, crumbs(parent), folderList(entries, path));
    requestAnimationFrame(() => {
      const on = list.querySelector('.row.on');
      if (on) on.scrollIntoView({ block: 'nearest' });
    });
    return h('div', { class: 'split' }, list, h('div', { class: 'preview' }, view));
  }

  // ---- one file ------------------------------------------------------------------------------------------

  function renderMarkdown(text, dir) {
    const html = DOMPurify.sanitize(marked.parse(text, { gfm: true, breaks: false }));
    const body = h('div', { class: 'md' });
    body.innerHTML = html;
    for (const img of body.querySelectorAll('img')) {
      const src = img.getAttribute('src');
      if (isLocalRef(src)) img.setAttribute('src', rawUrl(resolveRel(dir, src.split('#')[0])));
    }
    for (const a of body.querySelectorAll('a[href]')) {
      const href = a.getAttribute('href');
      if (href.startsWith('#')) {
        a.addEventListener('click', (ev) => {
          ev.preventDefault();
          const target = document.getElementById(decodeURIComponent(href.slice(1)));
          if (target) target.scrollIntoView();
        });
      } else if (isLocalRef(href)) {
        const [p] = href.split('#');
        a.setAttribute('href', `#/view/${enc(resolveRel(dir, p))}`);
      } else {
        a.setAttribute('target', '_blank');
        a.setAttribute('rel', 'noopener noreferrer');
      }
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

  async function renderFile(path, id) {
    const parent = parentOf(path);
    const name = baseName(path);
    const listing = await (await api(`/api/list?path=${enc(parent)}`)).json();
    if (id !== renderId) return;
    const entry = listing.entries.find((e) => e.path === path);
    if (!entry) return showError('That file is not in the notes folder any more.');
    if (entry.type === 'dir') { location.hash = `#/files/${enc(path)}`; return; }

    const back = `#/files/${enc(parent)}`;
    // an HTML note opens under a pass for its folder (server.py), so its relative links work in the frame and in Raw
    const pass = entry.kind === 'html' ? await (await api(`/api/pass?path=${enc(path)}`)).json() : null;
    if (id !== renderId) return;
    const actions = [
      h('a', { class: 'btn', href: pass ? pass.url : rawUrl(path), target: '_blank', rel: 'noopener' }, 'Raw'),
      h('a', { class: 'btn', href: rawUrl(path, true) }, 'Download'),
    ];
    setChrome({ title: entry.title || name, back, actions, tab: 'files' });
    app.scrollTop = 0;

    if (entry.kind === 'html') {
      app.classList.add('full');
      const frame = h('iframe', { class: 'fill', src: pass.url, title: name, sandbox: NOTE_SANDBOX });
      app.replaceChildren(frame);
      watchPass(frame, path, pass, id);
      return;
    }
    app.classList.remove('full');

    const show = (view) => app.replaceChildren(besideFolder(parent, listing.entries, path, view));
    if (entry.kind === 'image') {
      show(h('div', { class: 'column' }, h('img', { class: 'image-view', src: rawUrl(path), alt: name })));
      return;
    }
    if (entry.kind === 'pdf') {
      app.classList.add('full');
      app.replaceChildren(h('iframe', { class: 'fill', src: rawUrl(path), title: name }));
      return;
    }
    if (entry.kind === 'binary' || (entry.size != null && entry.size > TEXT_LIMIT)) {
      show(h('div', { class: 'center' },
        h('p', null, entry.kind === 'binary' ? 'This file type cannot be shown here.' : 'This file is too large to show here.'),
        h('a', { class: 'btn primary', href: rawUrl(path, true) }, `Download ${fmtSize(entry.size)}`)));
      return;
    }

    const text = await (await api(rawUrl(path))).text();
    if (id !== renderId) return;
    if (entry.kind === 'markdown') {
      // the title is in the top bar; where it is and when it changed, here
      const body = renderMarkdown(text, parent);
      const note = h('div', { class: 'column reader' },
        h('div', { class: 'file-path' }, h('span', null, path),
          h('span', null, [`Edited ${fmtWhen(entry.mtime)}`, entry.size != null ? fmtSize(entry.size) : null].filter(Boolean).join(' · '))),
        body);
      if (wide.matches) show(h('div', { class: 'with-outline' }, note, noteSide(body, path, id)));
      else { note.append(noteSide(body, path, id, true)); show(note); }
    } else {
      show(h('pre', { class: 'text-view' }, text));
    }
    app.scrollTop = 0;
  }

  // Beside a note on a wide screen: its headings, the one being read marked, and the notes that link to it; on a phone
  // (below) under the note, the headings folded away until opened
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
    api(`/api/backlinks?path=${enc(path)}`).then((r) => r.json()).then((data) => {
      if (id !== renderId || !data.notes || !data.notes.length) return;
      linked.replaceChildren(h('p', { class: 'ohead' }, 'Linked from'),
        ...data.notes.map((n) => h('a', { class: 'blink', href: `#/view/${enc(n.path)}` },
          h('b', null, n.title || n.name), h('span', null, n.match))));
    }).catch(() => { /* no backlinks shown */ });
    return side;
  }

  // ---- agent: one agent's conversation (agent.js draws it) ---------------------------------------------------

  // The agent shown: null for the notes agent; on the Mac, the directory of another one picked (kept for next time)
  const AGENT_PICK = 'nv.agentDir';
  let agentDir = null;
  if (onMac) { try { agentDir = localStorage.getItem(AGENT_PICK) || null; } catch (_) { /* the notes agent */ } }
  const dirQuery = () => (agentDir ? `?dir=${enc(agentDir)}` : '');

  // an assistant's Markdown, as a note's but with every link opening outside the app
  function replyMarkdown(text) {
    const body = h('div', { class: 'md' });
    body.innerHTML = DOMPurify.sanitize(marked.parse(text, { gfm: true, breaks: false }));
    for (const a of body.querySelectorAll('a[href]')) { a.setAttribute('target', '_blank'); a.setAttribute('rel', 'noopener noreferrer'); }
    for (const el of body.querySelectorAll('pre code')) { try { hljs.highlightElement(el); } catch (_) { /* plain */ } }
    return body;
  }

  // what agent.js needs to draw a turn here; a worker's report links to its transcript (in the agent's conversation)
  const turnOpts = (opened, workerLink = (wid) => `#/agent/worker/${enc(wid)}`) =>
    ({ markdown: replyMarkdown, clock: fmtClock, opened, workerLink });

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
      a.directory.replace(/^\/Users\/[^/]+/, '~'))));
  }

  // the status pill in the top bar, as the desktop's: no session yet, working… or waiting
  function agentPill(data) {
    const text = !data.session ? (data.reason || 'no session yet') : data.busy ? 'working…' : 'waiting';
    return h('span', { class: `pill agent-pill${data.busy ? ' bad' : data.session ? ' ok' : ''}` }, text);
  }

  // An agent's conversation: only its current session (/api/agent; Dispatch says which it is, so no other session can be
  // opened), refreshed while open, with the Sub-agents panel (under it on a phone, beside it on a wide screen) and a
  // text box to type to the agent. The notes agent's, or on the Mac the one picked.
  async function renderAgent(id) {
    setChrome({ title: 'Agent', tab: 'agent' });
    let agents = [];
    if (onMac) {
      try { agents = (await (await api('/api/agents', { cache: 'no-store' })).json()).agents || []; } catch (_) { /* the notes agent */ }
      if (id !== renderId) return;
      if (agentDir && !agents.some((a) => a.directory === agentDir)) agentDir = null;
    }
    const picker = () => agentPicker(agents, () => route());
    const where = agentDir || (agents.find((a) => a.notes) || {}).directory || '';
    const named = agents.find((a) => a.directory === where);
    const who = where ? where.replace(/\/+$/, '').split('/').pop() : 'notes';
    if (onMac) {
      hud.ready = named && named.wake ? `Ready · say “${named.wake}”, or type` : 'Ready · type, or say its wake phrase';
      drawHud();
    }
    api('/api/voice/status', { cache: 'no-store' }).then((r) => r.json()).then((s) => {
      hud.names = Object.fromEntries((s.endpoints || []).map((e) => [e.id, e.name]));
    }).catch(() => { /* the endpoint's id stands for its name */ });
    const box = h('div', { class: 'chat' });
    const live = liveTurn();
    const panel = agentPanel(id);
    const screen = onMac && named && named.name
      ? h('div', { class: 'agent-where' }, h('code', { title: 'Run this in a terminal to watch or take over; ctrl-a d leaves it running' }, `screen -r ${named.name}`))
      : null;
    // on a wide screen, a bar over the conversation: whose it is, its state, its folder and screen, and the picker
    const ctx = h('div', { class: 'agent-ctx' });
    const drawCtx = (data) => ctx.replaceChildren(...[h('b', {}, who), agentPill(data), h('span', { class: 'grow' }),
      where ? h('code', {}, where.replace(/^\/Users\/[^/]+/, '~')) : null,
      named && named.name ? h('span', { title: 'Run screen -r with this in a terminal to watch or take over' }, `screen ${named.name}`) : null,
      picker()].filter(Boolean));
    app.replaceChildren(h('div', { class: 'agent-page' }, h('div', { class: 'agent-log' }, ctx, screen, box, live), panel.node));
    let etag = null;
    let showing = SHOW_LAST;
    let first = true;
    let last = null;
    const opened = new Set(); // the tool runs and Bash calls open, kept open as the conversation is redrawn

    // A prompt sent to the notes agent shows in its conversation at once, as pending: a typed one when it is sent, a
    // spoken one when it is submitted. draw drops it once the transcript has it (a user turn after the ones there were
    // when it was sent), or after a while if the transcript never does.
    const PENDING_MS = 2 * 60_000;
    const words = (s) => s.split(/\s+/).join(' ');
    let waiting = []; // {text, after: the user turns there were when sent, at}
    const addPending = (text) => {
      const p = { text, after: last ? last.turns.filter((t) => t.role === 'user').length : 0, at: Date.now() };
      waiting.push(p);
      if (last) draw(last);
      return p;
    };
    const dropPending = (p) => {
      waiting = waiting.filter((x) => x !== p);
      if (last) draw(last);
    };
    const onSubmitted = (text) => {
      addPending(text);
      app.scrollTop = app.scrollHeight;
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
        refresh(false);
      }, 1000);
    };

    // the bubble for what's being dictated to the agent shown
    startLive(live, (dir) => (where ? AV.sameDir(dir, where) : /(^|\/)notes\/?$/.test(dir)), { submitted: onSubmitted });

    const draw = (data) => {
      if (wide.matches) drawCtx(data);
      setChrome({ title: 'Agent', tab: 'agent', actions: wide.matches ? [] : [picker(), agentPill(data)] });
      const turns = data.turns;
      const users = turns.filter((t) => t.role === 'user');
      waiting = waiting.filter((p) => Date.now() - p.at < PENDING_MS
        && !users.slice(p.after).some((t) => words(t.text).includes(words(p.text))));
      const start = Math.max(0, turns.length - showing);
      const nodes = [];
      if (start > 0) {
        nodes.push(h('button', { class: 'btn more', onclick: () => { showing += SHOW_LAST; last = null; refresh(true); } },
          `Show ${Math.min(start, SHOW_LAST)} earlier`));
      }
      for (const t of turns.slice(start)) nodes.push(AV.turnNode(t, turnOpts(opened)));
      for (const p of waiting) nodes.push(h('div', { class: 'turn user pending' }, h('div', { class: 'bubble' }, p.text)));
      if (data.busy) nodes.push(h('div', { class: 'working' }, h('span', { class: 'spin' }), 'Working…'));
      // the message box's status row: how long since the last prompt, and the steps since
      const lastUser = turns.map((t) => t.role === 'user' && !t.report).lastIndexOf(true);
      hud.work = data.busy ? {
        name: who,
        since: lastUser >= 0 && turns[lastUser].time ? Date.parse(turns[lastUser].time) : null,
        calls: turns.slice(lastUser + 1).flatMap((t) => (t.role === 'assistant' && t.calls) || []),
      } : null;
      drawHud();
      if (!turns.length && !waiting.length) {
        nodes.push(h('p', { class: 'muted empty' }, 'Nothing yet: say the agent\'s wake phrase, a request, then the submit word, or type below.'));
      }
      box.replaceChildren(...nodes);
      panel.subagents(data.subagents || []);
    };

    const refresh = async (force = false) => {
      if (document.hidden && !force) return;
      try {
        const res = await api(`/api/agent${dirQuery()}`, { headers: etag && !force ? { 'If-None-Match': etag } : {}, cache: 'no-store' });
        if (id !== renderId) return;
        if (res.status === 304) return;
        const data = await res.json();
        etag = res.headers.get('ETag');
        const nearBottom = app.scrollHeight - app.scrollTop - app.clientHeight < 160;
        const moved = last && last.session !== data.session; // the agent is in a new session: start at its end
        draw(data);
        last = data;
        if (first || nearBottom || moved) app.scrollTop = app.scrollHeight;
        first = false;
      } catch (e) {
        if (id === renderId && !last) showError(e.message);
      }
    };

    await refresh(true);
    if (id !== renderId) return;
    stopPolling();
    pollTimer = setInterval(() => {
      refresh(false);
      panel.workers();
    }, POLL_MS);
    levelTimer = followLevels(id); // the status row's level bars, while it listens
    setupPrompt(id, where, quickPoll, (text) => {
      // shown as it is sent; the returned function takes it back if the send fails
      const p = addPending(text);
      app.scrollTop = app.scrollHeight;
      return () => dropPending(p);
    });
  }

  // ---- the text box: typed to the notes agent as if it came by voice from the phone (POST /api/voice/prompt) ----
  // It goes to the agent's current session, the one on screen; Dispatch picks the agent and checks the phone endpoint
  // may use it. The reply shows in the conversation, and is heard on the phone as a voice prompt's is. On the Mac it goes
  // as Dispatch's own page sent it (POST /api/voice/desk-prompt, from the Mac's endpoint), to the agent shown.

  let promptFor = null; // {id, sent, pending, url}: the conversation on screen, the notes agent's or a worker's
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
    promptText.style.height = `${Math.min(promptText.scrollHeight + 2, 132)}px`;
  }

  async function setupPrompt(id, directory, sent, pending) {
    promptFor = { id, sent, pending };
    if (onMac) { // Dispatch checks the agent and the Mac's endpoint when it is sent
      promptFor.url = '/api/voice/desk-prompt';
      promptFor.body = (text) => ({ directory, text });
      promptText.disabled = false;
      promptText.placeholder = 'Type to the agent, then Enter';
      setPromptNote(null);
      syncPrompt();
      return;
    }
    let info;
    try {
      const res = await fetch('/api/voice/prompt', { credentials: 'same-origin', cache: 'no-store' });
      info = await res.json().catch(() => ({}));
      if (res.status === 401) info = { reason: 'Not authorised on this device.' };
    } catch (_) {
      info = { reason: 'The notes viewer is not answering.' };
    }
    if (id !== renderId) return;
    promptText.disabled = !info.allowed;
    promptText.placeholder = info.allowed ? 'Type to the agent' : `Can't type: ${info.reason || 'Dispatch is not answering'}`;
    setPromptNote(null);
    syncPrompt();
  }

  promptText.addEventListener('input', () => { fitPrompt(); syncPrompt(); });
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
      await voiceControl(at.url || '/api/voice/prompt', at.body ? at.body(text) : { text });
      promptText.value = '';
      fitPrompt();
      if (at.id === renderId) at.sent();
    } catch (e) {
      unpend();
      if (at.id === renderId) setPromptNote(`Not sent: ${e.message}`, true);
    }
    sending = false;
    syncPrompt();
  });

  // Keyboard-safe: while the text box has the keyboard, the page is the part of the screen above it (iOS leaves the
  // page under the keyboard), so the box stays in view; the conversation keeps its bottom in view if it was there.
  function fitViewport() {
    const vv = window.visualViewport;
    if (!vv) return;
    const s = document.body.style;
    const atBottom = app.scrollHeight - app.scrollTop - app.clientHeight < 160;
    const kb = document.activeElement === promptText && vv.height < window.innerHeight - 40;
    if (kb) {
      s.top = `${vv.offsetTop}px`;
      s.bottom = 'auto';
      s.height = `${vv.height}px`;
    } else {
      s.top = s.bottom = s.height = '';
    }
    document.body.classList.toggle('kb', kb); // the tab bar is under the keyboard: the composer sits on it instead
    if (atBottom) app.scrollTop = app.scrollHeight;
  }
  if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', fitViewport);
    window.visualViewport.addEventListener('scroll', fitViewport);
  }
  // the composer floats over the page: the page leaves its height free at the bottom (app.css, --dock-h)
  const micbar = document.querySelector('.micbar');
  if (window.ResizeObserver) {
    new ResizeObserver(() => document.body.style.setProperty('--dock-h', `${micbar.offsetHeight}px`)).observe(micbar);
  }
  promptText.addEventListener('focus', () => setTimeout(fitViewport, 50));
  promptText.addEventListener('blur', () => setTimeout(fitViewport, 50));

  // ---- the Sub-agents panel, and a worker's transcript --------------------------------------------------------
  // The session's sub-agents, then the dispatch work workers reporting to the agent (/api/voice/workers), each a card
  // (agent.js entryCard). A worker's card opens its transcript in place of the conversation, which a follow-up can be
  // typed to while its session is up; a sub-agent's card opens its report.

  const WORKER_POLL_MS = 2000; // a worker's transcript while it is open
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
    const node = h('aside', { class: `agent-panel${open ? ' open' : ''}` }, head, list);
    let runs = [];
    let jobs = [];
    let shown = '';
    const expanded = new Set(); // the sub-agents whose report is open
    const draw = () => {
      const key = JSON.stringify([runs, jobs, [...expanded]]) + Math.floor(Date.now() / 60_000); // the ages move on too
      if (key === shown) return;
      shown = key;
      const running = AV.runningCount(runs, jobs);
      count.textContent = running ? `${running} running` : runs.length + jobs.length ? 'none running' : 'none';
      count.className = `pill${running ? ' running' : ''}`;
      const cards = [
        ...runs.map((r) => {
          const key = r.id || r.description;
          const report = expanded.has(key)
            ? h('div', { class: 'sub-report' }, r.report ? renderMarkdown(r.report, '') : h('p', { class: 'meta' }, r.status === 'running' ? 'Still running.' : 'No report.'))
            : null;
          return AV.entryCard(AV.subagentFacts(r), (e) => {
            if (e && e.target.closest && e.target.closest('.sub-report')) return;
            if (expanded.has(key)) expanded.delete(key); else expanded.add(key);
            draw();
          }, report);
        }),
        ...jobs.map(workerCard),
      ];
      list.replaceChildren(...(cards.length ? cards
        : [h('li', { class: 'empty' }, 'None yet: the sub-agents Claude Code starts in this session show here, and the workers dispatch work starts for it.')]));
    };
    head.onclick = () => {
      open = !open;
      node.classList.toggle('open', open);
      head.setAttribute('aria-expanded', String(open));
      try { localStorage.setItem(PANEL_OPEN, open ? '1' : '0'); } catch (_) { /* not remembered */ }
    };
    // A worker's card; on the Mac, one that is no longer working has an X that dismisses it (takes it off the list)
    const workerCard = (w) => {
      const f = AV.workerFacts(w);
      const card = AV.entryCard(f, () => { location.hash = `#/agent/worker/${enc(w.id)}`; });
      if (onMac && f.dismissable) {
        card.querySelector('.top').append(h('button', {
          type: 'button', class: 'dismiss', title: 'Dismiss: take it off the list', 'aria-label': `Dismiss ${f.title}`,
          onkeydown: (e) => e.stopPropagation(), // Enter on the X isn't Enter on the card
          onclick: async (e) => {
            e.stopPropagation();
            const res = await fetch(`/api/desk/v1/workers/${enc(w.id)}/dismiss`, { method: 'POST', headers: CONTROL_HEADERS, body: '{}' });
            if (!res.ok) alert((await res.json().catch(() => ({}))).error || `HTTP ${res.status}`);
            workers();
          },
        }, '×'));
      }
      return card;
    };
    const workers = async () => {
      if (document.hidden) return;
      try { jobs = await workersJson(); } catch (_) { return; }
      if (id === renderId) draw();
    };
    draw();
    workers();
    return { node, workers, subagents: (list) => { runs = list; draw(); } };
  }

  const workersJson = async () => (await (await api(`/api/voice/workers${dirQuery()}`, { cache: 'no-store' })).json()).workers || [];

  // A worker's transcript in place of the conversation (the desktop's viewer): "Worker: title · status" at the top,
  // back to the conversation, and the text box to the worker while it takes a follow-up.
  async function renderWorker(wid, id) {
    const back = h('button', { type: 'button', class: 'btn', onclick: () => { location.hash = '#/agent'; } }, '← Conversation');
    setChrome({ title: 'Agent', tab: 'agent', actions: [back] });
    const head = h('div', { class: 'worker-head' });
    const box = h('div', { class: 'chat' });
    app.replaceChildren(head, box);
    let shown = '';
    let first = true;
    let pending = []; // follow-ups sent, shown until the transcript has them
    let last = null;
    const opened = new Set(); // the tool runs and Bash calls open, kept open as the transcript is redrawn
    const draw = (w) => {
      const f = AV.workerFacts(w);
      head.replaceChildren(...[
        h('div', { class: 'viewhead' }, h('span', { class: `dot ${f.dot}`, title: w.status }),
          h('span', { class: 'clip' }, `Worker: ${f.title} · ${w.status}`)),
        h('div', { class: 'meta' }, f.meta),
        f.doing && !w.busy ? h('div', { class: `doing${f.dot === 'bad' ? ' bad' : ''}` }, f.doing) : null].filter(Boolean));
      const users = w.messages.filter((m) => m.role === 'user').map((m) => m.text).join('\n');
      pending = pending.filter((p) => Date.now() - p.at < 120_000 && !users.includes(p.text));
      const nodes = AV.workerTurns(w.messages, turnOpts(opened));
      if (!w.messages.length) nodes.push(h('p', { class: 'muted' }, 'Nothing yet.'));
      for (const p of pending) nodes.push(h('div', { class: 'turn user pending' }, h('div', { class: 'bubble' }, p.text)));
      if (w.busy) nodes.push(h('div', { class: 'working' }, h('span', { class: 'spin' }), w.doing ? `Working: ${w.doing}` : 'Working…'));
      box.replaceChildren(...nodes);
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
        w = await (await api(`/api/voice/workers/${enc(wid)}${dirQuery()}`, { cache: 'no-store' })).json();
      } catch (e) {
        if (id === renderId && !last) throw e;
        return;
      }
      if (id !== renderId) return;
      const key = JSON.stringify(w) + pending.length;
      if (key === shown && !force) return;
      shown = key;
      last = w;
      const nearBottom = app.scrollHeight - app.scrollTop - app.clientHeight < 160;
      draw(w);
      if (first || nearBottom) app.scrollTop = app.scrollHeight;
      first = false;
    };
    promptFor = {
      id, url: `/api/voice/workers/${enc(wid)}/tell${dirQuery()}`, note: true,
      sent: () => refresh(true),
      pending: (text) => {
        const p = { text, at: Date.now() };
        pending.push(p);
        if (last) draw(last);
        app.scrollTop = app.scrollHeight;
        return () => { pending = pending.filter((x) => x !== p); if (last) draw(last); };
      },
    };
    setPromptNote(null);
    await refresh(true);
    if (id !== renderId) return;
    stopPolling();
    pollTimer = setInterval(() => refresh(false), WORKER_POLL_MS);
  }

  // ---- voice: Dispatch's service, and each audio endpoint's mute and devices -----------------------

  const VOICE_POLL_MS = 5000;
  const LEVEL_MS = 150; // the level bars: how often they follow the microphones
  const SYSTEM_DEFAULT = 'System default';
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

  // an endpoint as one row: its tile, name and state, then its microphone, speaker and the mute switch (one line on a
  // wide screen); a device's message shows only when something is wrong with it
  function endpointRow(ep, devices, on, change) {
    const muted = !ep.enabled;
    const state = ep.voice ? ep.voice.state : 'not listening';
    const [cls, word, tone] = muted ? ['muted', 'muted', 'bad'] : !ep.running ? ['offline', 'offline', 'off']
      : ['listening', 'hearing', 'recording'].includes(state) ? ['listening', state, 'ok'] : ['idle', state, 'running'];
    const [ico, what] = EP_KIND[ep.kind] || ['home', ep.kind];
    const pick = (side, label) => {
      const names = (side === 'input' ? devices.inputs : devices.outputs).filter((n) => n !== SYSTEM_DEFAULT);
      const current = ep[side];
      const options = [SYSTEM_DEFAULT, ...names];
      if (!options.includes(current)) options.push(current); // a device that is not connected keeps its place
      const gone = (o) => o !== SYSTEM_DEFAULT && !names.includes(o);
      const select = h('select', {
        class: 'pick',
        'aria-label': `${ep.name} ${label.toLowerCase()}`,
        disabled: !on || null,
        onchange: (ev) => change(ep.id, { [side]: ev.target.value }),
      }, options.map((o) => h('option', { value: o, selected: o === current || null },
        o === current && gone(o) ? `${o} (not connected)` : o)));
      const st = ep.state && ep.state[side];
      const msg = st && st.state !== 'ok' && st.state !== 'idle' && st.message;
      return h('label', { class: 'field', title: label },
        h('span', { class: 'field-ico' }, AV.icon(side === 'input' ? 'mic' : 'speaker')), select,
        msg ? h('span', { class: 'meta field-msg' }, msg) : null);
    };
    return h('div', { class: `ep ${cls}` },
      h('div', { class: 'ep-top' },
        h('span', { class: 'tile' }, AV.icon(ico)),
        h('div', { class: 'ep-name' }, h('b', null, ep.name), h('span', null, what)),
        cls === 'listening' ? levelWave(ep.id) : null,
        h('span', { class: `pill ${tone}` }, word)),
      h('div', { class: 'ep-fields' },
        ep.kind === 'web'
          ? h('p', { class: 'meta ep-web' }, 'Its microphone and speaker are this app\'s page (the mic button).')
          : [pick('input', 'Microphone'), pick('output', 'Speaker')],
        h('label', { class: 'switch' },
          h('span', null, 'Muted'),
          h('input', {
            type: 'checkbox',
            role: 'switch',
            checked: muted || null,
            disabled: !on || null,
            onchange: (ev) => change(ep.id, { enabled: !ev.target.checked }),
          }),
          h('span', { class: 'track' }))));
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

  // a timer, alarm or scheduled request: its kind and when it is due on top, what and where under it, the time left
  // large on the right; one due within a few minutes is tinted (SCHED_SOON), as the countdown ticks too
  const SCHED_KIND = { timer: ['Timer', 'clock'], alarm: ['Alarm', 'alarm'], action: ['Scheduled request', 'bolt'] };
  const SCHED_SOON = 180; // s
  function dueText(due, now = Date.now()) {
    const d = new Date(due), time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    return d.toDateString() === new Date(now).toDateString() ? time
      : `${d.toLocaleDateString([], { weekday: 'short' })} ${time}`;
  }
  function scheduleRow(e, on, cancel) {
    const what = e.label || (e.kind === 'action' ? e.prompt : e.kind) || e.kind;
    const [kind, ico] = SCHED_KIND[e.kind] || [e.kind, 'clock'];
    const left = (e.due - Date.now()) / 1000;
    const facts = [e.endpoint_name || e.endpoint, e.action === 'prompt' ? `to ${e.target}` : null,
      e.every ? `repeats ${e.every}` : null].filter(Boolean).join(' · ');
    return h('div', { class: `sitem ${e.kind}${left < SCHED_SOON ? ' soon' : ''}` },
      h('div', { class: 's-top' }, h('span', { class: 'tile' }, AV.icon(ico)),
        h('span', { class: 'sk' }, kind), h('span', { class: 's-due' }, dueText(e.due))),
      h('div', { class: 'stitle' }, what),
      e.label && e.kind === 'action' && e.prompt ? h('div', { class: 'meta' }, e.prompt) : null,
      h('div', { class: 's-foot' }, h('span', { class: 'meta' }, facts),
        h('button', {
          class: 'btn danger ghost',
          disabled: !on || null,
          onclick: () => cancel(e.id, what),
        }, 'Cancel')),
      h('div', { class: 'sright' },
        h('span', { class: 'sched-left', 'data-due': String(e.due) }, leftText(left))));
  }
  function scheduleView(sched, note, cancel) {
    const on = !sched.error;
    return h('div', { class: 'column' },
      h('p', { class: 'lede' }, 'Timers, alarms and scheduled requests, set by voice. They ring on the endpoint that set them.'),
      note ? h('p', { class: 'note small' }, note) : null,
      sched.entries.length
        ? h('div', { class: 'list' }, sched.entries.map((e) => scheduleRow(e, on, cancel)))
        : h('p', { class: 'muted small' }, sched.error || 'No timers, alarms or scheduled requests. Set them by voice.'));
  }

  async function renderSchedule(id) {
    setChrome({ title: 'Schedule', tab: 'schedule' });
    let shown = null; // the schedule's JSON as last drawn, so an unchanged poll doesn't redraw the page
    let last = null;
    let note = ''; // what the last cancel answered, if it failed

    const draw = () => { if (last) app.replaceChildren(scheduleView(last, note, cancel)); };

    const load = async (force = false) => {
      if (document.hidden && !force) return;
      let sched;
      try {
        sched = await (await api('/api/voice/schedule', { cache: 'no-store' })).json();
      } catch (e) {
        sched = { entries: [], error: e.message };
      }
      if (id !== renderId) return;
      const now = Date.now();
      // what is left changes at every poll, so the key leaves it out; a due time moves only if the entry did
      const entries = (sched.entries || []).map(({ left, ...e }) => ({ ...e, due: Math.round((now + left * 1000) / 1000) * 1000 }));
      const data = { entries, error: sched.error || null };
      const key = JSON.stringify(data);
      if (!force && key === shown) return;
      shown = key;
      last = data;
      draw();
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

    await load(true);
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

  function voiceView(data, busy, note, act, change, live) {
    const on = data.service.answering;
    const devices = data.devices || { inputs: [], outputs: [] };
    return h('div', { class: 'column' },
      on ? live.el : null,
      serviceCard(data, busy, act),
      note ? h('p', { class: 'note small' }, note) : null,
      h('h2', { class: 'section' }, 'Endpoints'),
      h('p', { class: 'muted small lede' }, on
        ? 'Muted closes the endpoint\'s microphone and refuses what it hears. It says "Muted" on its speaker, and "Unmuted" when it is back.'
        : 'Dispatch is not answering. Start it to change these.'),
      data.endpoints.length
        ? h('div', { class: 'list eps' }, data.endpoints.map((ep) => endpointRow(ep, devices, on, change)))
        : h('p', { class: 'muted' }, 'No endpoints.'));
  }

  async function renderVoice(id) {
    setChrome({ title: 'Voice', tab: 'voice' });
    let last = null; // the status as it was last drawn
    let shown = null; // its JSON, so an unchanged poll doesn't redraw the page
    let note = ''; // what the last action said
    let busy = false; // a service action is in flight
    const live = liveWell();

    const draw = () => {
      if (!last) return;
      live.names(last.endpoints);
      app.replaceChildren(voiceView(last, busy, note, act, change, live));
    };

    const load = async (force = false) => {
      if (document.hidden && !force) return;
      try {
        const data = await (await api('/api/voice/status', { cache: 'no-store' })).json();
        if (id !== renderId) return;
        const key = JSON.stringify(data);
        const picking = document.activeElement && document.activeElement.tagName === 'SELECT';
        if (!force && (key === shown || picking)) return; // don't close an open device list under the finger
        shown = key;
        last = data;
        draw();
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
        note = r.ok ? DONE[name] : `Could not ${name} it: ${r.output || 'see the notes viewer log'}`;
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

    await load(true);
    stopPolling();
    pollTimer = setInterval(() => load(false), VOICE_POLL_MS);
    levelTimer = followLevels(id);
    stopLive();
    liveSrc = new EventSource('/api/voice/events'); // closed with the page (route, stopLive)
    liveSrc.onmessage = (m) => {
      try { live.event(JSON.parse(m.data)); } catch (_) { /* not an event */ }
    };
  }

  // ---- router --------------------------------------------------------------------------------------------

  function parseHash() {
    const raw = location.hash.replace(/^#\/?/, '');
    const slash = raw.indexOf('/');
    const section = slash === -1 ? raw : raw.slice(0, slash);
    const rest = slash === -1 ? '' : raw.slice(slash + 1);
    let arg = '';
    try { arg = decodeURIComponent(rest); } catch (_) { arg = rest; }
    return { section: section || 'files', arg };
  }

  // the phone's microphone (phone.js) is only there while an agent's conversation is open, and the text box while the
  // notes agent's is, or a worker's (then without the microphone: speech goes to the agent, never to a worker)
  function sessionMode(inSession, canType, toWorker = false) {
    document.body.classList.toggle('can-type', canType);
    document.body.classList.toggle('to-worker', toWorker);
    if (!canType) promptFor = null;
    if (document.body.classList.contains('in-session') !== inSession) {
      document.body.classList.toggle('in-session', inSession);
      window.dispatchEvent(new CustomEvent('dispatch:session', { detail: inSession }));
    }
  }

  async function route() {
    const id = ++renderId;
    stopPolling();
    stopLive();
    resetHud();
    window.deskView.stop();
    searchShow = null;
    closeMenu();
    app.classList.remove('full');
    const { section } = parseHash();
    let { arg } = parseHash();
    rememberSection(section);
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
        setChrome({ title: DESK[section], tab: section });
        if (!onMac) throw new Error('This is only on the Mac itself.');
        window.deskView.mount(section, app);
      } else if (section === 'search') {
        sessionMode(false, false);
        await renderSearch(arg, id);
      } else if (section === 'view') {
        sessionMode(false, false);
        await renderFile(arg, id);
      } else {
        sessionMode(false, false);
        await renderFolder(arg, id);
      }
    } catch (e) {
      if (id === renderId) {
        const tab = section === 'agent' ? 'agent' : ['voice', 'schedule'].includes(section) || DESK[section] ? section : 'files';
        setChrome({ title: 'Dispatch', tab, back: tab === 'agent' && arg ? '#/agent' : null });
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
      api('/api/voice/status', { cache: 'no-store' }).then((r) => r.json()).catch(() => null),
      workersJson().catch(() => null),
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
  wide.addEventListener('change', () => { if (location.hash.startsWith('#/view/')) route(); }); // beside its folder, or not
  document.addEventListener('visibilitychange', () => {
    sideFoot();
    if (!document.hidden && /^#\/agent(\/|$)/.test(location.hash)) {
      route();
    }
    if (!document.hidden && passRenew) passRenew();
  });
  if (!location.hash || location.hash === '#') {
    history.replaceState(null, '', lastSection());
  }
  route();

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js').catch(() => { /* needs https or localhost; the app works without it */ });
  }
})();
