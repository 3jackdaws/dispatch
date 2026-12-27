/* Notes viewer: a hash-routed client for /api. No build step; marked, DOMPurify and highlight.js are vendored. The
 * sections are in a menu that slides over from the left; the app opens on the last one used (Agent the first time).
 *   #/files/<enc folder>   folder listing (newest first)
 *   #/view/<enc file>      one file: markdown, html (full screen, in a sandboxed frame), image, pdf, text
 *   #/agent                the notes agent's current Claude Code session only, refreshed while open, with a text box to
 *                          type to the agent and the Sub-agents panel: its sub-agents, and the dispatch work workers
 *   #/agent/worker/<id>    one worker's transcript in place of the conversation, with a box for a follow-up
 *   #/voice                Dispatch: its service (start, stop, restart) and each endpoint's mute and devices
 *   #/schedule             the timers, alarms and scheduled requests, counting down, each with a cancel button
 */
(() => {
  'use strict';

  const app = document.getElementById('app');
  const titleEl = document.getElementById('title');
  const backBtn = document.getElementById('back');
  const actionsEl = document.getElementById('actions');
  const menu = document.getElementById('menu');
  const menuBtn = document.getElementById('menu-btn');
  const scrim = document.getElementById('scrim');
  const promptForm = document.getElementById('prompt');
  const promptText = document.getElementById('prompt-text');
  const promptSend = document.getElementById('prompt-send');
  const promptNote = document.getElementById('prompt-note');

  const POLL_MS = 4000;
  const PASS_RENEW_MS = 5 * 60_000; // an HTML note's pass is renewed this long before it runs out (server.py)
  // an HTML note runs in a sandbox with no allow-same-origin (server.py, NOTE_SANDBOX): no cookie, no storage, no /api
  const NOTE_SANDBOX = 'allow-scripts allow-forms allow-modals allow-popups allow-downloads';
  const SHOW_LAST = 150; // turns rendered at once in a session; earlier ones load on request
  const TEXT_LIMIT = 2_000_000;
  const BADGE = { folder: 'DIR', markdown: 'MD', html: 'HTML', image: 'IMG', pdf: 'PDF', text: 'TXT', binary: 'BIN' };
  const KIND_LABEL = { folder: 'Folder', markdown: 'Markdown', html: 'HTML', image: 'Image', pdf: 'PDF', text: 'Text', binary: 'File' };
  const LAST_SECTION = 'nv.section'; // localStorage: the section the app opens on
  const SECTION_HOME = { files: '#/files/', view: '#/files/', agent: '#/agent', house: '#/agent', workers: '#/agent', voice: '#/voice', schedule: '#/schedule' };

  let pollTimer = null;
  let renderId = 0; // guards against an old async render finishing after a newer route
  let passTimer = null; // renews the pass of the HTML note on screen
  let passExpires = 0; // unix seconds
  let passRenew = null; // renews it now, if it is close to running out (set while an HTML note is open)

  // ---- small helpers -------------------------------------------------------------------------------------

  function h(tag, props, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v == null || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else if (k === 'html') el.innerHTML = v;
      else el.setAttribute(k, v === true ? '' : String(v));
    }
    for (const c of kids.flat()) {
      if (c == null || c === false) continue;
      el.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return el;
  }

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
    actionsEl.replaceChildren(...actions);
    for (const a of menu.querySelectorAll('a')) {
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
    (menu.querySelector('a.on') || menu.querySelector('a')).focus();
  }

  function closeMenu(refocus = true) {
    if (!menuOpen()) return;
    const inside = menu.contains(document.activeElement);
    menu.classList.remove('open', 'dragging');
    menu.style.transform = '';
    scrim.classList.remove('open');
    menuBtn.setAttribute('aria-expanded', 'false');
    if (refocus && inside) menuBtn.focus();
  }

  menuBtn.addEventListener('click', () => (menuOpen() ? closeMenu() : openMenu()));
  scrim.addEventListener('click', () => closeMenu());
  // a link closes it, also one to the section already shown (no hashchange then)
  menu.addEventListener('click', (ev) => { if (ev.target.closest('a')) closeMenu(); });
  document.addEventListener('keydown', (ev) => {
    if (!menuOpen()) return;
    if (ev.key === 'Escape') {
      ev.preventDefault();
      closeMenu();
    } else if (ev.key === 'Tab') { // focus stays in the menu while it is open
      const links = [...menu.querySelectorAll('a')];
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
    return Object.values(SECTION_HOME).includes(s) ? s : SECTION_HOME.agent;
  }

  function showError(msg) {
    app.replaceChildren(h('div', { class: 'center' }, h('p', null, msg)));
  }

  function stopPolling() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = null;
    clearTimeout(passTimer);
    passTimer = null;
    passRenew = null;
  }

  // what's being said to the notes agent, as a speech bubble after its conversation (as the web UI shows it): an agent
  // wake starts it, stopping without sending drops it; once sent, it becomes a pending message in the conversation
  let liveSrc = null;

  function stopLive() {
    if (liveSrc) liveSrc.close();
    liveSrc = null;
  }

  function startLive(turn, isMine, hooks) {
    stopLive();
    const bubble = turn.querySelector('.bubble');
    let d = null; // {text, partial}: what is being said now
    const render = () => {
      const show = !!(d && (d.text || d.partial));
      if (show) {
        bubble.replaceChildren(d.text + (d.text && d.partial ? ' ' : ''), h('span', { class: 'partial' }, d.partial));
      }
      const nearBottom = app.scrollHeight - app.scrollTop - app.clientHeight < 160;
      turn.hidden = !show;
      if (show && nearBottom) app.scrollTop = app.scrollHeight;
    };
    liveSrc = new EventSource('/api/voice/events');
    liveSrc.onmessage = (m) => {
      let ev;
      try { ev = JSON.parse(m.data); } catch (_) { return; }
      if (ev.event === 'voice') {
        if (ev.state === 'listening' && ev.agent && isMine(ev.agent)) {
          if (!d) d = { text: '', partial: '' };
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

  function crumbs(path) {
    const parts = path.split('/').filter(Boolean);
    const nodes = [h('a', { href: '#/files/' }, 'Notes')];
    let acc = '';
    for (const p of parts) {
      acc = acc ? `${acc}/${p}` : p;
      nodes.push(' / ', h('a', { href: `#/files/${enc(acc)}` }, p));
    }
    return h('div', { class: 'crumbs' }, ...nodes);
  }

  async function renderFolder(path, id) {
    setChrome({
      title: path ? baseName(path) : 'Dispatch',
      back: path ? `#/files/${enc(parentOf(path))}` : null,
      tab: 'files',
    });
    const data = await (await api(`/api/list?path=${enc(path)}`)).json();
    if (id !== renderId) return;
    const rows = data.entries.map((e) => h('a', {
      class: 'row',
      href: e.type === 'dir' ? `#/files/${enc(e.path)}` : `#/view/${enc(e.path)}`,
    },
      h('span', { class: `badge ${e.kind}` }, BADGE[e.kind] || 'FILE'),
      h('span', { class: 'main' },
        // a note by its title (its front matter's, or its first heading), its file name under it
        h('div', { class: 'name' }, e.title || e.name),
        h('div', { class: 'meta' },
          [e.title ? e.name : KIND_LABEL[e.kind] || 'File', e.size != null ? fmtSize(e.size) : null, fmtWhen(e.mtime)]
            .filter(Boolean).join(' · '))),
      h('span', { class: 'chev' }, '›')));
    app.replaceChildren(h('div', { class: 'column' },
      crumbs(path),
      rows.length ? h('div', { class: 'list' }, rows) : h('p', { class: 'muted' }, 'Nothing here yet.')));
    app.scrollTop = 0;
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

    if (entry.kind === 'image') {
      app.replaceChildren(h('div', { class: 'column' }, h('img', { class: 'image-view', src: rawUrl(path), alt: name })));
      return;
    }
    if (entry.kind === 'pdf') {
      app.classList.add('full');
      app.replaceChildren(h('iframe', { class: 'fill', src: rawUrl(path), title: name }));
      return;
    }
    if (entry.kind === 'binary' || (entry.size != null && entry.size > TEXT_LIMIT)) {
      app.replaceChildren(h('div', { class: 'center' },
        h('p', null, entry.kind === 'binary' ? 'This file type cannot be shown here.' : 'This file is too large to show here.'),
        h('a', { class: 'btn primary', href: rawUrl(path, true) }, `Download ${fmtSize(entry.size)}`)));
      return;
    }

    const text = await (await api(rawUrl(path))).text();
    if (id !== renderId) return;
    if (entry.kind === 'markdown') {
      app.replaceChildren(h('div', { class: 'column' },
        entry.title ? h('div', { class: 'file-path' }, path) : null, // the title is in the top bar; where it is, here
        renderMarkdown(text, parent)));
    } else {
      app.replaceChildren(h('pre', { class: 'text-view' }, text));
    }
    app.scrollTop = 0;
  }

  // ---- agent: sessions and one conversation --------------------------------------------------------------

  // A worker's report to the agent (agent_view.worker_report): one line until tapped, then all of it; its title opens
  // the worker's transcript (#/agent/worker/<id>), as its card in the Sub-agents panel does.
  function reportNode(t, when, base) {
    const r = t.report;
    const name = r.title || r.id;
    const title = base === '#/agent'
      ? h('a', { class: 'name', href: `#/agent/worker/${enc(r.id)}`, onclick: (e) => e.stopPropagation() }, name)
      : h('span', { class: 'name' }, name);
    return h('div', { class: 'turn report' },
      h('details', { class: `report-card${r.status === 'failed' ? ' failed' : ''}` },
        h('summary', null,
          h('span', { class: 'pill' }, 'worker'),
          title,
          h('span', { class: `report-status ${r.status === 'failed' ? 'bad' : 'ok'}` }, r.status),
          h('span', { class: 'clip' }, r.result)),
        h('div', { class: 'report-full' }, t.text)),
      when);
  }

  // opened: the tool runs and Bash calls open in this conversation (toolRun)
  function turnNode(t, base = '#/agent', opened = new Set()) {
    const when = t.time ? h('div', { class: 'stamp' }, fmtClock(t.time)) : null;
    if (t.role === 'user' && t.report) return reportNode(t, when, base);
    if (t.role === 'user') {
      return h('div', { class: 'turn user' }, h('div', { class: 'bubble' }, t.text), when);
    }
    const parts = [];
    if (t.text) {
      const body = h('div', { class: 'md' });
      body.innerHTML = DOMPurify.sanitize(marked.parse(t.text, { gfm: true, breaks: false }));
      for (const a of body.querySelectorAll('a[href]')) { a.setAttribute('target', '_blank'); a.setAttribute('rel', 'noopener noreferrer'); }
      for (const el of body.querySelectorAll('pre code')) { try { hljs.highlightElement(el); } catch (_) { /* plain */ } }
      parts.push(h('div', { class: 'bubble' }, body));
    }
    if (t.calls && t.calls.length) parts.push(toolRun(t.calls, opened));
    else if (t.tools) parts.push(h('div', { class: 'tools' }, `ran ${t.tools} tool${t.tools === 1 ? '' : 's'}`));
    if (when) parts.push(when);
    return h('div', { class: 'turn assistant' }, ...parts);
  }

  // the status pill in the top bar, as the desktop's: no session yet, working… or waiting
  function agentPill(data) {
    const text = !data.session ? (data.reason || 'no session yet') : data.busy ? 'working…' : 'waiting';
    return h('span', { class: `pill agent-pill${data.busy ? ' bad' : data.session ? ' ok' : ''}` }, text);
  }

  // The notes agent's conversation: only its current session (/api/agent; Dispatch says which it is, so no other
  // session can be opened), refreshed while open, with the Sub-agents panel under it and a text box to type to the agent.
  async function renderAgent(id) {
    setChrome({ title: 'Agent', tab: 'agent' });
    const box = h('div', { class: 'chat' });
    const live = liveTurn();
    const panel = agentPanel(id);
    app.replaceChildren(h('div', { class: 'agent-page' }, h('div', { class: 'agent-log' }, box, live), panel.node));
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

    // the bubble for what's being dictated to the notes folder's agent
    startLive(live, (dir) => /(^|\/)notes\/?$/.test(dir), { submitted: onSubmitted });

    const draw = (data) => {
      setChrome({ title: 'Agent', tab: 'agent', actions: [agentPill(data)] });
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
      for (const t of turns.slice(start)) nodes.push(turnNode(t, '#/agent', opened));
      for (const p of waiting) nodes.push(h('div', { class: 'turn user pending' }, h('div', { class: 'bubble' }, p.text)));
      if (!turns.length && !waiting.length) {
        nodes.push(h('p', { class: 'muted empty' }, 'Nothing yet: say the agent\'s wake phrase, a request, then the submit word, or type below.'));
      }
      box.replaceChildren(...nodes);
      panel.subagents(data.subagents || []);
    };

    const refresh = async (force = false) => {
      if (document.hidden && !force) return;
      try {
        const res = await api('/api/agent', { headers: etag && !force ? { 'If-None-Match': etag } : {}, cache: 'no-store' });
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
    setupPrompt(id, quickPoll, (text) => {
      // shown as it is sent; the returned function takes it back if the send fails
      const p = addPending(text);
      app.scrollTop = app.scrollHeight;
      return () => dropPending(p);
    });
  }

  // ---- the text box: typed to the notes agent as if it came by voice from the phone (POST /api/voice/prompt) ----
  // It goes to the agent's current session, the one on screen; Dispatch picks the agent and checks the phone endpoint
  // may use it. The reply shows in the conversation, and is heard on the phone as a voice prompt's is.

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

  async function setupPrompt(id, sent, pending) {
    promptFor = { id, sent, pending };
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
      await voiceControl(at.url || '/api/voice/prompt', { text });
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
    if (document.activeElement === promptText && vv.height < window.innerHeight - 40) {
      s.top = `${vv.offsetTop}px`;
      s.bottom = 'auto';
      s.height = `${vv.height}px`;
    } else {
      s.top = s.bottom = s.height = '';
    }
    if (atBottom) app.scrollTop = app.scrollHeight;
  }
  if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', fitViewport);
    window.visualViewport.addEventListener('scroll', fitViewport);
  }
  promptText.addEventListener('focus', () => setTimeout(fitViewport, 50));
  promptText.addEventListener('blur', () => setTimeout(fitViewport, 50));

  // ---- the Sub-agents panel, and a worker's transcript --------------------------------------------------------
  // As the desktop Agent tab has them (chat.js entryCard): the session's sub-agents, then the dispatch work workers
  // reporting to the notes agent (/api/voice/workers), each a card with a dot for its state, its title, what it is
  // doing, and a dashed border for a worker. A worker's card opens its transcript in place of the conversation, which a
  // follow-up can be typed to while its session is up; a sub-agent's card opens its report.

  const WORKER_OK = ['idle', 'closed', 'done'];
  const WORKER_POLL_MS = 2000; // a worker's transcript while it is open
  const PANEL_OPEN = 'nv.agentPanel'; // localStorage: the Sub-agents panel was left open

  function fmtTook(sec) {
    sec = Math.max(0, Math.round(sec));
    if (sec < 60) return `${sec} s`;
    if (sec < 3600) return `${Math.floor(sec / 60)} min`;
    return `${Math.floor(sec / 3600)} h ${Math.floor((sec % 3600) / 60)} min`;
  }

  // what a worker's card says (chat.js workerFacts); started and ended are epoch seconds
  function workerFacts(w, now = Date.now() / 1000) {
    const running = w.status === 'running';
    const took = fmtTook((w.ended && !running ? w.ended : now) - (w.started || now));
    const state = running ? `running ${took}` : w.status === 'idle' ? `idle, done after ${took}` : `${w.status} after ${took}`;
    const meta = [w.label, state, running || !w.started ? null : `started ${fmtWhen(w.started)}`,
      w.tells ? `${w.tells} follow-up${w.tells > 1 ? 's' : ''}` : null].filter(Boolean).join(' · ');
    const doing = running ? (w.doing || 'starting…')
      : !WORKER_OK.includes(w.status) && w.error ? w.error
        : w.delivered === false ? 'report not delivered' : w.doing || '';
    return { kind: 'worker', running, dot: running ? 'warn' : WORKER_OK.includes(w.status) ? 'ok' : 'bad', title: w.title || w.label || w.id, meta, doing };
  }

  // what a sub-agent's card says (chat.js subagentFacts); started and ended are ISO times
  function subagentFacts(s, now = Date.now()) {
    const running = s.status === 'running';
    const start = Date.parse(s.started);
    const took = isNaN(start) ? '' : fmtTook(((s.ended ? Date.parse(s.ended) : now) - start) / 1000);
    const meta = [s.type, isNaN(start) ? null : fmtClock(start), running ? `running ${took}` : `${s.status} after ${took}`]
      .filter(Boolean).join(' · ');
    return { kind: 'subagent', running, dot: running ? 'warn' : s.status === 'completed' ? 'ok' : 'bad',
      title: s.description || '(no description)', meta, doing: running ? (s.doing || 'starting…') : s.doing || '' };
  }

  function entryCard(f, open, extra) {
    return h('li', { class: `subagent${f.kind === 'worker' ? ' worker' : ''}${f.running ? '' : ' finished'}`,
      role: 'button', tabindex: '0', onclick: open, onkeydown: (e) => { if (e.key === 'Enter') open(e); } },
    h('div', { class: 'top' }, h('span', { class: `dot ${f.dot}` }), h('span', { class: 'title' }, f.title),
      f.kind === 'worker' ? h('span', { class: 'tag' }, 'worker') : null),
    h('div', { class: 'meta' }, f.meta),
    f.doing ? h('div', { class: 'doing' }, f.doing) : null,
    extra || null);
  }

  // The panel docked under the conversation: its head (Sub-agents, and how many run) opens and closes the cards.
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
      const running = runs.filter((r) => r.status === 'running').length + jobs.filter((w) => w.status === 'running').length;
      count.textContent = running ? `${running} running` : runs.length + jobs.length ? 'none running' : 'none';
      count.className = `pill${running ? ' running' : ''}`;
      const cards = [
        ...runs.map((r) => {
          const key = r.id || r.description;
          const report = expanded.has(key)
            ? h('div', { class: 'sub-report' }, r.report ? renderMarkdown(r.report, '') : h('p', { class: 'meta' }, r.status === 'running' ? 'Still running.' : 'No report.'))
            : null;
          return entryCard(subagentFacts(r), (e) => {
            if (e && e.target.closest && e.target.closest('.sub-report')) return;
            if (expanded.has(key)) expanded.delete(key); else expanded.add(key);
            draw();
          }, report);
        }),
        ...jobs.map((w) => entryCard(workerFacts(w), () => { location.hash = `#/agent/worker/${enc(w.id)}`; })),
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
    const workers = async () => {
      if (document.hidden) return;
      try { jobs = await workersJson(); } catch (_) { return; }
      if (id === renderId) draw();
    };
    draw();
    workers();
    return { node, workers, subagents: (list) => { runs = list; draw(); } };
  }

  const workersJson = async () => (await (await api('/api/voice/workers', { cache: 'no-store' })).json()).workers || [];

  // A Bash call (it has an output, null until its result is in): its line opens to the command and what it printed.
  // opened holds the keys of the open ones, so a redraw (the transcript is polled) keeps them open.
  function toolCall(t, opened) {
    if (!('output' in t)) return h('li', null, t.text);
    const key = `${t.time}|${t.text}`;
    return h('li', null, h('details', {
      class: 'tool-call', open: opened.has(key),
      ontoggle: (e) => { if (e.target.open) opened.add(key); else opened.delete(key); },
    }, h('summary', null, t.text), h('div', { class: 'tool-box' },
      t.command ? h('pre', { class: 'tool-command' }, `$ ${t.command}`) : null,
      t.output == null ? h('div', { class: 'tool-pending' }, 'No output yet.')
        : h('pre', { class: `tool-output${t.error ? ' bad' : ''}` }, t.output || '(no output)'))));
  }

  // tool calls in a row, folded into one line ("3 tool calls · the last one") that opens to the list of them;
  // opened: the runs and Bash calls that are open, kept open when they are drawn again
  function toolRun(run, opened) {
    const key = `run|${run[0].time}|${run[0].text}`;
    return h('details', {
      class: 'tool-run', open: opened.has(key),
      ontoggle: (e) => { if (e.target.open) opened.add(key); else opened.delete(key); },
    },
    h('summary', null, `${run.length} tool call${run.length === 1 ? '' : 's'}`, h('span', { class: 'clip' }, ` · ${run[run.length - 1].text}`)),
    h('ul', null, run.map((t) => toolCall(t, opened))));
  }

  // a worker's transcript: prompts and replies as a conversation's, and its tool calls folded into one line per run
  function workerTurns(msgs, opened = new Set()) {
    const nodes = [];
    for (let i = 0; i < msgs.length; i++) {
      const m = msgs[i];
      if (m.role === 'tool') {
        const run = [m];
        while (i + 1 < msgs.length && msgs[i + 1].role === 'tool') run.push(msgs[++i]);
        nodes.push(toolRun(run, opened));
      } else {
        nodes.push(turnNode({ role: m.role, text: m.text, time: m.time, tools: 0 }, '#/agent/worker'));
      }
    }
    return nodes;
  }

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
      const f = workerFacts(w);
      head.replaceChildren(...[
        h('div', { class: 'viewhead' }, h('span', { class: `dot ${f.dot}`, title: w.status }),
          h('span', { class: 'clip' }, `Worker: ${f.title} · ${w.status}`)),
        h('div', { class: 'meta' }, f.meta),
        f.doing && !w.busy ? h('div', { class: `doing${f.dot === 'bad' ? ' bad' : ''}` }, f.doing) : null].filter(Boolean));
      const users = w.messages.filter((m) => m.role === 'user').map((m) => m.text).join('\n');
      pending = pending.filter((p) => Date.now() - p.at < 120_000 && !users.includes(p.text));
      const nodes = workerTurns(w.messages, opened);
      if (!w.messages.length) nodes.push(h('p', { class: 'muted' }, 'Nothing yet.'));
      for (const p of pending) nodes.push(h('div', { class: 'turn user pending' }, h('div', { class: 'bubble' }, p.text)));
      if (w.busy) nodes.push(h('div', { class: 'working' }, h('span', { class: 'dot warn' }), w.doing ? `Working: ${w.doing}` : 'Working…'));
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
        w = await (await api(`/api/voice/workers/${enc(wid)}`, { cache: 'no-store' })).json();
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
      id, url: `/api/voice/workers/${enc(wid)}/tell`, note: true,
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

  function serviceCard(data, busy, act) {
    const svc = data.service;
    const [word, tone] = svc.answering ? ['Running', 'ok'] : svc.loaded ? ['Not answering', 'warn'] : ['Stopped', 'off'];
    const facts = [svc.pid ? `pid ${svc.pid}` : null, data.voice && svc.answering ? `voice input: ${data.voice.state}` : null]
      .filter(Boolean).join(' · ');
    return h('div', { class: 'card' },
      h('div', { class: 'card-head' }, h('span', { class: `dot ${tone}` }), h('span', null, `Dispatch: ${word}`)),
      facts ? h('div', { class: 'meta' }, facts) : null,
      data.error ? h('div', { class: 'meta' }, data.error) : null,
      h('div', { class: 'btns' },
        h('button', { class: 'btn', disabled: svc.answering || busy || null, onclick: () => act('start') }, 'Start'),
        h('button', { class: 'btn', disabled: !svc.loaded || busy || null, onclick: () => act('restart') }, 'Restart'),
        h('button', {
          class: 'btn danger',
          disabled: !svc.loaded || busy || null,
          onclick: () => {
            if (confirm('Stop Dispatch? Speech, voice input and every endpoint stay off until you start it again.')) {
              act('stop');
            }
          },
        }, 'Stop')));
  }

  function endpointRow(ep, devices, on, change) {
    const muted = !ep.enabled;
    const live = muted ? 'muted' : ep.voice ? ep.voice.state : 'not listening';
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
      const msg = ep.state && ep.state[side] && ep.state[side].message;
      return h('label', { class: 'field' },
        h('span', { class: 'field-label' }, label), select,
        msg ? h('span', { class: 'meta' }, msg) : null);
    };
    return h('div', { class: 'ep' },
      h('div', { class: 'card-head' }, h('span', null, ep.name),
        h('span', { class: `pill ${muted ? 'muted-pill' : 'live'}` }, live)),
      h('label', { class: 'switch' },
        h('span', null, 'Muted'),
        h('input', {
          type: 'checkbox',
          role: 'switch',
          checked: muted || null,
          disabled: !on || null,
          onchange: (ev) => change(ep.id, { enabled: !ev.target.checked }),
        }),
        h('span', { class: 'track' })),
      ep.kind === 'web'
        ? h('p', { class: 'meta' }, 'A phone: its microphone and speaker are this app\'s page (the mic button).')
        : [pick('input', 'Microphone'), pick('output', 'Speaker')]);
  }

  // ---- schedule: a row per timer, alarm or scheduled request, counting down here between polls (each row's due time
  // is the moment of the poll plus what the service reported was left, so the phone's own clock doesn't matter) -----
  function leftText(sec) {
    sec = Math.max(0, Math.round(sec));
    const d = Math.floor(sec / 86400), hr = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
    if (d) return `${d}d ${hr}h`;
    if (hr) return `${hr}h ${String(m).padStart(2, '0')}m`;
    return `${m}:${String(s).padStart(2, '0')}`;
  }

  function scheduleRow(e, on, cancel) {
    const what = e.label || (e.kind === 'action' ? e.prompt : e.kind) || e.kind;
    const at = new Date(e.due).toLocaleTimeString([], { weekday: 'short', hour: 'numeric', minute: '2-digit' });
    const facts = [e.endpoint_name || e.endpoint, e.action === 'prompt' ? `to ${e.target}` : null,
      e.every ? `repeats ${e.every}` : null, at].filter(Boolean).join(' · ');
    const icon = { timer: '⏱', alarm: '⏰', action: '↻' }[e.kind] || '•'; // as the Dispatch web UI's schedule cards
    return h('div', { class: 'ep sched' },
      h('div', { class: 'card-head' }, h('span', null, h('span', { class: 'sched-icon' }, icon), what),
        h('span', { class: 'pill' }, e.kind)),
      e.label && e.kind === 'action' && e.prompt ? h('div', { class: 'meta' }, e.prompt) : null,
      h('div', { class: 'sched-row' },
        h('span', { class: 'sched-left', 'data-due': String(e.due) }, leftText((e.due - Date.now()) / 1000)),
        h('button', {
          class: 'btn danger',
          disabled: !on || null,
          onclick: () => cancel(e.id, what),
        }, 'Cancel')),
      h('div', { class: 'meta' }, facts));
  }

  function scheduleView(sched, note, cancel) {
    const on = !sched.error;
    return h('div', { class: 'column' },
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
      for (const el of app.querySelectorAll('.sched-left')) el.textContent = leftText((Number(el.dataset.due) - Date.now()) / 1000);
    }, 1000);
  }

  // ---- voice: the service and the endpoints ---------------------------------------------------------------

  function voiceView(data, busy, note, act, change) {
    const on = data.service.answering;
    const devices = data.devices || { inputs: [], outputs: [] };
    return h('div', { class: 'column' },
      serviceCard(data, busy, act),
      note ? h('p', { class: 'note small' }, note) : null,
      h('h2', { class: 'section' }, 'Endpoints'),
      h('p', { class: 'muted small' }, on
        ? 'Muted closes the endpoint\'s microphone and refuses what it hears. It says "Muted" on its speaker, and "Unmuted" when it is back.'
        : 'Dispatch is not answering. Start it to change these.'),
      data.endpoints.length
        ? h('div', { class: 'list' }, data.endpoints.map((ep) => endpointRow(ep, devices, on, change)))
        : h('p', { class: 'muted' }, 'No endpoints.'));
  }

  async function renderVoice(id) {
    setChrome({ title: 'Voice', tab: 'voice' });
    let last = null; // the status as it was last drawn
    let shown = null; // its JSON, so an unchanged poll doesn't redraw the page
    let note = ''; // what the last action said
    let busy = false; // a service action is in flight

    const draw = () => {
      if (last) app.replaceChildren(voiceView(last, busy, note, act, change));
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
      } else if (section === 'view') {
        sessionMode(false, false);
        await renderFile(arg, id);
      } else {
        sessionMode(false, false);
        await renderFolder(arg, id);
      }
    } catch (e) {
      if (id === renderId) {
        const tab = section === 'agent' ? 'agent' : ['voice', 'schedule'].includes(section) ? section : 'files';
        setChrome({ title: 'Dispatch', tab, back: tab === 'agent' && arg ? '#/agent' : null });
        showError(e.message);
      }
    }
  }

  window.addEventListener('hashchange', route);
  document.addEventListener('visibilitychange', () => {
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
