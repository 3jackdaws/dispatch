/* Notes viewer: a hash-routed, read-only client for /api. No build step; marked, DOMPurify and highlight.js are vendored.
 *   #/files/<enc folder>   folder listing (newest first)
 *   #/view/<enc file>      one file: markdown, html (full screen, in a sandboxed frame), image, pdf, text
 *   #/agent                Claude Code sessions for the notes folder
 *   #/agent/<session id>   one session's prompts and replies, refreshed while open
 *   #/house                the house agent's sessions (the requests to control the house), read-only, like #/agent
 *   #/house/<session id>   one of them
 *   #/voice                Dispatch: its service (start, stop, restart) and each endpoint's mute and devices
 */
(() => {
  'use strict';

  const app = document.getElementById('app');
  const titleEl = document.getElementById('title');
  const backBtn = document.getElementById('back');
  const actionsEl = document.getElementById('actions');

  const POLL_MS = 4000;
  const PASS_RENEW_MS = 5 * 60_000; // an HTML note's pass is renewed this long before it runs out (server.py)
  // an HTML note runs in a sandbox with no allow-same-origin (server.py, NOTE_SANDBOX): no cookie, no storage, no /api
  const NOTE_SANDBOX = 'allow-scripts allow-forms allow-modals allow-popups allow-downloads';
  const SHOW_LAST = 150; // turns rendered at once in a session; earlier ones load on request
  const TEXT_LIMIT = 2_000_000;
  const BADGE = { folder: 'DIR', markdown: 'MD', html: 'HTML', image: 'IMG', pdf: 'PDF', text: 'TXT', binary: 'BIN' };
  const KIND_LABEL = { folder: 'Folder', markdown: 'Markdown', html: 'HTML', image: 'Image', pdf: 'PDF', text: 'Text', binary: 'File' };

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

  // ---- chrome: title, back button, actions, tabs --------------------------------------------------------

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
    for (const a of document.querySelectorAll('.tabbar a')) {
      a.classList.toggle('on', a.dataset.tab === tab);
    }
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
  // wake starts it, stopping without sending drops it, and once sent it stays until the conversation has the message
  let liveSrc = null;

  function stopLive() {
    if (liveSrc) liveSrc.close();
    liveSrc = null;
  }

  function startLive(turn, isMine) {
    stopLive();
    const bubble = turn.querySelector('.bubble');
    let d = null; // {text, partial, sent, after: how many user turns the conversation had when it was sent}
    let users = 0; // the user turns in the conversation as last drawn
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
          if (!d || d.sent) d = { text: '', partial: '' };
        } else if (d && !d.sent) d = null;
      } else if (ev.event === 'transcript') {
        if (!d || d.sent) return;
        d = { ...d, text: ev.text || '', partial: ev.partial || '' };
      } else if (ev.event === 'submitted') {
        if (!d) return;
        d = { ...d, text: ev.text || d.text, partial: '', sent: true, after: users };
      } else if (ev.event === 'error' || ev.event === 'offline') {
        if (!d || (ev.event === 'error' && !d.sent)) return;
        d = null;
      } else return;
      render();
    };
    // the conversation has a new user turn since the message was sent (the message itself): the bubble's job is done
    return (turns) => {
      users = turns.filter((t) => t.role === 'user').length;
      if (d && d.sent && users > d.after) { d = null; render(); }
    };
  }

  function liveTurn() {
    return h('div', { class: 'turn user live-turn', hidden: true }, h('div', { class: 'bubble' }));
  }

  // the sub-agents of a session (the Agent tool's runs), at the bottom of the conversation
  const SUB_STATE = { running: 'Running', completed: 'Done', failed: 'Failed' };

  function subagentsNode(all) {
    // only the ones at work: a finished one goes (one resumed by SendMessage is running again, so it comes back)
    const runs = (all || []).filter((r) => r.status === 'running');
    if (!runs.length) return null;
    return h('div', { class: 'subs' },
      h('div', { class: 'section' }, `Sub-agents (${runs.length})`),
      h('div', { class: 'list' }, runs.map((r) => {
        const meta = [
          r.type,
          r.background ? 'background' : null,
          r.calls ? `${r.calls} tool call${r.calls === 1 ? '' : 's'}` : null,
          r.started ? fmtClock(r.started) : null,
        ].filter(Boolean).join(' · ');
        return h('details', { class: `sub ${r.status}` },
          h('summary', null,
            h('span', { class: `pill ${r.status === 'completed' ? 'live' : r.status === 'failed' ? 'muted-pill' : ''}` },
              SUB_STATE[r.status] || r.status),
            h('span', { class: 'name' }, r.description || 'Sub-agent')),
          h('div', { class: 'meta' }, meta),
          r.status === 'running' && r.doing ? h('div', { class: 'meta' }, `Now: ${r.doing}`) : null,
          r.report
            ? h('div', { class: 'sub-report' }, renderMarkdown(r.report, ''))
            : h('p', { class: 'meta' }, r.status === 'running' ? 'Still running.' : 'No report.'));
      })));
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
        h('div', { class: 'name' }, e.name),
        h('div', { class: 'meta' },
          [KIND_LABEL[e.kind] || 'File', e.size != null ? fmtSize(e.size) : null, fmtWhen(e.mtime)]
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
    setChrome({ title: name, back, actions, tab: 'files' });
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
      app.replaceChildren(h('div', { class: 'column' }, renderMarkdown(text, parent)));
    } else {
      app.replaceChildren(h('pre', { class: 'text-view' }, text));
    }
    app.scrollTop = 0;
  }

  // ---- agent: sessions and one conversation --------------------------------------------------------------

  // the Agent tab's two lists: the notes folder's sessions (#/agent) and the house agent's (#/house)
  function sourceSwitch(source) {
    return h('div', { class: 'seg' },
      h('a', { href: '#/agent', class: source === 'notes' ? 'on' : null }, 'Notes'),
      h('a', { href: '#/house', class: source === 'house' ? 'on' : null }, 'House'));
  }

  async function renderSessions(id, source = 'notes') {
    const base = source === 'house' ? '#/house' : '#/agent';
    setChrome({ title: source === 'house' ? 'House' : 'Agent', tab: 'agent' });
    const data = await (await api(`/api/sessions${source === 'house' ? '?source=house' : ''}`)).json();
    if (id !== renderId) return;
    const current = data.sessions.find((s) => s.current);
    const rows = data.sessions.map((s) => h('a', { class: 'row', href: `${base}/${s.id}` },
      h('span', { class: 'badge text' }, 'AI'),
      h('span', { class: 'main' },
        h('div', { class: 'name' }, s.title, s.current ? h('span', { class: 'pill live' }, 'live') : null),
        h('div', { class: 'meta' }, `${s.turns} messages · ${fmtWhen(new Date(s.updated).getTime() / 1000)}`)),
      h('span', { class: 'chev' }, '›')));
    app.replaceChildren(h('div', { class: 'column' },
      sourceSwitch(source),
      current ? h('a', { class: 'btn primary', href: `${base}/${current.id}`, style: 'display:block;text-align:center;padding:12px;margin-bottom:14px' }, 'Open the current session') : null,
      h('p', { class: 'muted small' }, source === 'house'
        ? 'What was said to control the house, and the house agent\'s replies, newest first. It can only use Home Assistant.'
        : 'Conversations with Claude Code in the notes folder, newest first.'),
      rows.length ? h('div', { class: 'list' }, rows) : h('p', { class: 'muted' }, 'No sessions yet.')));
    app.scrollTop = 0;
  }

  function turnNode(t) {
    const when = t.time ? h('div', { class: 'stamp' }, fmtClock(t.time)) : null;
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
    if (t.tools) parts.push(h('div', { class: 'tools' }, `ran ${t.tools} tool${t.tools === 1 ? '' : 's'}`));
    if (when) parts.push(when);
    return h('div', { class: 'turn assistant' }, ...parts);
  }

  async function renderSession(sid, id, source = 'notes') {
    const base = source === 'house' ? '#/house' : '#/agent';
    const qs = source === 'house' ? '?source=house' : '';
    setChrome({
      title: 'Conversation',
      back: base,
      tab: 'agent',
      actions: [h('button', { class: 'btn', onclick: () => { app.scrollTop = app.scrollHeight; } }, 'Latest')],
    });
    const box = h('div', { class: 'chat' });
    const live = liveTurn();
    app.replaceChildren(box, live);
    app.classList.remove('full');
    // the bubble shows in the notes agent's conversations, for dictation to the notes folder's agent
    const heard = source === 'house' ? () => {} : startLive(live, (dir) => /(^|\/)notes\/?$/.test(dir));

    let etag = null;
    let showing = SHOW_LAST;
    let first = true;
    let last = null;

    const draw = (data) => {
      setChrome({
        title: data.title || 'Conversation',
        back: base,
        tab: 'agent',
        actions: [h('button', { class: 'btn', onclick: () => { app.scrollTop = app.scrollHeight; } }, 'Latest')],
      });
      const turns = data.turns;
      const start = Math.max(0, turns.length - showing);
      const nodes = [];
      if (start > 0) {
        nodes.push(h('button', { class: 'btn more', onclick: () => { showing += SHOW_LAST; last = null; refresh(true); } },
          `Show ${Math.min(start, SHOW_LAST)} earlier`));
      }
      for (const t of turns.slice(start)) nodes.push(turnNode(t));
      if (!turns.length) nodes.push(h('p', { class: 'muted' }, 'No messages yet.'));
      const subs = subagentsNode(data.subagents);
      if (subs) nodes.push(subs);
      box.replaceChildren(...nodes);
      heard(turns);
    };

    const refresh = async (force = false) => {
      if (document.hidden && !force) return;
      try {
        const res = await api(`/api/session/${enc(sid)}${qs}`, { headers: etag && !force ? { 'If-None-Match': etag } : {}, cache: 'no-store' });
        if (id !== renderId) return;
        if (res.status === 304) return;
        const data = await res.json();
        etag = res.headers.get('ETag') || etag;
        const nearBottom = app.scrollHeight - app.scrollTop - app.clientHeight < 160;
        draw(data);
        last = data;
        if (first || nearBottom) app.scrollTop = app.scrollHeight;
        first = false;
      } catch (e) {
        if (id === renderId && !last) showError(e.message);
      }
    };

    await refresh(true);
    stopPolling();
    pollTimer = setInterval(() => refresh(false), POLL_MS);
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

  // the schedule: a row per timer, alarm or scheduled request, counting down here between polls (each row's due time
  // is the moment of the poll plus what the service said was left, so the phone's own clock doesn't matter)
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

  function scheduleSection(data, cancel) {
    const on = data.service.answering;
    const sched = data.schedule || { entries: [] };
    return [
      h('h2', { class: 'section' }, 'Schedule'),
      sched.entries.length
        ? h('div', { class: 'list' }, sched.entries.map((e) => scheduleRow(e, on, cancel)))
        : h('p', { class: 'muted small' }, !on ? 'Dispatch is not answering.'
          : sched.error ? sched.error : 'No timers, alarms or scheduled requests. Set them by voice.'),
    ];
  }

  function voiceView(data, busy, note, act, change, cancel) {
    const on = data.service.answering;
    const devices = data.devices || { inputs: [], outputs: [] };
    return h('div', { class: 'column' },
      serviceCard(data, busy, act),
      note ? h('p', { class: 'note small' }, note) : null,
      scheduleSection(data, cancel),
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
      if (last) app.replaceChildren(voiceView(last, busy, note, act, change, cancel));
    };

    const load = async (force = false) => {
      if (document.hidden && !force) return;
      try {
        const [data, sched] = await Promise.all([
          api('/api/voice/status', { cache: 'no-store' }).then((r) => r.json()),
          api('/api/voice/schedule', { cache: 'no-store' }).then((r) => r.json())
            .catch((e) => ({ entries: [], error: e.message })),
        ]);
        if (id !== renderId) return;
        const now = Date.now();
        // what is left changes at every poll, so the key leaves it out; a due time moves only if the entry did
        const entries = (sched.entries || []).map(({ left, ...e }) => ({ ...e, due: Math.round((now + left * 1000) / 1000) * 1000 }));
        data.schedule = { entries, error: sched.error || null };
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
    const tick = setInterval(() => { // the schedule's countdowns, until the page shows something else
      if (id !== renderId) return clearInterval(tick);
      for (const el of app.querySelectorAll('.sched-left')) el.textContent = leftText((Number(el.dataset.due) - Date.now()) / 1000);
    }, 1000);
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

  async function route() {
    const id = ++renderId;
    stopPolling();
    stopLive();
    app.classList.remove('full');
    const { section, arg } = parseHash();
    // the phone's microphone (phone.js) is only there while an agent's conversation is open
    const inSession = (section === 'agent' || section === 'house') && !!arg;
    if (document.body.classList.contains('in-session') !== inSession) {
      document.body.classList.toggle('in-session', inSession);
      window.dispatchEvent(new CustomEvent('dispatch:session', { detail: inSession }));
    }
    try {
      if (section === 'agent' || section === 'house') {
        const source = section === 'house' ? 'house' : 'notes';
        if (arg) await renderSession(arg, id, source);
        else await renderSessions(id, source);
      } else if (section === 'voice') {
        await renderVoice(id);
      } else if (section === 'view') {
        await renderFile(arg, id);
      } else {
        await renderFolder(arg, id);
      }
    } catch (e) {
      if (id === renderId) {
        setChrome({ title: 'Dispatch', tab: section === 'agent' || section === 'house' ? 'agent' : section === 'voice' ? 'voice' : 'files' });
        showError(e.message);
      }
    }
  }

  window.addEventListener('hashchange', route);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && /^#\/(agent|house)\//.test(location.hash)) {
      route();
    }
    if (!document.hidden && passRenew) passRenew();
  });
  if (!location.hash || location.hash === '#') {
    history.replaceState(null, '', '#/files/');
  }
  route();

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js').catch(() => { /* needs https or localhost; the app works without it */ });
  }
})();
